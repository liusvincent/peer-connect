import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock

from errors import ApplicationError, ErrorCode
from meeting import MeetingHandler, MeetingState
from messages import (
    CreateRoomRequest,
    CreateUserRequest,
    JoinRoomRequest,
    WebRTCIceCandidate,
    WebRTCIceCandidateInfo,
    WebRTCOfferRequest,
    UpdateMediaStateRequest,
    IceServerInfo,
)
from rooms import Participant, Room, RoomManager
from webrtc import WebRTCSession


def make_participant(**overrides):
    kwargs = {
        "id": "user-1",
        "name": "john doe",
        "room_id": "room-1",
    }
    kwargs.update(overrides)
    return Participant(**kwargs)


def make_meeting():
    return MeetingHandler(
        room_manager=MagicMock(spec=RoomManager),
        send_message=MagicMock(),
        on_terminated=AsyncMock(),
    )


def make_webrtc():
    return WebRTCSession(
        publish_track=AsyncMock(),
        unpublish_track=AsyncMock(),
        on_terminated=AsyncMock(),
    )


class TestMeetingLifecycle:
    def test_starts_open_without_user_or_webrtc(self):
        handler = make_meeting()

        assert handler.state is MeetingState.CONNECTED
        assert handler.closed is False
        assert handler.media_ready is False
        assert handler.participant is None
        assert handler.webrtc is None

    @pytest.mark.asyncio
    async def test_close_clears_user_and_webrtc(self):
        handler = make_meeting()
        participant = make_participant()
        webrtc = MagicMock(spec=WebRTCSession)

        handler.participant = participant
        handler.webrtc = webrtc
        handler.state = MeetingState.MEDIA_ACTIVE

        await handler.close()

        assert handler.closed is True
        assert handler.state is MeetingState.CLOSED
        assert handler.media_ready is False
        assert handler.participant is None
        assert handler.webrtc is None

        handler.room_manager.leave_room.assert_awaited_once_with(
            participant_id="user-1",
            room_id="room-1",
        )
        webrtc.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_close_does_not_request_transport_termination(self):
        handler = make_meeting()

        await handler.close()

        handler.on_terminated.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_close_is_idempotent(self):
        handler = make_meeting()
        participant = make_participant()
        webrtc = MagicMock(spec=WebRTCSession)

        handler.participant = participant
        handler.webrtc = webrtc

        await handler.close()
        await handler.close()

        handler.room_manager.leave_room.assert_awaited_once_with(
            participant_id="user-1",
            room_id="room-1",
        )
        webrtc.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_concurrent_close_waits_for_cleanup(self):
        handler = make_meeting()
        participant = make_participant()
        webrtc = MagicMock(spec=WebRTCSession)
        cleanup_started = asyncio.Event()
        allow_cleanup = asyncio.Event()

        async def slow_leave_room(**_kwargs):
            cleanup_started.set()
            await allow_cleanup.wait()

        handler.participant = participant
        handler.webrtc = webrtc
        handler.room_manager.leave_room.side_effect = slow_leave_room

        first_close = asyncio.create_task(handler.close())
        await cleanup_started.wait()

        second_close = asyncio.create_task(handler.close())
        await asyncio.sleep(0)

        assert second_close.done() is False

        allow_cleanup.set()
        await asyncio.gather(first_close, second_close)

        handler.room_manager.leave_room.assert_awaited_once_with(
            participant_id="user-1",
            room_id="room-1",
        )
        webrtc.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_close_clears_resources_when_leaving_room_fails(self):
        handler = make_meeting()
        participant = make_participant()
        webrtc = MagicMock(spec=WebRTCSession)

        handler.participant = participant
        handler.webrtc = webrtc
        handler.room_manager.leave_room.side_effect = RuntimeError("leave failed")

        with pytest.raises(RuntimeError, match="leave failed"):
            await handler.close()

        assert handler.closed is True
        assert handler.participant is None
        assert handler.webrtc is None
        webrtc.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_webrtc_termination_closes_meeting_and_transport(self):
        handler = make_meeting()
        participant = make_participant()
        webrtc = MagicMock(spec=WebRTCSession)

        handler.participant = participant
        handler.webrtc = webrtc

        await handler._handle_webrtc_terminated()

        assert handler.closed is True
        assert handler.participant is None
        assert handler.webrtc is None

        handler.on_terminated.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_webrtc_termination_is_idempotent(self):
        handler = make_meeting()

        await handler._handle_webrtc_terminated()
        await handler._handle_webrtc_terminated()

        handler.on_terminated.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_webrtc_termination_still_terminates_when_close_fails(self):
        handler = make_meeting()
        handler.close = AsyncMock(side_effect=RuntimeError("cleanup failed"))

        with pytest.raises(RuntimeError, match="cleanup failed"):
            await handler._handle_webrtc_terminated()

        handler.on_terminated.assert_awaited_once_with()


