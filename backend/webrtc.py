from aiortc import (
    RTCPeerConnection,
    RTCSessionDescription,
    MediaStreamTrack,
    RTCRtpSender,
    RTCRtpTransceiver,
    RTCConfiguration,
    RTCIceServer,
)
from aiortc.sdp import candidate_from_sdp

from typing import Callable, Awaitable
from dataclasses import dataclass

import asyncio
import logging

import settings


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OutgoingMediaHint:
    participant_id: str
    track_id: str
    kind: str


@dataclass(frozen=True)
class OutgoingMediaInfo(OutgoingMediaHint):
    mid: str


@dataclass(slots=True)
class TrackSubscription:
    publisher_id: str
    track_id: str
    track: MediaStreamTrack
    sender: RTCRtpSender
    transceiver: RTCRtpTransceiver
    closed: bool = False

    def close(self) -> None:
        if self.closed:
            return

        self.closed = True

        try:
            self.sender.replaceTrack(None)

            if self.transceiver.direction == "sendrecv":
                self.transceiver.direction = "recvonly"
            elif self.transceiver.direction == "sendonly":
                self.transceiver.direction = "inactive"
        finally:
            self.track.stop()


class WebRTCSession:
    def __init__(
        self,
        publish_track: Callable[[MediaStreamTrack], Awaitable[None]],
        unpublish_track: Callable[[str], Awaitable[None]],
        on_terminate: Callable[[], Awaitable[None]],
        configuration: RTCConfiguration | None = None,
    ) -> None:
        if configuration is None:
            configuration = RTCConfiguration(
                iceServers=(
                    [RTCIceServer(urls=list(settings.STUN_URLS))]
                    if settings.STUN_URLS
                    else []
                ),
            )

        self.pc = RTCPeerConnection(configuration=configuration)

        # handles local tracks
        self.incoming_tracks: dict[str, MediaStreamTrack] = {}
        # handles remote tracks
        self.outgoing_subscriptions: dict[tuple[str, str], TrackSubscription] = {}

        self.closed = False
        self.negotiation_lock = asyncio.Lock()

        self.publish_track = publish_track
        self.unpublish_track = unpublish_track
        self.on_terminate = on_terminate

        @self.pc.on("track")
        async def on_track(track: MediaStreamTrack):
            if self.closed:
                track.stop()
                return

            track_id = track.id
            self.incoming_tracks[track_id] = track

            @track.on("ended")
            async def on_ended() -> None:
                removed = self.incoming_tracks.pop(track_id, None)
                if removed is None:
                    return
                await self.unpublish_track(track_id)

            await self.publish_track(track)

        @self.pc.on("connectionstatechange")
        async def on_connectionstatechange():
            logger.info(
                "WebRTC connection state changed",
                extra={"connection_state": self.pc.connectionState},
            )

            if self.closed:
                return

            if self.pc.connectionState in ("failed", "closed"):
                await self.on_terminate()

    async def handle_offer(self, sdp: str) -> tuple[str, list[OutgoingMediaInfo]]:
        """Handle the offer created by the browser
        returns the sdp answer
        """
        async with self.negotiation_lock:
            if self.closed:
                raise RuntimeError("WebRTC session is closed")

            async with asyncio.timeout(settings.WEBRTC_NEGOTIATION_TIMEOUT_SECONDS):
                offer = RTCSessionDescription(sdp=sdp, type="offer")
                await self.pc.setRemoteDescription(offer)

                answer = await self.pc.createAnswer()
                await self.pc.setLocalDescription(answer)

            media = self._get_outgoing_media()

            return self.pc.localDescription.sdp, media

    async def add_ice_candidate(
        self,
        candidate_sdp: str | None,
        sdp_mid: str | None = None,
        sdp_m_line_index: int | None = None,
    ) -> None:
        """Add a browser ICE candidate, or signal end-of-candidates."""
        async with self.negotiation_lock:
            if self.closed:
                raise RuntimeError("WebRTC session is closed")

            if candidate_sdp is None:
                await self.pc.addIceCandidate(None)
                return

            try:
                candidate = candidate_from_sdp(candidate_sdp.removeprefix("candidate:"))
                candidate.sdpMid = sdp_mid
                candidate.sdpMLineIndex = sdp_m_line_index
                await self.pc.addIceCandidate(candidate)
            except (AssertionError, IndexError, TypeError, ValueError) as error:
                raise ValueError("Invalid ICE candidate") from error

    async def add_remote_participant_track(
        self,
        publisher_id: str,
        track_id: str,
        track: MediaStreamTrack,
    ) -> bool:
        """Attach another participant's track
        affects outgoing_subscriptions
        """
        async with self.negotiation_lock:
            if self.closed:
                track.stop()
                raise RuntimeError("WebRTC session is closed")

            key = (publisher_id, track_id)

            if key in self.outgoing_subscriptions:
                track.stop()
                return False

            try:
                sender = self.pc.addTrack(track)
            except BaseException:
                track.stop()
                raise

            transceiver = next(
                (
                    transceiver
                    for transceiver in self.pc.getTransceivers()
                    if transceiver.sender is sender
                ),
                None,
            )

            if transceiver is None:
                sender.replaceTrack(None)
                track.stop()
                raise RuntimeError("WebRTC sender has no transceiver")

            self.outgoing_subscriptions[key] = TrackSubscription(
                publisher_id=publisher_id,
                track_id=track_id,
                track=track,
                sender=sender,
                transceiver=transceiver,
            )
            return True

    async def remove_remote_participant_track(
        self,
        publisher_id: str,
        track_id: str,
    ) -> bool:
        async with self.negotiation_lock:
            if self.closed:
                raise RuntimeError("WebRTC session is closed")

            key = (publisher_id, track_id)
            subscription = self.outgoing_subscriptions.pop(key, None)

            if subscription is None:
                return False

            subscription.close()
            return True

    async def close(self) -> None:
        async with self.negotiation_lock:
            if self.closed:
                return

            self.closed = True

            self.incoming_tracks.clear()

            subscriptions = list(self.outgoing_subscriptions.values())
            self.outgoing_subscriptions.clear()

            for subscription in subscriptions:
                subscription.close()

            await self.pc.close()

    def _get_outgoing_media(self) -> list[OutgoingMediaInfo]:
        media = []

        for subscription in self.outgoing_subscriptions.values():
            if subscription.closed:
                continue

            mid = subscription.transceiver.mid

            if mid is None:
                continue

            media.append(
                OutgoingMediaInfo(
                    mid=mid,
                    participant_id=subscription.publisher_id,
                    track_id=subscription.track_id,
                    kind=subscription.track.kind,
                )
            )

        return media

    def _get_media_hints(self) -> list[OutgoingMediaHint]:
        hints = []

        for subscription in self.outgoing_subscriptions.values():
            if subscription.closed:
                continue

            hints.append(
                OutgoingMediaHint(
                    participant_id=subscription.publisher_id,
                    track_id=subscription.track_id,
                    kind=subscription.track.kind,
                )
            )

        return hints
