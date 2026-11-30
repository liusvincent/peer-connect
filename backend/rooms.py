from __future__ import annotations

import asyncio
import logging
import secrets
import string
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from aiortc import MediaStreamTrack
from aiortc.contrib.media import MediaBlackhole, MediaRelay

from errors import ApplicationError, ErrorCode


logger = logging.getLogger(__name__)

_ROOM_ID_ALPHABET = string.ascii_lowercase


def _generate_room_id() -> str:
    value = "".join(secrets.choice(_ROOM_ID_ALPHABET) for _ in range(10))
    return f"{value[:3]}-{value[3:7]}-{value[7:]}"


@dataclass(slots=True)
class Participant:
    id: str
    name: str
    room_id: str | None = None
    camera_enabled: bool = False
    microphone_enabled: bool = False

    on_track_published: (
        Callable[[str, str, MediaStreamTrack], Awaitable[None]] | None
    ) = None
    on_track_unpublished: Callable[[str, str], Awaitable[None]] | None = None
    on_negotiation_needed: Callable[[], None] | None = None
    on_room_updated: Callable[[Room], None] | None = None


@dataclass(frozen=True, slots=True)
class TrackKey:
    publisher_id: str
    track_id: str


@dataclass(slots=True)
class TrackPublication:
    source_track: MediaStreamTrack
    sink: MediaBlackhole
    sink_track: MediaStreamTrack
    _close_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        init=False,
        repr=False,
    )
    _closed: bool = field(default=False, init=False, repr=False)

    async def close(self) -> None:
        async with self._close_lock:
            if self._closed:
                return

            self._closed = True

            try:
                await self.sink.stop()
            finally:
                self.sink_track.stop()