class TestWebRTCOffers:
    @pytest.mark.asyncio
    async def test_offer_before_joining_room_is_rejected(self):
        handler = make_meeting()
        handler.participant = make_participant(room_id=None)
        handler.state = MeetingState.IDENTIFIED

        with pytest.raises(ApplicationError) as error:
            await handler.handle_webrtc_offer(
                WebRTCOfferRequest(
                    type="webrtc-offer",
                    request_id="request-1",
                    sdp="test-sdp",
                )
            )

        assert error.value.code is ErrorCode.INVALID_MEETING_STATE
        assert handler.webrtc is None

    @pytest.mark.asyncio
    async def test_offer_error_closes_meeting_and_reraises(self):
        handler = make_meeting()
        webrtc = MagicMock(spec=WebRTCSession)

        handler.participant = make_participant()
        handler.state = MeetingState.IN_ROOM
        webrtc.handle_offer.side_effect = RuntimeError("offer failed")
        handler.webrtc = webrtc

        with pytest.raises(RuntimeError, match="offer failed"):
            await handler.handle_webrtc_offer(
                WebRTCOfferRequest(
                    type="webrtc-offer",
                    request_id="request-1",
                    sdp="invalid-sdp",
                )
            )

        assert handler.closed is True
        assert handler.webrtc is None
        webrtc.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_offer_timeout_closes_meeting_and_returns_safe_error(self):
        handler = make_meeting()
        webrtc = MagicMock(spec=WebRTCSession)

        handler.participant = make_participant()
        handler.state = MeetingState.IN_ROOM
        webrtc.handle_offer.side_effect = TimeoutError
        handler.webrtc = webrtc

        with pytest.raises(ApplicationError) as error:
            await handler.handle_webrtc_offer(
                WebRTCOfferRequest(
                    type="webrtc-offer",
                    request_id="request-1",
                    sdp="test-sdp",
                )
            )

        assert error.value.code is ErrorCode.WEBRTC_UNAVAILABLE
        assert error.value.detail == "WebRTC negotiation timed out"
        assert handler.closed is True
        webrtc.close.assert_awaited_once_with()


class TestWebRTCIceCandidates:
    @pytest.mark.asyncio
    async def test_candidate_is_forwarded_to_webrtc_session(self):
        handler = make_meeting()
        webrtc = MagicMock(spec=WebRTCSession)
        webrtc.closed = False
        webrtc.pc = MagicMock(connectionState="connecting")
        handler.participant = make_participant()
        handler.state = MeetingState.IN_ROOM
        handler.webrtc = webrtc
        event = WebRTCIceCandidate(
            event_id="event-1",
            candidate=WebRTCIceCandidateInfo(
                candidate="candidate:1 1 udp 1 127.0.0.1 5000 typ host",
                sdp_mid="0",
                sdp_m_line_index=0,
            ),
        )

        await handler.handle_webrtc_ice_candidate(event)

        webrtc.add_ice_candidate.assert_awaited_once_with(
            event.candidate.candidate,
            event.candidate.sdp_mid,
            event.candidate.sdp_m_line_index,
        )

    @pytest.mark.asyncio
    async def test_end_of_candidates_is_forwarded_to_webrtc_session(self):
        handler = make_meeting()
        webrtc = MagicMock(spec=WebRTCSession)
        webrtc.closed = False
        webrtc.pc = MagicMock(connectionState="connecting")
        handler.participant = make_participant()
        handler.state = MeetingState.IN_ROOM
        handler.webrtc = webrtc
        event = WebRTCIceCandidate(event_id="event-1", candidate=None)

        await handler.handle_webrtc_ice_candidate(event)

        webrtc.add_ice_candidate.assert_awaited_once_with(None, None, None)

    @pytest.mark.asyncio
    async def test_invalid_candidate_returns_safe_application_error(self):
        handler = make_meeting()
        webrtc = MagicMock(spec=WebRTCSession)
        webrtc.closed = False
        webrtc.pc = MagicMock(connectionState="connecting")
        webrtc.add_ice_candidate.side_effect = ValueError("invalid")
        handler.participant = make_participant()
        handler.state = MeetingState.IN_ROOM
        handler.webrtc = webrtc
        event = WebRTCIceCandidate(
            event_id="event-1",
            candidate=WebRTCIceCandidateInfo(
                candidate="invalid",
                sdp_mid="0",
                sdp_m_line_index=0,
            ),
        )

        with pytest.raises(ApplicationError) as error:
            await handler.handle_webrtc_ice_candidate(event)

        assert error.value.code is ErrorCode.INVALID_MESSAGE
        assert error.value.detail == "Invalid ICE candidate"


