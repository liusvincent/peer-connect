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
    WebRTCIceCandidate,
    WebRTCIceCandidateInfo,
)
from rooms import RoomManager
from webrtc import WebRTCSession


pytestmark = pytest.mark.integration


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


def extract_ice_candidates(
    sdp: str,
) -> tuple[str, list[WebRTCIceCandidateInfo]]:
    lines = []
    candidates = []
    media_line_index = -1
    media_mid = None

    for line in sdp.splitlines():
        if line.startswith("m="):
            media_line_index += 1
            media_mid = None
        elif line.startswith("a=mid:"):
            media_mid = line.removeprefix("a=mid:")
        elif line.startswith("a=candidate:"):
            candidates.append(
                WebRTCIceCandidateInfo(
                    candidate=line.removeprefix("a="),
                    sdp_mid=media_mid,
                    sdp_m_line_index=media_line_index,
                )
            )
            continue
        elif line == "a=end-of-candidates":
            continue

        lines.append(line)

    return "\r\n".join(lines) + "\r\n", candidates


async def negotiate(
    client: RTCPeerConnection,
    handler: MeetingHandler,
    request_id: str,
) -> WebRTCAnswerResponse:
    offer = await client.createOffer()
    await client.setLocalDescription(offer)
    offer_sdp = client.localDescription.sdp
    candidates = []

    if client.remoteDescription is None:
        offer_sdp, candidates = extract_ice_candidates(offer_sdp)

    response = await handler.handle_webrtc_offer(
        WebRTCOfferRequest(
            type="webrtc-offer",
            request_id=request_id,
            sdp=offer_sdp,
        )
    )
    assert isinstance(response, WebRTCAnswerResponse)

    for index, candidate in enumerate(candidates):
        await handler.handle_webrtc_ice_candidate(
            WebRTCIceCandidate(
                type="webrtc-ice-candidate",
                event_id=f"{request_id}-candidate-{index}",
                candidate=candidate,
            )
        )

    if candidates:
        await handler.handle_webrtc_ice_candidate(
            WebRTCIceCandidate(
                type="webrtc-ice-candidate",
                event_id=f"{request_id}-end-of-candidates",
                candidate=None,
            )
        )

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


@pytest.mark.asyncio
async def test_receive_only_participant_can_receive_then_publish_video():
    configuration = RTCConfiguration(iceServers=[])
    room_manager = RoomManager()
    publisher_messages = []
    subscriber_messages = []
    publisher = MeetingHandler(
        room_manager=room_manager,
        send_message=publisher_messages.append,
        on_terminated=AsyncMock(),
    )
    subscriber = MeetingHandler(
        room_manager=room_manager,
        send_message=subscriber_messages.append,
        on_terminated=AsyncMock(),
    )
    publisher_client = RTCPeerConnection(configuration=configuration)
    subscriber_client = RTCPeerConnection(configuration=configuration)
    publisher_video = VideoStreamTrack()
    subscriber_tracks = asyncio.Queue()

    @subscriber_client.on("track")
    def on_subscriber_track(track):
        subscriber_tracks.put_nowait(track)

    try:
        publisher_user = await publisher.handle_create_user(
            CreateUserRequest(
                type="create-user",
                request_id="create-publisher",
                user_name="publisher",
            )
        )
        subscriber_user = await subscriber.handle_create_user(
            CreateUserRequest(
                type="create-user",
                request_id="create-subscriber",
                user_name="subscriber",
            )
        )
        created_room = await publisher.handle_create_room(
            CreateRoomRequest(
                type="create-room",
                request_id="create-receive-only-room",
            )
        )
        room_id = created_room.room.id
        await subscriber.handle_join_room(
            JoinRoomRequest(
                type="join-room",
                request_id="join-receive-only-room",
                room_id=room_id,
            )
        )

        attach_local_webrtc(publisher, configuration)
        attach_local_webrtc(subscriber, configuration)
        publisher_client.addTrack(publisher_video)
        subscriber_client.addTransceiver("video", direction="recvonly")

        await negotiate(publisher_client, publisher, "publisher-initial-offer")
        await negotiate(subscriber_client, subscriber, "subscriber-initial-offer")
        await publisher.handle_webrtc_ready()
        await subscriber.handle_webrtc_ready()

        subscription_event = latest_offer_needed(subscriber_messages)
        ensure_receiving_capacity(subscriber_client, subscription_event)
        answer = await negotiate(
            subscriber_client,
            subscriber,
            "subscriber-video-offer",
        )

        relayed_track = await asyncio.wait_for(
            subscriber_tracks.get(),
            timeout=5,
        )
        relayed_frame = await asyncio.wait_for(relayed_track.recv(), timeout=10)

        assert relayed_track.kind == "video"
        assert relayed_frame.width > 0
        assert relayed_frame.height > 0
        assert {media.participant_id for media in answer.media_info} == {
            publisher_user.id
        }
        assert subscriber.webrtc is not None
        assert subscriber.webrtc.incoming_tracks == {}
        assert len(room_manager.rooms[room_id].publications) == 1

        subscriber_client.addTrack(VideoStreamTrack())
        await negotiate(
            subscriber_client,
            subscriber,
            "subscriber-publish-video",
        )

        assert {
            key.publisher_id
            for key in room_manager.rooms[room_id].publications
        } == {publisher_user.id, subscriber_user.id}
    finally:
        await publisher.close()
        await subscriber.close()
        await publisher_client.close()
        await subscriber_client.close()
        await room_manager.close()
