import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import rooms as rooms_module
from rooms import (
    Participant,
    Role,
    Room,
    RoomError,
    RoomErrorCode,
    RoomManager,
    TrackKey,
    TrackPublication,
)


class FakeTrack:
    kind = "video"

    def __init__(self, track_id: str) -> None:
        self.id = track_id
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class FakeRelay:
    def __init__(self) -> None:
        self.subscription_count = 0

    def subscribe(self, track, *, buffered):
        assert buffered is False
        self.subscription_count += 1
        return FakeTrack(f"relay-{track.id}-{self.subscription_count}")


class FakeBlackhole:
    def __init__(self) -> None:
        self.tracks = []
        self.started = False
        self.stopped = False

    def addTrack(self, track) -> None:
        self.tracks.append(track)

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


@pytest.fixture
def fake_media(monkeypatch):
    monkeypatch.setattr(rooms_module, "MediaBlackhole", FakeBlackhole)


class TestRoomState:
    @pytest.mark.asyncio
    async def test_join_is_idempotent_for_same_participant(self):
        room = Room("room-1")
        participant = Participant(id="user-1", name="Alice")

        assert await room.add_participant(participant) is True
        assert await room.add_participant(participant) is False
        assert list(room.participants) == ["user-1"]

    @pytest.mark.asyncio
    async def test_rejects_participant_already_in_another_room(self):
        first_room = Room("room-1")
        second_room = Room("room-2")
        participant = Participant(id="user-1", name="Alice")

        await first_room.add_participant(participant)

        with pytest.raises(RoomError) as error:
            await second_room.add_participant(participant)

        assert error.value.code is RoomErrorCode.PARTICIPANT_ALREADY_JOINED

    @pytest.mark.asyncio
    async def test_last_participant_marks_room_closed(self):
        room = Room("room-1")
        participant = Participant(
            id="user-1",
            name="Alice",
            role=Role.HOST,
        )
        await room.add_participant(participant)

        should_close = await room.remove_participant(participant.id)

        assert should_close is True
        assert room.closed is True
        assert participant.room_id is None
        assert participant.role is Role.MEMBER

        with pytest.raises(RoomError) as error:
            await room.add_to_lobby(Participant(id="user-2", name="Bob"))

        assert error.value.code is RoomErrorCode.CLOSED


class TestRoomCallbacks:
    @pytest.mark.asyncio
    async def test_track_callback_can_reenter_room_without_deadlock(
        self,
        fake_media,
    ):
        room = Room("room-1")
        room.relay = FakeRelay()

        publisher = Participant(id="publisher", name="Alice")

        async def remove_subscriber(*_args) -> None:
            await room.remove_participant("subscriber")

        subscriber = Participant(
            id="subscriber",
            name="Bob",
            on_track_published=remove_subscriber,
        )

        await room.add_participant(publisher)
        await room.add_participant(subscriber)
        await room.activate_participant_media(subscriber.id, [])

        affected = await asyncio.wait_for(
            room.publish_track(publisher.id, FakeTrack("camera")),
            timeout=1,
        )

        assert affected == {subscriber.id}
        assert subscriber.id not in room.participants

    @pytest.mark.asyncio
    async def test_unpublish_cleans_resource_and_notifies_subscriber(
        self,
        fake_media,
    ):
        room = Room("room-1")
        room.relay = FakeRelay()
        unpublished = AsyncMock()

        publisher = Participant(id="publisher", name="Alice")
        subscriber = Participant(
            id="subscriber",
            name="Bob",
            on_track_published=AsyncMock(),
            on_track_unpublished=unpublished,
        )

        await room.add_participant(publisher)
        await room.add_participant(subscriber)
        await room.activate_participant_media(subscriber.id, [])
        await room.publish_track(publisher.id, FakeTrack("camera"))

        publication = room.publications[TrackKey(publisher.id, "camera")]
        affected = await room.unpublish_track(publisher.id, "camera")

        assert affected == {subscriber.id}
        assert publication.sink.stopped is True
        assert publication.sink_track.stopped is True
        unpublished.assert_awaited_once_with(publisher.id, "camera")


class TestRoomLifecycle:
    @pytest.mark.asyncio
    async def test_concurrent_close_callers_wait_for_cleanup(self):
        room = Room("room-1")
        started = asyncio.Event()
        release = asyncio.Event()

        publication = MagicMock(spec=TrackPublication)

        async def blocking_close() -> None:
            started.set()
            await release.wait()

        publication.close.side_effect = blocking_close
        room.publications[TrackKey("publisher", "camera")] = publication

        first_close = asyncio.create_task(room.close())
        await started.wait()

        second_close = asyncio.create_task(room.close())
        await asyncio.sleep(0)
        assert second_close.done() is False

        release.set()
        await asyncio.gather(first_close, second_close)
        publication.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_track_publication_close_is_idempotent(self):
        sink = MagicMock()
        sink.stop = AsyncMock()
        sink_track = MagicMock()
        publication = TrackPublication(
            source_track=MagicMock(),
            sink=sink,
            sink_track=sink_track,
        )

        await asyncio.gather(publication.close(), publication.close())

        sink.stop.assert_awaited_once_with()
        sink_track.stop.assert_called_once_with()


class TestRoomManagerConcurrency:
    @pytest.mark.asyncio
    async def test_slow_room_does_not_block_other_rooms(self):
        manager = RoomManager()
        slow_room = Room("slow-room")
        slow_participant = Participant(id="slow-user", name="Alice")
        await slow_room.add_participant(slow_participant)
        manager.rooms[slow_room.id] = slow_room

        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_publish(*_args):
            started.set()
            await release.wait()
            return set()

        slow_room.publish_track = slow_publish

        publishing = asyncio.create_task(
            manager.publish_track(
                slow_participant.id,
                slow_room.id,
                MagicMock(),
            )
        )
        await started.wait()

        other_participant = Participant(id="other-user", name="Bob")
        other_room = await asyncio.wait_for(
            manager.create_room(other_participant),
            timeout=1,
        )

        assert other_room.id in manager.rooms

        release.set()
        await publishing

    @pytest.mark.asyncio
    async def test_leaving_last_participant_closes_lobby_sessions(self):
        manager = RoomManager()
        host = Participant(id="host", name="Alice")
        guest = Participant(id="guest", name="Bob")

        room = await manager.create_room(host)
        await manager.join_room(guest, room.id)

        await manager.leave_room(host.id, room.id)

        assert room.id not in manager.rooms
        assert room.closed is True
        assert guest.room_id is None
        assert room.lobby == {}

    @pytest.mark.asyncio
    async def test_cleanup_failure_does_not_leave_closed_room_registered(self):
        manager = RoomManager()
        host = Participant(id="host", name="Alice")
        room = await manager.create_room(host)

        publication = MagicMock(spec=TrackPublication)
        publication.close.side_effect = RuntimeError("cleanup failed")
        room.publications[TrackKey(host.id, "camera")] = publication

        with pytest.raises(RuntimeError, match="cleanup failed"):
            await manager.leave_room(host.id, room.id)

        assert room.id not in manager.rooms
        assert room.closed is True

    @pytest.mark.asyncio
    async def test_closed_manager_rejects_new_work(self):
        manager = RoomManager()
        await manager.close()

        with pytest.raises(RoomError) as error:
            await manager.create_room(Participant(id="user-1", name="Alice"))

        assert error.value.code is RoomErrorCode.MANAGER_CLOSED