class Room:
    """Owns the mutable state and media routing for one room."""

    def __init__(self, room_id: str) -> None:
        self.id = room_id
        self.participants: dict[str, Participant] = {}
        self.publications: dict[TrackKey, TrackPublication] = {}
        self.media_participants: set[str] = set()

        self.relay = MediaRelay()

        # This lock protects only this room's mutable state. External callbacks
        # are always invoked after it has been released.
        self.lock = asyncio.Lock()
        # This lock preserves complete media-operation ordering, including
        # callback delivery and negotiation. Callbacks must not re-enter room
        # media mutation methods while this lock is held.
        self._media_operation_lock = asyncio.Lock()
        self.closed = False
        self._close_started = False
        self._close_complete = asyncio.Event()

    # Participant state

    async def add_participant(self, participant: Participant) -> bool:
        async with self.lock:
            if self._is_current_participant(participant):
                return False

            self._ensure_can_join(participant)
            self.participants[participant.id] = participant
            participant.room_id = self.id
            return True

    async def remove_participant(self, participant_id: str) -> bool:
        async with self._media_operation_lock:
            return await self._remove_participant(participant_id)

    async def _remove_participant(self, participant_id: str) -> bool:
        async with self.lock:
            self._ensure_open()

            participant = self.participants.pop(participant_id, None)
            if participant is None:
                raise ApplicationError(ErrorCode.PARTICIPANT_NOT_FOUND)

            self.media_participants.discard(participant_id)

            publication_entries = [
                (key, self.publications.pop(key))
                for key in list(self.publications)
                if key.publisher_id == participant_id
            ]

            unpublish_notifications: list[
                tuple[str, Callable[[str, str], Awaitable[None]], str, str]
            ] = []

            for key, _ in publication_entries:
                for subscriber_id, subscriber in self.participants.items():
                    callback = subscriber.on_track_unpublished
                    if (
                        subscriber_id != participant_id
                        and subscriber_id in self.media_participants
                        and callback is not None
                    ):
                        unpublish_notifications.append(
                            (
                                subscriber_id,
                                callback,
                                key.publisher_id,
                                key.track_id,
                            )
                        )

            participant.room_id = None

            should_close = not self.participants
            if should_close:
                # Reject new work while RoomManager removes and closes the room.
                self.closed = True

        cleanup_results = await asyncio.gather(
            *(publication.close() for _, publication in publication_entries),
            return_exceptions=True,
        )
        affected = await self._notify_track_unpublished(unpublish_notifications)
        await self.request_negotiation(affected)
        _raise_first_error(cleanup_results)
        return should_close

    def _is_current_participant(self, participant: Participant) -> bool:
        if participant.room_id != self.id:
            return False

        return self.participants.get(participant.id) is participant

    def _ensure_can_join(self, participant: Participant) -> None:
        self._ensure_open()

        if participant.room_id is not None:
            raise ApplicationError(ErrorCode.PARTICIPANT_ALREADY_JOINED)

        if participant.id in self.participants:
            raise ApplicationError(ErrorCode.PARTICIPANT_ALREADY_JOINED)

    # Media state

    async def update_media_state(
        self,
        participant_id: str,
        *,
        camera_enabled: bool | None = None,
        microphone_enabled: bool | None = None,
    ) -> None:
        async with self.lock:
            self._ensure_open()

            participant = self.participants.get(participant_id)
            if participant is None:
                raise ApplicationError(ErrorCode.PARTICIPANT_NOT_FOUND)

            if camera_enabled is not None:
                participant.camera_enabled = camera_enabled

            if microphone_enabled is not None:
                participant.microphone_enabled = microphone_enabled

        await self.notify_room_updated()

    async def activate_participant_media(
        self,
        participant_id: str,
        incoming_tracks: list[MediaStreamTrack],
    ) -> None:
        async with self._media_operation_lock:
            async with self.lock:
                self._ensure_open()

                participant = self.participants.get(participant_id)
                if participant is None:
                    raise ApplicationError(ErrorCode.PARTICIPANT_NOT_FOUND)

                self.media_participants.add(participant_id)
                existing_publications = list(self.publications.items())
                publish_callback = participant.on_track_published

            affected: set[str] = set()

            for track in incoming_tracks:
                affected.update(await self._publish_track(participant_id, track))

            if publish_callback is not None:
                for key, publication in existing_publications:
                    if key.publisher_id == participant_id:
                        continue

                    delivered = await self._deliver_track(
                        subscriber_id=participant_id,
                        callback=publish_callback,
                        publisher_id=key.publisher_id,
                        track_id=key.track_id,
                        source_track=publication.source_track,
                    )
                    if delivered:
                        affected.add(participant_id)

            await self.request_negotiation(affected)

    async def publish_track(
        self,
        publisher_id: str,
        track: MediaStreamTrack,
    ) -> set[str]:
        async with self._media_operation_lock:
            affected = await self._publish_track(publisher_id, track)
            await self.request_negotiation(affected)
            return affected

    async def _publish_track(
        self,
        publisher_id: str,
        track: MediaStreamTrack,
    ) -> set[str]:
        async with self.lock:
            self._ensure_open()

            if publisher_id not in self.participants:
                raise ApplicationError(ErrorCode.PARTICIPANT_NOT_FOUND)

            key = TrackKey(publisher_id, track.id)
            if key in self.publications:
                return set()

            sink = MediaBlackhole()
            sink_track = self.relay.subscribe(track, buffered=False)
            sink.addTrack(sink_track)

            # MediaBlackhole.start() only starts its internal consumer tasks and
            # does not call back into Room, so it is safe to finish creating the
            # publication while the state lock is held.
            await sink.start()

            self.publications[key] = TrackPublication(
                source_track=track,
                sink=sink,
                sink_track=sink_track,
            )

            subscribers = [
                (subscriber_id, subscriber.on_track_published)
                for subscriber_id, subscriber in self.participants.items()
                if subscriber_id != publisher_id
                and subscriber_id in self.media_participants
                and subscriber.on_track_published is not None
            ]

        affected = set()

        for subscriber_id, callback in subscribers:
            assert callback is not None
            delivered = await self._deliver_track(
                subscriber_id=subscriber_id,
                callback=callback,
                publisher_id=publisher_id,
                track_id=track.id,
                source_track=track,
            )
            if delivered:
                affected.add(subscriber_id)

        return affected

    async def unpublish_track(
        self,
        publisher_id: str,
        track_id: str,
    ) -> set[str]:
        async with self._media_operation_lock:
            affected = await self._unpublish_track(publisher_id, track_id)
            await self.request_negotiation(affected)
            return affected

    async def _unpublish_track(
        self,
        publisher_id: str,
        track_id: str,
    ) -> set[str]:
        async with self.lock:
            self._ensure_open()

            publication = self.publications.pop(
                TrackKey(publisher_id, track_id),
                None,
            )
            if publication is None:
                return set()

            subscribers = [
                (subscriber_id, subscriber.on_track_unpublished)
                for subscriber_id, subscriber in self.participants.items()
                if subscriber_id != publisher_id
                and subscriber_id in self.media_participants
                and subscriber.on_track_unpublished is not None
            ]

        cleanup_result = await asyncio.gather(
            publication.close(),
            return_exceptions=True,
        )
        notifications = [
            (subscriber_id, callback, publisher_id, track_id)
            for subscriber_id, callback in subscribers
            if callback is not None
        ]
        affected = await self._notify_track_unpublished(notifications)
        _raise_first_error(cleanup_result)
        return affected

    async def _deliver_track(
        self,
        *,
        subscriber_id: str,
        callback: Callable[[str, str, MediaStreamTrack], Awaitable[None]],
        publisher_id: str,
        track_id: str,
        source_track: MediaStreamTrack,
    ) -> bool:
        relayed_track = self.relay.subscribe(source_track, buffered=False)
        return await _invoke_async_callback(
            participant_id=subscriber_id,
            callback_name="track-published",
            callback=lambda: _deliver_published_track(
                callback,
                publisher_id,
                track_id,
                relayed_track,
            ),
        )

    async def _notify_track_unpublished(
        self,
        notifications: list[
            tuple[str, Callable[[str, str], Awaitable[None]], str, str]
        ],
    ) -> set[str]:
        affected = set()

        for subscriber_id, callback, publisher_id, track_id in notifications:
            delivered = await _invoke_async_callback(
                participant_id=subscriber_id,
                callback_name="track-unpublished",
                callback=lambda callback=callback, publisher_id=publisher_id, track_id=track_id: (
                    callback(publisher_id, track_id)
                ),
            )
            if delivered:
                affected.add(subscriber_id)

        return affected

    async def request_negotiation(self, participant_ids: set[str]) -> None:
        async with self.lock:
            callbacks = self._negotiation_callbacks(participant_ids)

        _invoke_callbacks(callbacks, "negotiation-needed")

    def _negotiation_callbacks(
        self,
        participant_ids: set[str],
    ) -> list[tuple[str, Callable[[], None]]]:
        callbacks = []

        for participant_id, participant in self.participants.items():
            if (
                participant_id in participant_ids
                and participant.on_negotiation_needed is not None
            ):
                callbacks.append((participant_id, participant.on_negotiation_needed))

        return callbacks

    # Notifications

    async def notify_room_updated(self, *, exclude_id: str | None = None) -> None:
        async with self.lock:
            callbacks = [
                (participant.id, participant.on_room_updated)
                for participant in self.participants.values()
                if participant.id != exclude_id
                and participant.on_room_updated is not None
            ]

        _invoke_callbacks(
            [
                (
                    participant_id,
                    lambda callback=callback: callback(self),
                )
                for participant_id, callback in callbacks
                if callback is not None
            ],
            "room-updated",
        )

    # Lifecycle

    async def close(self) -> None:
        async with self._media_operation_lock:
            await self._close()

    async def _close(self) -> None:
        async with self.lock:
            if self._close_started:
                wait_for_close = True
                participants: list[Participant] = []
                publications: list[TrackPublication] = []
            else:
                wait_for_close = False
                self._close_started = True
                self.closed = True

                participants = list(self.participants.values())
                publications = list(self.publications.values())

                self.participants.clear()
                self.media_participants.clear()
                self.publications.clear()

                for participant in participants:
                    participant.room_id = None

        if wait_for_close:
            await self._close_complete.wait()
            return

        try:
            cleanup_results = await asyncio.gather(
                *(publication.close() for publication in publications),
                return_exceptions=True,
            )

            for result in cleanup_results:
                if isinstance(result, BaseException):
                    logger.error(
                        "Room publication cleanup failed room=%s",
                        self.id,
                        exc_info=(type(result), result, result.__traceback__),
                    )

            logger.info("Room closed room=%s", self.id)
        finally:
            self._close_complete.set()

    def _ensure_open(self) -> None:
        if self.closed:
            raise ApplicationError(ErrorCode.ROOM_CLOSED)


