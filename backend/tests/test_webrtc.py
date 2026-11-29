import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiortc import (
    AudioStreamTrack,
    MediaStreamTrack,
    RTCPeerConnection,
    RTCConfiguration,
    RTCRtpReceiver,
    RTCSessionDescription,
    VideoStreamTrack,
)

import settings
import webrtc
from webrtc import WebRTCSession


class StubVideoTrack(MediaStreamTrack):
    kind = "video"

    async def recv(self):
        raise RuntimeError("stub track has no frames")


def make_session() -> WebRTCSession:
    return WebRTCSession(
        publish_track=AsyncMock(),
        unpublish_track=AsyncMock(),
        on_terminate=AsyncMock(),
    )


def test_default_configuration_uses_configured_stun_servers(monkeypatch):
    peer_connection = MagicMock()
    peer_connection.on.side_effect = lambda _event: lambda handler: handler
    peer_connection_factory = MagicMock(return_value=peer_connection)
    monkeypatch.setattr(webrtc, "RTCPeerConnection", peer_connection_factory)
    monkeypatch.setattr(
        settings,
        "STUN_URLS",
        (
            "stun:stun-1.example.com:3478",
            "stun:stun-2.example.com:3478",
        ),
    )

    WebRTCSession(
        publish_track=AsyncMock(),
        unpublish_track=AsyncMock(),
        on_terminate=AsyncMock(),
    )

    configuration = peer_connection_factory.call_args.kwargs["configuration"]

    assert len(configuration.iceServers) == 1
    assert configuration.iceServers[0].urls == [
        "stun:stun-1.example.com:3478",
        "stun:stun-2.example.com:3478",
    ]


async def negotiate(
    client: RTCPeerConnection,
    session: WebRTCSession,
):
    offer = await client.createOffer()
    await client.setLocalDescription(offer)

    answer_sdp, outgoing_media = await session.handle_offer(client.localDescription.sdp)
    await client.setRemoteDescription(
        RTCSessionDescription(sdp=answer_sdp, type="answer")
    )
    return outgoing_media


def ensure_receiving_capacity(
    client: RTCPeerConnection,
    *,
    kind: str,
    desired_capacity: int,
) -> None:
    available_capacity = sum(
        transceiver.kind == kind and transceiver.direction in ("recvonly", "sendrecv")
        for transceiver in client.getTransceivers()
    )

    for _ in range(available_capacity, desired_capacity):
        client.addTransceiver(kind, direction="recvonly")


async def packets_received(receiver: RTCRtpReceiver) -> int:
    report = await receiver.getStats()
    return sum(
        stat.packetsReceived for stat in report.values() if stat.type == "inbound-rtp"
    )


