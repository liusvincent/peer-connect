import asyncio
from unittest.mock import AsyncMock

import pytest
from aiortc import (
    MediaStreamTrack,
    RTCPeerConnection,
    RTCConfiguration,
    RTCSessionDescription,
    VideoStreamTrack,
)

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
            assert subscription.sender.track is track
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
            assert subscription.sender.track is None
            assert subscription.transceiver.direction == "recvonly"
            assert track.readyState == "ended"
            assert session.outgoing_subscriptions == {}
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

        offer = await client.createOffer()
        await client.setLocalDescription(offer)

        answer_sdp, outgoing_media = await session.handle_offer(
            client.localDescription.sdp
        )
        await client.setRemoteDescription(
            RTCSessionDescription(sdp=answer_sdp, type="answer")
        )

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