class RoomManager:
    """Owns the room registry; individual Room instances own room state."""

    def __init__(self) -> None:
        self.rooms: dict[str, Room] = {}
        self.lock = asyncio.Lock()
        self.closed = False
        self._close_complete = asyncio.Event()
        self._closing_rooms: dict[str, Room] = {}

    # Room operations

    async def create_room(self, participant: Participant) -> Room:
        async with self.lock:
            self._ensure_open()

            room_id = _generate_room_id()
            while room_id in self.rooms or room_id in self._closing_rooms:
                room_id = _generate_room_id()

            room = Room(room_id)
            await room.add_participant(participant)
            self.rooms[room.id] = room

        logger.info(
            "Room created room=%s participant=%s count=%s",
            room.id,
            participant.id,
            len(room.participants),
        )

        return room

    async def join_room(self, participant: Participant, room_id: str) -> Room:
        room = await self._get_room(room_id)
        added = await room.add_participant(participant)

        if added:
            logger.info(
                "Participant joined room room=%s participant=%s count=%s",
                room.id,
                participant.id,
                len(room.participants),
            )
            await room.notify_room_updated(exclude_id=participant.id)

        return room

    async def leave_room(self, participant_id: str, room_id: str) -> None:
        room = await self._get_room(room_id)

        try:
            should_close = await room.remove_participant(participant_id)
        except BaseException:
            # The state mutation happens before media cleanup and callbacks. If
            # that cleanup fails after the last participant was removed, the
            # room must still be removed from the registry.
            if room.closed:
                await self.close_room(room_id)
            raise

        logger.info(
            "Participant left room room=%s participant=%s count=%s",
            room.id,
            participant_id,
            len(room.participants),
        )

        if should_close:
            await self.close_room(room_id)
        else:
            await room.notify_room_updated()

    # Media operations

    async def update_media_state(
        self,
        participant_id: str,
        room_id: str,
        *,
        camera_enabled: bool | None = None,
        microphone_enabled: bool | None = None,
    ) -> None:
        room = await self._get_room(room_id)
        await room.update_media_state(
            participant_id,
            camera_enabled=camera_enabled,
            microphone_enabled=microphone_enabled,
        )

    async def publish_track(
        self,
        participant_id: str,
        room_id: str,
        track: MediaStreamTrack,
    ) -> None:
        room = await self._get_room(room_id)
        await room.publish_track(participant_id, track)

    async def unpublish_track(
        self,
        participant_id: str,
        room_id: str,
        track_id: str,
    ) -> None:
        room = await self._get_room(room_id)
        await room.unpublish_track(participant_id, track_id)

    async def activate_participant_media(
        self,
        participant_id: str,
        room_id: str,
        incoming_tracks: list[MediaStreamTrack],
    ) -> None:
        room = await self._get_room(room_id)
        await room.activate_participant_media(participant_id, incoming_tracks)

    # Lifecycle

    async def close_room(self, room_id: str) -> None:
        async with self.lock:
            room = self.rooms.pop(room_id, None)

            if room is not None:
                self._closing_rooms[room_id] = room
            else:
                room = self._closing_rooms.get(room_id)

        if room is None:
            return

        try:
            await room.close()
        finally:
            async with self.lock:
                if self._closing_rooms.get(room_id) is room:
                    del self._closing_rooms[room_id]

    async def close(self) -> None:
        async with self.lock:
            if self.closed:
                wait_for_close = True
                rooms: list[Room] = []
            else:
                wait_for_close = False
                self.closed = True
                rooms = [*self.rooms.values(), *self._closing_rooms.values()]
                self.rooms.clear()
                self._closing_rooms.clear()

        if wait_for_close:
            await self._close_complete.wait()
            return

        try:
            results = await asyncio.gather(
                *(room.close() for room in rooms),
                return_exceptions=True,
            )

            for room, result in zip(rooms, results, strict=True):
                if isinstance(result, BaseException):
                    logger.error(
                        "Room cleanup failed room=%s",
                        room.id,
                        exc_info=(type(result), result, result.__traceback__),
                    )
        finally:
            self._close_complete.set()

    # Registry helpers

    async def _get_room(self, room_id: str) -> Room:
        async with self.lock:
            self._ensure_open()
            room = self.rooms.get(room_id)

        if room is None:
            raise ApplicationError(ErrorCode.ROOM_NOT_FOUND)

        return room

    def _ensure_open(self) -> None:
        if self.closed:
            raise ApplicationError(ErrorCode.ROOM_MANAGER_CLOSED)


async def _deliver_published_track(
    callback: Callable[[str, str, MediaStreamTrack], Awaitable[None]],
    publisher_id: str,
    track_id: str,
    relayed_track: MediaStreamTrack,
) -> None:
    try:
        await callback(publisher_id, track_id, relayed_track)
    except BaseException:
        relayed_track.stop()
        raise


def _raise_first_error(results: list[None | BaseException]) -> None:
    for result in results:
        if isinstance(result, BaseException):
            raise result


async def _invoke_async_callback(
    *,
    participant_id: str,
    callback_name: str,
    callback: Callable[[], Awaitable[None]],
) -> bool:
    try:
        await callback()
    except Exception:
        logger.exception(
            "%s callback failed for participant %s",
            callback_name,
            participant_id,
        )
        return False

    return True


def _invoke_callbacks(
    callbacks: list[tuple[str, Callable[[], None]]],
    callback_name: str,
) -> None:
    for participant_id, callback in callbacks:
        try:
            callback()
        except Exception:
            logger.exception(
                "%s callback failed for participant %s",
                callback_name,
                participant_id,
            )