class TestTrackSubscriptionLifecycle:
    @pytest.mark.asyncio
    async def test_add_stores_complete_subscription(self):
        session = make_session()
        track = StubVideoTrack()

        try:
            added = await session.add_remote_participant_track(
                publisher_id="publisher-1",
                track_id="track-1",
                track=track,
            )

            subscription = session.outgoing_subscriptions[("publisher-1", "track-1")]

            assert added is True
            assert subscription.publisher_id == "publisher-1"
            assert subscription.track_id == "track-1"
            assert subscription.track is track
            assert subscription.sender.track is subscription.slot.track
            assert subscription.slot.subscription is subscription
            assert subscription.transceiver.sender is subscription.sender
            assert subscription.closed is False
        finally:
            await session.close()

    @pytest.mark.asyncio
    async def test_duplicate_stops_rejected_relay_track(self):
        session = make_session()
        first_track = StubVideoTrack()
        duplicate_track = StubVideoTrack()

        try:
            await session.add_remote_participant_track(
                "publisher-1",
                "track-1",
                first_track,
            )

            added = await session.add_remote_participant_track(
                "publisher-1",
                "track-1",
                duplicate_track,
            )

            assert added is False
            assert first_track.readyState == "live"
            assert duplicate_track.readyState == "ended"
        finally:
            await session.close()

    @pytest.mark.asyncio
    async def test_remove_closes_subscription(self):
        session = make_session()
        track = StubVideoTrack()

        try:
            await session.add_remote_participant_track(
                "publisher-1",
                "track-1",
                track,
            )
            subscription = session.outgoing_subscriptions[("publisher-1", "track-1")]

            removed = await session.remove_remote_participant_track(
                "publisher-1",
                "track-1",
            )

            assert removed is True
            assert subscription.closed is True
            assert subscription.sender.track is subscription.slot.track
            assert subscription.slot.subscription is None
            assert track.readyState == "ended"
            assert session.outgoing_subscriptions == {}
        finally:
            await session.close()

    @pytest.mark.asyncio
    async def test_reuses_idle_slot_without_replacing_its_sender_track(self):
        session = make_session()
        first_track = StubVideoTrack()
        replacement_track = StubVideoTrack()

        try:
            await session.add_remote_participant_track(
                "publisher-1",
                "track-1",
                first_track,
            )
            first_subscription = session.outgoing_subscriptions[
                ("publisher-1", "track-1")
            ]
            slot = first_subscription.slot
            sender_track = first_subscription.sender.track

            await session.remove_remote_participant_track(
                "publisher-1",
                "track-1",
            )
            await session.add_remote_participant_track(
                "publisher-2",
                "track-2",
                replacement_track,
            )

            replacement_subscription = session.outgoing_subscriptions[
                ("publisher-2", "track-2")
            ]

            assert replacement_subscription.slot is slot
            assert replacement_subscription.sender.track is sender_track
            assert len(session.outgoing_slots) == 1
            assert first_track.readyState == "ended"
            assert replacement_track.readyState == "live"
        finally:
            await session.close()

    @pytest.mark.asyncio
    async def test_session_close_closes_all_subscriptions(self):
        session = make_session()
        tracks = [StubVideoTrack(), StubVideoTrack()]

        await session.add_remote_participant_track(
            "publisher-1",
            "track-1",
            tracks[0],
        )
        await session.add_remote_participant_track(
            "publisher-2",
            "track-2",
            tracks[1],
        )
        subscriptions = list(session.outgoing_subscriptions.values())

        await session.close()
        await session.close()

        assert session.closed is True
        assert session.outgoing_subscriptions == {}
        assert all(subscription.closed for subscription in subscriptions)
        assert all(track.readyState == "ended" for track in tracks)

    @pytest.mark.asyncio
    async def test_closed_session_stops_rejected_relay_track(self):
        session = make_session()
        await session.close()
        track = StubVideoTrack()

        with pytest.raises(RuntimeError, match="WebRTC session is closed"):
            await session.add_remote_participant_track(
                "publisher-1",
                "track-1",
                track,
            )

        assert track.readyState == "ended"


