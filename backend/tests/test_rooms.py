import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import rooms as rooms_module
from errors import ApplicationError, ErrorCode
from rooms import (
    Participant,
    Room,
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
    async def test_updates_participant_media_state_and_notifies_room(self):
        room = Room("room-1")
        notified_room = MagicMock()
        participant = Participant(
            id="user-1",
            name="Alice",
            on_room_updated=notified_room,
        )
        await room.add_participant(participant)

        await room.update_media_state(
            participant.id,
            camera_enabled=True,
            microphone_enabled=False,
        )

        assert participant.camera_enabled is True
        assert participant.microphone_enabled is False
        notified_room.assert_called_once_with(room)

        await room.update_media_state(
            participant.id,
            microphone_enabled=True,
        )

        assert participant.camera_enabled is True
        assert participant.microphone_enabled is True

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

        with pytest.raises(ApplicationError) as error:
            await second_room.add_participant(participant)

        assert error.value.code is ErrorCode.PARTICIPANT_ALREADY_JOINED

    @pytest.mark.asyncio
    async def test_last_participant_marks_room_closed(self):
        room = Room("room-1")
        participant = Participant(
            id="user-1",
            name="Alice",
        )
        await room.add_participant(participant)

        should_close = await room.remove_participant(participant.id)

        assert should_close is True
        assert room.closed is True
        assert participant.room_id is None

        with pytest.raises(ApplicationError) as error:
            await room.add_participant(Participant(id="user-2", name="Bob"))

        assert error.value.code is ErrorCode.ROOM_CLOSED


class TestRoomCallbacks:
    @pytest.mark.asyncio
    async def test_track_callback_runs_without_room_state_lock(
        self,
        fake_media,
    ):
        room = Room("room-1")
        room.relay = FakeRelay()

        publisher = Participant(id="publisher", name="Alice")

        async def inspect_room_lock(*_args) -> None:
            assert room.lock.locked() is False

        subscriber = Participant(
            id="subscriber",
            name="Bob",
            on_track_published=inspect_room_lock,
        )

        await room.add_participant(publisher)
        await room.add_participant(subscriber)
        await room.activate_participant_media(subscriber.id, [])

        affected = await room.publish_track(publisher.id, FakeTrack("camera"))

        assert affected == {subscriber.id}
        assert subscriber.id in room.participants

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

    @pytest.mark.asyncio
    async def test_publish_isolates_subscriber_failure(self, fake_media):
        room = Room("room-1")
        room.relay = FakeRelay()
        failed_tracks = []

        async def fail_subscription(_publisher_id, _track_id, track):
            failed_tracks.append(track)
            raise RuntimeError("subscriber failed")

        failed_negotiation = MagicMock()
        successful_negotiation = MagicMock()
        publisher = Participant(id="publisher", name="Alice")
        failed_subscriber = Participant(
            id="failed",
            name="Bob",
            on_track_published=fail_subscription,
            on_negotiation_needed=failed_negotiation,
        )
        successful_subscriber = Participant(
            id="successful",
            name="Charlie",
            on_track_published=AsyncMock(),
            on_negotiation_needed=successful_negotiation,
        )

        await room.add_participant(publisher)
        await room.add_participant(failed_subscriber)
        await room.add_participant(successful_subscriber)
        await room.activate_participant_media(failed_subscriber.id, [])
        await room.activate_participant_media(successful_subscriber.id, [])

        affected = await room.publish_track(publisher.id, FakeTrack("camera"))

        assert affected == {successful_subscriber.id}
        assert failed_tracks[0].stopped is True
        failed_negotiation.assert_not_called()
        successful_negotiation.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_unpublish_isolates_subscriber_failure(self, fake_media):
        room = Room("room-1")
        room.relay = FakeRelay()

        async def fail_unsubscription(*_args):
            raise RuntimeError("subscriber failed")

        failed_negotiation = MagicMock()
        successful_negotiation = MagicMock()
        publisher = Participant(id="publisher", name="Alice")
        failed_subscriber = Participant(
            id="failed",
            name="Bob",
            on_track_published=AsyncMock(),
            on_track_unpublished=fail_unsubscription,
            on_negotiation_needed=failed_negotiation,
        )
        successful_subscriber = Participant(
            id="successful",
            name="Charlie",
            on_track_published=AsyncMock(),
            on_track_unpublished=AsyncMock(),
            on_negotiation_needed=successful_negotiation,
        )

        await room.add_participant(publisher)
        await room.add_participant(failed_subscriber)
        await room.add_participant(successful_subscriber)
        await room.activate_participant_media(failed_subscriber.id, [])
        await room.activate_participant_media(successful_subscriber.id, [])
        await room.publish_track(publisher.id, FakeTrack("camera"))
        failed_negotiation.reset_mock()
        successful_negotiation.reset_mock()

        publication = room.publications[TrackKey(publisher.id, "camera")]
        affected = await room.unpublish_track(publisher.id, "camera")

        assert affected == {successful_subscriber.id}
        assert publication.sink.stopped is True
        assert publication.sink_track.stopped is True
        failed_negotiation.assert_not_called()
        successful_negotiation.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_negotiation_failure_does_not_stop_other_callbacks(self, fake_media):
        room = Room("room-1")
        room.relay = FakeRelay()

        failed_negotiation = MagicMock(side_effect=RuntimeError("send failed"))
        successful_negotiation = MagicMock()
        publisher = Participant(id="publisher", name="Alice")
        failed_subscriber = Participant(
            id="failed",
            name="Bob",
            on_track_published=AsyncMock(),
            on_negotiation_needed=failed_negotiation,
        )
        successful_subscriber = Participant(
            id="successful",
            name="Charlie",
            on_track_published=AsyncMock(),
            on_negotiation_needed=successful_negotiation,
        )

        await room.add_participant(publisher)
        await room.add_participant(failed_subscriber)
        await room.add_participant(successful_subscriber)
        await room.activate_participant_media(failed_subscriber.id, [])
        await room.activate_participant_media(successful_subscriber.id, [])

        affected = await room.publish_track(publisher.id, FakeTrack("camera"))

        assert affected == {failed_subscriber.id, successful_subscriber.id}
        failed_negotiation.assert_called_once_with()
        successful_negotiation.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_room_update_failure_does_not_stop_other_callbacks(self):
        room = Room("room-1")
        failed_update = MagicMock(side_effect=RuntimeError("send failed"))
        successful_update = MagicMock()
        failed_participant = Participant(
            id="failed",
            name="Alice",
            on_room_updated=failed_update,
        )
        successful_participant = Participant(
            id="successful",
            name="Bob",
            on_room_updated=successful_update,
        )

        await room.add_participant(failed_participant)
        await room.add_participant(successful_participant)

        await room.notify_room_updated()

        failed_update.assert_called_once_with(room)
        successful_update.assert_called_once_with(room)

    @pytest.mark.asyncio
    async def test_unpublish_cannot_overtake_publish(self, fake_media):
        room = Room("room-1")
        room.relay = FakeRelay()
        publish_started = asyncio.Event()
        allow_publish = asyncio.Event()
        operations = []

        async def publish_track(*_args):
            operations.append("publish-started")
            publish_started.set()
            await allow_publish.wait()
            operations.append("publish-finished")

        async def unpublish_track(*_args):
            operations.append("unpublished")

        def request_negotiation():
            operations.append("negotiated")

        publisher = Participant(id="publisher", name="Alice")
        subscriber = Participant(
            id="subscriber",
            name="Bob",
            on_track_published=publish_track,
            on_track_unpublished=unpublish_track,
            on_negotiation_needed=request_negotiation,
        )

        await room.add_participant(publisher)
        await room.add_participant(subscriber)
        await room.activate_participant_media(subscriber.id, [])

        publishing = asyncio.create_task(
            room.publish_track(publisher.id, FakeTrack("camera"))
        )
        await publish_started.wait()

        unpublishing = asyncio.create_task(room.unpublish_track(publisher.id, "camera"))
        await asyncio.sleep(0)

        assert unpublishing.done() is False
        assert TrackKey(publisher.id, "camera") in room.publications
        assert operations == ["publish-started"]

        allow_publish.set()
        await asyncio.gather(publishing, unpublishing)

        assert operations == [
            "publish-started",
            "publish-finished",
            "negotiated",
            "unpublished",
            "negotiated",
        ]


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

    @pytest.mark.asyncio
    async def test_close_logs_publication_cleanup_failure(self, caplog):
        room = Room("room-1")
        publication = MagicMock(spec=TrackPublication)
        publication.close.side_effect = RuntimeError("cleanup failed")
        room.publications[TrackKey("publisher", "camera")] = publication
        caplog.set_level("ERROR", logger="rooms")

        await room.close()

        assert "Room publication cleanup failed room=room-1" in caplog.text


class TestRoomManagerConcurrency:
    @pytest.mark.asyncio
    async def test_create_room_uses_human_friendly_id(self):
        manager = RoomManager()

        room = await manager.create_room(
            Participant(id="user-1", name="Alice")
        )

        parts = room.id.split("-")
        assert [len(part) for part in parts] == [3, 4, 3]
        assert all(part.isascii() and part.isalpha() and part.islower() for part in parts)

    @pytest.mark.asyncio
    async def test_create_room_retries_id_collision(self, monkeypatch):
        manager = RoomManager()
        manager.rooms["abc-defg-hij"] = Room("abc-defg-hij")
        generate_room_id = MagicMock(
            side_effect=["abc-defg-hij", "klm-nopq-rst"]
        )
        monkeypatch.setattr(
            rooms_module,
            "_generate_room_id",
            generate_room_id,
        )

        room = await manager.create_room(
            Participant(id="user-1", name="Alice")
        )

        assert room.id == "klm-nopq-rst"
        assert generate_room_id.call_count == 2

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
    async def test_join_room_adds_participant_directly(self):
        manager = RoomManager()
        creator = Participant(id="creator", name="Alice")
        guest = Participant(id="guest", name="Bob")

        room = await manager.create_room(creator)
        await manager.join_room(guest, room.id)

        assert room.participants == {
            creator.id: creator,
            guest.id: guest,
        }
        assert guest.room_id == room.id

    @pytest.mark.asyncio
    async def test_cleanup_failure_does_not_leave_closed_room_registered(self):
        manager = RoomManager()
        creator = Participant(id="creator", name="Alice")
        room = await manager.create_room(creator)

        publication = MagicMock(spec=TrackPublication)
        publication.close.side_effect = RuntimeError("cleanup failed")
        room.publications[TrackKey(creator.id, "camera")] = publication

        with pytest.raises(RuntimeError, match="cleanup failed"):
            await manager.leave_room(creator.id, room.id)

        assert room.id not in manager.rooms
        assert room.closed is True

    @pytest.mark.asyncio
    async def test_closed_manager_rejects_new_work(self):
        manager = RoomManager()
        await manager.close()

        with pytest.raises(ApplicationError) as error:
            await manager.create_room(Participant(id="user-1", name="Alice"))

        assert error.value.code is ErrorCode.ROOM_MANAGER_CLOSED