class TestMediaActivation:
    @pytest.mark.asyncio
    async def test_webrtc_ready_transitions_to_media_active(self):
        handler = make_meeting()
        handler.participant = make_participant()
        handler.state = MeetingState.IN_ROOM

        webrtc = MagicMock(spec=WebRTCSession)
        webrtc.closed = False
        webrtc.pc = MagicMock(connectionState="connected")
        webrtc.incoming_tracks = {}
        handler.webrtc = webrtc

        await handler.handle_webrtc_ready()

        assert handler.state is MeetingState.MEDIA_ACTIVE
        handler.room_manager.activate_participant_media.assert_awaited_once_with(
            participant_id="user-1",
            room_id="room-1",
            incoming_tracks=[],
        )

    @pytest.mark.asyncio
    async def test_webrtc_ready_before_joining_room_is_rejected(self):
        handler = make_meeting()
        handler.participant = make_participant(room_id=None)
        handler.state = MeetingState.IDENTIFIED

        with pytest.raises(ApplicationError) as error:
            await handler.handle_webrtc_ready()

        assert error.value.code is ErrorCode.INVALID_MEETING_STATE


class TestRoomRequests:
    @pytest.mark.asyncio
    async def test_updates_participant_media_state(self):
        handler = make_meeting()
        handler.participant = make_participant()
        handler.state = MeetingState.MEDIA_ACTIVE

        response = await handler.handle_update_media_state(
            UpdateMediaStateRequest(
                type="update-media-state",
                request_id="request-1",
                camera_enabled=True,
                microphone_enabled=False,
            )
        )

        handler.room_manager.update_media_state.assert_awaited_once_with(
            participant_id="user-1",
            room_id="room-1",
            camera_enabled=True,
            microphone_enabled=False,
        )
        assert response.type == "media-state-updated"
        assert response.request_id == "request-1"

    @pytest.mark.asyncio
    async def test_create_user_transitions_to_identified(self, monkeypatch):
        handler = make_meeting()
        ice_servers = [IceServerInfo(urls=["stun:stun.example.com:3478"])]
        create_ice_servers = MagicMock(return_value=ice_servers)
        monkeypatch.setattr("meeting.create_client_ice_servers", create_ice_servers)

        response = await handler.handle_create_user(
            CreateUserRequest(
                type="create-user",
                request_id="request-1",
                user_name="Alice",
            )
        )

        assert handler.state is MeetingState.IDENTIFIED
        assert handler.participant is not None
        assert response.id == handler.participant.id
        assert response.ice_servers == ice_servers
        create_ice_servers.assert_called_once_with(handler.participant.id)

    @pytest.mark.asyncio
    async def test_room_request_before_create_user_is_rejected(self):
        handler = make_meeting()

        request = CreateRoomRequest(
            type="create-room",
            request_id="request-1",
        )

        with pytest.raises(ApplicationError) as error:
            await handler.handle_create_room(request)

        assert error.value.code is ErrorCode.INVALID_MEETING_STATE
        assert handler.state is MeetingState.CONNECTED
        assert handler.closed is False

    @pytest.mark.asyncio
    async def test_successful_join_transitions_to_in_room(self):
        handler = make_meeting()
        participant = make_participant(room_id=None)
        room = Room("room-1")
        handler.participant = participant
        handler.state = MeetingState.IDENTIFIED
        handler.room_manager.join_room.return_value = room

        await handler.handle_join_room(
            JoinRoomRequest(
                type="join-room",
                request_id="request-1",
                room_id=room.id,
            )
        )

        assert handler.state is MeetingState.IN_ROOM

    @pytest.mark.asyncio
    async def test_room_error_does_not_close_meeting(self):
        handler = make_meeting()
        handler.participant = make_participant(room_id=None)
        handler.state = MeetingState.IDENTIFIED

        handler.room_manager.join_room.side_effect = ApplicationError(
            ErrorCode.ROOM_NOT_FOUND
        )

        request = JoinRoomRequest(
            type="join-room",
            request_id="request-1",
            room_id="invalid",
        )

        with pytest.raises(ApplicationError) as error:
            await handler.handle_join_room(request)

        assert error.value.code is ErrorCode.ROOM_NOT_FOUND

        handler.room_manager.join_room.assert_awaited_once_with(
            handler.participant,
            "invalid",
        )
        assert handler.state is MeetingState.IDENTIFIED
        assert handler.closed is False