@pytest.mark.asyncio
async def test_offer_processing_times_out_and_releases_negotiation_lock(monkeypatch):
    session = make_session()

    async def never_set_remote_description(_offer):
        await asyncio.Event().wait()

    monkeypatch.setattr(settings, "WEBRTC_NEGOTIATION_TIMEOUT_SECONDS", 0.01)
    session.pc.setRemoteDescription = never_set_remote_description

    try:
        with pytest.raises(TimeoutError):
            await session.handle_offer("test-sdp")

        assert session.negotiation_lock.locked() is False
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_add_ice_candidate_converts_browser_candidate():
    session = make_session()
    session.pc.addIceCandidate = AsyncMock()

    try:
        await session.add_ice_candidate(
            "candidate:1 1 udp 2122260223 192.0.2.1 5000 typ host",
            sdp_mid="0",
            sdp_m_line_index=0,
        )

        candidate = session.pc.addIceCandidate.await_args.args[0]

        assert candidate.foundation == "1"
        assert candidate.component == 1
        assert candidate.protocol == "udp"
        assert candidate.ip == "192.0.2.1"
        assert candidate.port == 5000
        assert candidate.type == "host"
        assert candidate.sdpMid == "0"
        assert candidate.sdpMLineIndex == 0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_add_ice_candidate_accepts_end_of_candidates():
    session = make_session()
    session.pc.addIceCandidate = AsyncMock()

    try:
        await session.add_ice_candidate(None)

        session.pc.addIceCandidate.assert_awaited_once_with(None)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_add_ice_candidate_rejects_invalid_candidate():
    session = make_session()
    session.pc.addIceCandidate = AsyncMock()

    try:
        with pytest.raises(ValueError, match="Invalid ICE candidate"):
            await session.add_ice_candidate("not-a-candidate")

        session.pc.addIceCandidate.assert_not_awaited()
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_real_peer_connection_exchanges_video_tracks():
    configuration = RTCConfiguration(iceServers=[])
    published_tracks: asyncio.Queue[MediaStreamTrack] = asyncio.Queue()
    client_tracks: asyncio.Queue[MediaStreamTrack] = asyncio.Queue()

    async def publish_track(track: MediaStreamTrack) -> None:
        await published_tracks.put(track)

    session = WebRTCSession(
        publish_track=publish_track,
        unpublish_track=AsyncMock(),
        on_terminate=AsyncMock(),
        configuration=configuration,
    )
    client = RTCPeerConnection(configuration=configuration)
    client_video = VideoStreamTrack()
    subscribed_video = VideoStreamTrack()

    @client.on("track")
    def on_track(track: MediaStreamTrack) -> None:
        client_tracks.put_nowait(track)

    try:
        client.addTrack(client_video)
        await session.add_remote_participant_track(
            publisher_id="participant-2",
            track_id="camera-2",
            track=subscribed_video,
        )

        outgoing_media = await negotiate(client, session)

        backend_track = await asyncio.wait_for(published_tracks.get(), timeout=5)
        relayed_track = await asyncio.wait_for(client_tracks.get(), timeout=5)
        backend_frame, relayed_frame = await asyncio.gather(
            asyncio.wait_for(backend_track.recv(), timeout=10),
            asyncio.wait_for(relayed_track.recv(), timeout=10),
        )

        assert backend_track.kind == "video"
        assert relayed_track.kind == "video"
        assert backend_frame.width > 0
        assert backend_frame.height > 0
        assert relayed_frame.width > 0
        assert relayed_frame.height > 0
        assert len(outgoing_media) == 1
        assert outgoing_media[0].participant_id == "participant-2"
        assert outgoing_media[0].track_id == "camera-2"
        assert outgoing_media[0].kind == "video"
        assert outgoing_media[0].mid is not None
    finally:
        await client.close()
        await session.close()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_real_renegotiation_reuses_anonymous_receiving_capacity():
    configuration = RTCConfiguration(iceServers=[])
    session = WebRTCSession(
        publish_track=AsyncMock(),
        unpublish_track=AsyncMock(),
        on_terminate=AsyncMock(),
        configuration=configuration,
    )
    client = RTCPeerConnection(configuration=configuration)
    client_video = VideoStreamTrack()
    first_video = VideoStreamTrack()
    second_video = VideoStreamTrack()
    replacement_video = VideoStreamTrack()

    try:
        client.addTrack(client_video)
        assert await negotiate(client, session) == []

        await session.add_remote_participant_track(
            "participant-1",
            "camera-1",
            first_video,
        )
        await session.add_remote_participant_track(
            "participant-2",
            "camera-2",
            second_video,
        )
        ensure_receiving_capacity(client, kind="video", desired_capacity=2)

        initial_media = await negotiate(client, session)
        initial_mid_by_participant = {
            media.participant_id: media.mid for media in initial_media
        }
        transceiver_count = len(client.getTransceivers())

        assert initial_mid_by_participant.keys() == {
            "participant-1",
            "participant-2",
        }
        assert len(set(initial_mid_by_participant.values())) == 2

        first_transceiver = next(
            transceiver
            for transceiver in client.getTransceivers()
            if transceiver.mid == initial_mid_by_participant["participant-1"]
        )
        second_transceiver = next(
            transceiver
            for transceiver in client.getTransceivers()
            if transceiver.mid == initial_mid_by_participant["participant-2"]
        )
        first_receiver_track = first_transceiver.receiver.track

        await asyncio.gather(
            asyncio.wait_for(first_receiver_track.recv(), timeout=10),
            asyncio.wait_for(second_transceiver.receiver.track.recv(), timeout=10),
        )

        await session.remove_remote_participant_track(
            "participant-1",
            "camera-1",
        )
        ensure_receiving_capacity(client, kind="video", desired_capacity=1)

        remaining_media = await negotiate(client, session)
        remaining_subscription = session.outgoing_subscriptions[
            ("participant-2", "camera-2")
        ]

        assert [media.participant_id for media in remaining_media] == ["participant-2"]
        assert (
            remaining_subscription.transceiver.mid
            == initial_mid_by_participant["participant-2"]
        )
        assert remaining_subscription.transceiver.currentDirection == "sendonly"

        second_packets_before = await packets_received(second_transceiver.receiver)
        await asyncio.sleep(0.1)
        second_packets_after = await packets_received(second_transceiver.receiver)

        assert second_packets_after > second_packets_before

        await session.add_remote_participant_track(
            "participant-3",
            "camera-3",
            replacement_video,
        )
        ensure_receiving_capacity(client, kind="video", desired_capacity=2)

        replacement_media = await negotiate(client, session)
        replacement_mid_by_participant = {
            media.participant_id: media.mid for media in replacement_media
        }

        assert len(client.getTransceivers()) == transceiver_count
        assert replacement_mid_by_participant == {
            "participant-2": initial_mid_by_participant["participant-2"],
            "participant-3": initial_mid_by_participant["participant-1"],
        }
        assert remaining_subscription.transceiver.currentDirection == "sendonly"
        assert first_transceiver.receiver.track is first_receiver_track

        replacement_frame = await asyncio.wait_for(
            first_receiver_track.recv(),
            timeout=10,
        )

        assert replacement_frame.width > 0
        assert replacement_frame.height > 0
    finally:
        await client.close()
        await session.close()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_real_renegotiation_reuses_audio_slot_with_decoded_frames():
    configuration = RTCConfiguration(iceServers=[])
    session = WebRTCSession(
        publish_track=AsyncMock(),
        unpublish_track=AsyncMock(),
        on_terminate=AsyncMock(),
        configuration=configuration,
    )
    client = RTCPeerConnection(configuration=configuration)
    client_audio = AudioStreamTrack()
    first_audio = AudioStreamTrack()
    replacement_audio = AudioStreamTrack()

    try:
        client.addTrack(client_audio)
        await session.add_remote_participant_track(
            "participant-1",
            "microphone-1",
            first_audio,
        )

        initial_media = await negotiate(client, session)
        initial_mid = initial_media[0].mid
        transceiver = next(
            item for item in client.getTransceivers() if item.mid == initial_mid
        )
        receiver_track = transceiver.receiver.track
        initial_frame = await asyncio.wait_for(receiver_track.recv(), timeout=10)

        assert initial_frame.sample_rate > 0

        await session.remove_remote_participant_track(
            "participant-1",
            "microphone-1",
        )
        await negotiate(client, session)
        await session.add_remote_participant_track(
            "participant-2",
            "microphone-2",
            replacement_audio,
        )

        replacement_media = await negotiate(client, session)
        replacement_frame = await asyncio.wait_for(
            receiver_track.recv(),
            timeout=10,
        )

        assert replacement_media[0].mid == initial_mid
        assert replacement_media[0].participant_id == "participant-2"
        assert replacement_frame.sample_rate > 0
    finally:
        await client.close()
        await session.close()
