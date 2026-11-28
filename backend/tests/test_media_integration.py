import asyncio
from unittest.mock import AsyncMock

import pytest
from aiortc import (
    RTCPeerConnection,
    RTCConfiguration,
    RTCSessionDescription,
    VideoStreamTrack,
)

from meeting import MeetingHandler
from messages import (
    CreateRoomRequest,
    CreateUserRequest,
    JoinRoomRequest,
    LeaveRoomRequest,
    WebRTCAnswerResponse,
    WebRTCOfferNeeded,
    WebRTCOfferRequest,
)
from rooms import RoomManager
from webrtc import WebRTCSession


def attach_local_webrtc(
    handler: MeetingHandler,
    configuration: RTCConfiguration,
) -> None:
    handler.webrtc = WebRTCSession(
        publish_track=handler._publish_track,
        unpublish_track=handler._unpublish_track,
        on_terminate=handler._handle_webrtc_terminated,
        configuration=configuration,
    )


def ensure_receiving_capacity(
    client: RTCPeerConnection,
    event: WebRTCOfferNeeded,
) -> None:
    for kind in ("audio", "video"):
        desired_capacity = sum(hint.kind == kind for hint in event.media_hint)
        available_capacity = sum(
            transceiver.kind == kind
            and transceiver.direction in ("recvonly", "sendrecv")
            for transceiver in client.getTransceivers()
        )

        for _ in range(available_capacity, desired_capacity):
            client.addTransceiver(kind, direction="recvonly")


def latest_offer_needed(messages: list[object]) -> WebRTCOfferNeeded:
    return next(
        message
        for message in reversed(messages)
        if isinstance(message, WebRTCOfferNeeded)
    )


async def negotiate(
    client: RTCPeerConnection,
    handler: MeetingHandler,
    request_id: str,
) -> WebRTCAnswerResponse:
    offer = await client.createOffer()
    await client.setLocalDescription(offer)

    response = await handler.handle_webrtc_offer(
        WebRTCOfferRequest(
            type="webrtc-offer",
            request_id=request_id,
            sdp=client.localDescription.sdp,
        )
    )
    assert isinstance(response, WebRTCAnswerResponse)

    await client.setRemoteDescription(
        RTCSessionDescription(sdp=response.sdp, type="answer")
    )
    return response


@pytest.mark.asyncio
async def test_two_participants_relay_and_remove_video_track():
    configuration = RTCConfiguration(iceServers=[])
    room_manager = RoomManager()
    first_messages = []
    second_messages = []
    first_handler = MeetingHandler(
        room_manager=room_manager,
        send_message=first_messages.append,
        on_terminated=AsyncMock(),
    )
    second_handler = MeetingHandler(
        room_manager=room_manager,
        send_message=second_messages.append,
        on_terminated=AsyncMock(),
    )
    first_client = RTCPeerConnection(configuration=configuration)
    second_client = RTCPeerConnection(configuration=configuration)
    first_client_video = VideoStreamTrack()
    second_client_video = VideoStreamTrack()
    second_client_tracks = asyncio.Queue()

    @second_client.on("track")
    def on_second_client_track(track):
        second_client_tracks.put_nowait(track)

    try:
        first_user = await first_handler.handle_create_user(
            CreateUserRequest(
                type="create-user",
                request_id="create-first-user",
                user_name="first user",
            )
        )
        second_user = await second_handler.handle_create_user(
            CreateUserRequest(
                type="create-user",
                request_id="create-second-user",
                user_name="second user",
            )
        )
        created_room = await first_handler.handle_create_room(
            CreateRoomRequest(
                type="create-room",
                request_id="create-room",
            )
        )
        room_id = created_room.room.id
        await second_handler.handle_join_room(
            JoinRoomRequest(
                type="join-room",
                request_id="join-room",
                room_id=room_id,
            )
        )

        attach_local_webrtc(first_handler, configuration)
        attach_local_webrtc(second_handler, configuration)
        first_client.addTrack(first_client_video)
        second_client.addTrack(second_client_video)

        await negotiate(first_client, first_handler, "first-initial-offer")
        await negotiate(second_client, second_handler, "second-initial-offer")
        await first_handler.handle_webrtc_ready()
        await second_handler.handle_webrtc_ready()

        first_event = latest_offer_needed(first_messages)
        second_event = latest_offer_needed(second_messages)
        ensure_receiving_capacity(first_client, first_event)
        ensure_receiving_capacity(second_client, second_event)

        await negotiate(first_client, first_handler, "first-subscription-offer")
        second_answer = await negotiate(
            second_client,
            second_handler,
            "second-subscription-offer",
        )

        first_participant_id = first_user.id
        second_participant_id = second_user.id
        room = room_manager.rooms[room_id]

        assert set(room.participants) == {
            first_participant_id,
            second_participant_id,
        }
        assert len(room.publications) == 2
        assert {
            media.participant_id for media in second_answer.media_info
        } == {first_participant_id}

        relayed_track = await asyncio.wait_for(
            second_client_tracks.get(),
            timeout=5,
        )
        relayed_frame = await asyncio.wait_for(relayed_track.recv(), timeout=10)

        assert relayed_track.kind == "video"
        assert relayed_frame.width > 0
        assert relayed_frame.height > 0

        await first_handler.handle_leave_room(
            LeaveRoomRequest(
                type="leave-room",
                request_id="first-leaves",
            )
        )

        removal_event = latest_offer_needed(second_messages)
        ensure_receiving_capacity(second_client, removal_event)
        removal_answer = await negotiate(
            second_client,
            second_handler,
            "remove-first-subscription",
        )

        assert removal_event.media_hint == []
        assert removal_answer.media_info == []
        assert second_handler.webrtc is not None
        assert second_handler.webrtc.outgoing_subscriptions == {}
        assert set(room.participants) == {second_participant_id}
        assert all(
            key.publisher_id == second_participant_id for key in room.publications
        )
    finally:
        await first_handler.close()
        await second_handler.close()
        await first_client.close()
        await second_client.close()
        await room_manager.close()
