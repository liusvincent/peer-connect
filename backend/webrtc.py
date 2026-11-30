from __future__ import annotations

from aiortc import (
    RTCPeerConnection,
    RTCSessionDescription,
    MediaStreamError,
    MediaStreamTrack,
    RTCRtpSender,
    RTCRtpTransceiver,
    RTCConfiguration,
    RTCIceServer,
)
from aiortc.sdp import candidate_from_sdp

from typing import Callable, Awaitable
from dataclasses import dataclass
from fractions import Fraction
from time import monotonic

from av import AudioFrame, VideoFrame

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
class OutgoingTrackSlot:
    track: ReusableMediaTrack
    sender: RTCRtpSender
    transceiver: RTCRtpTransceiver
    subscription: TrackSubscription | None = None
    closed: bool = False

    @property
    def kind(self) -> str:
        return self.track.kind

    def attach(self, subscription: TrackSubscription) -> None:
        if self.closed:
            raise RuntimeError("WebRTC track slot is closed")
        if self.subscription is not None:
            raise RuntimeError("WebRTC track slot is already occupied")

        self.subscription = subscription
        self.track.replace_source(subscription.track)

        if self.kind == "video":
            # A reused RTP stream needs an immediate keyframe for the browser's
            # existing decoder to display its new source.
            self.sender._send_keyframe()

    def detach(self, subscription: TrackSubscription) -> None:
        if self.subscription is not subscription:
            return

        self.subscription = None
        self.track.replace_source(None)

    def close(self) -> None:
        if self.closed:
            return

        self.closed = True
        self.subscription = None
        self.track.stop()


class ReusableMediaTrack(MediaStreamTrack):
    """Keep one RTP sender alive while switching the source behind its slot."""

    def __init__(self, kind: str) -> None:
        super().__init__()
        self.kind = kind
        self._source: MediaStreamTrack | None = None
        self._source_changed = asyncio.Event()
        self._clock_started_at: float | None = None
        self._last_pts = -1

    def replace_source(self, source: MediaStreamTrack | None) -> None:
        if source is not None and source.kind != self.kind:
            raise ValueError("Track source kind does not match its slot")

        previous = self._source
        self._source = source
        self._source_changed.set()

        if previous is not None and previous is not source:
            previous.stop()

    async def recv(self):
        while self.readyState == "live":
            source = self._source

            if source is None:
                self._source_changed.clear()
                if self._source is None:
                    await self._source_changed.wait()
                continue

            try:
                frame = await source.recv()
            except MediaStreamError:
                if self._source is source:
                    self._source = None
                continue

            if self._source is not source:
                continue

            return self._copy_with_continuous_timestamp(frame)

        raise MediaStreamError

    def stop(self) -> None:
        if self.readyState == "ended":
            return

        source = self._source
        self._source = None
        self._source_changed.set()

        if source is not None:
            source.stop()

        super().stop()

    def _copy_with_continuous_timestamp(self, frame):
        if isinstance(frame, VideoFrame):
            copied = VideoFrame.from_ndarray(
                frame.to_ndarray(),
                format=frame.format.name,
            )

            copied.pts = self._next_pts(clock_rate=90_000, minimum_step=1)
            copied.time_base = Fraction(1, 90_000)
            return copied

        if isinstance(frame, AudioFrame):
            copied = AudioFrame.from_ndarray(
                frame.to_ndarray(),
                format=frame.format.name,
                layout=frame.layout.name,
            )
            copied.sample_rate = frame.sample_rate

            copied.pts = self._next_pts(
                clock_rate=frame.sample_rate,
                minimum_step=frame.samples,
            )
            copied.time_base = Fraction(1, frame.sample_rate)
            return copied

        raise MediaStreamError

    def _next_pts(self, *, clock_rate: int, minimum_step: int) -> int:
        now = monotonic()

        if self._clock_started_at is None:
            self._clock_started_at = now

        wall_clock_pts = int((now - self._clock_started_at) * clock_rate)
        self._last_pts = max(wall_clock_pts, self._last_pts + minimum_step)
        return self._last_pts


@dataclass(slots=True)
class TrackSubscription:
    publisher_id: str
    track_id: str
    track: MediaStreamTrack
    slot: OutgoingTrackSlot
    closed: bool = False

    @property
    def sender(self) -> RTCRtpSender:
        return self.slot.sender

    @property
    def transceiver(self) -> RTCRtpTransceiver:
        return self.slot.transceiver

    def close(self) -> None:
        if self.closed:
            return

        self.closed = True
        self.slot.detach(self)


class WebRTCSession:
    def __init__(
        self,
        publish_track: Callable[[MediaStreamTrack], Awaitable[None]],
        unpublish_track: Callable[[str], Awaitable[None]],
        on_terminate: Callable[[], Awaitable[None]],
        configuration: RTCConfiguration | None = None,
        participant_id: str = "unknown",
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
        self.outgoing_slots: list[OutgoingTrackSlot] = []

        self.closed = False
        self.negotiation_lock = asyncio.Lock()

        self.publish_track = publish_track
        self.unpublish_track = unpublish_track
        self.on_terminate = on_terminate
        self.participant_id = participant_id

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
                "WebRTC connection state changed participant=%s state=%s",
                self.participant_id,
                self.pc.connectionState,
            )

            if self.closed:
                return

            if self.pc.connectionState in ("failed", "closed"):
                await self.on_terminate()

    async def handle_offer(self, sdp: str) -> tuple[str, list[OutgoingMediaInfo]]:
        """Handle the offer created by the browser
        returns the sdp answer
        """
        started_at = monotonic()

        async with self.negotiation_lock:
            if self.closed:
                raise RuntimeError("WebRTC session is closed")

            async with asyncio.timeout(settings.WEBRTC_NEGOTIATION_TIMEOUT_SECONDS):
                offer = RTCSessionDescription(sdp=sdp, type="offer")
                await self.pc.setRemoteDescription(offer)

                answer = await self.pc.createAnswer()
                await self.pc.setLocalDescription(answer)

            media = self._get_outgoing_media()

            logger.debug(
                "WebRTC negotiation completed participant=%s duration_ms=%d "
                "subscriptions=%s",
                self.participant_id,
                int((monotonic() - started_at) * 1000),
                len(media),
            )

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

            slot = next(
                (
                    slot
                    for slot in self.outgoing_slots
                    if slot.kind == track.kind and slot.subscription is None
                ),
                None,
            )
            created_slot = slot is None

            if slot is None:
                slot_track = ReusableMediaTrack(track.kind)

                try:
                    sender = self.pc.addTrack(slot_track)
                except BaseException:
                    slot_track.stop()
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
                    slot_track.stop()
                    track.stop()
                    raise RuntimeError("WebRTC sender has no transceiver")

                slot = OutgoingTrackSlot(
                    track=slot_track,
                    sender=sender,
                    transceiver=transceiver,
                )
                self.outgoing_slots.append(slot)

            subscription = TrackSubscription(
                publisher_id=publisher_id,
                track_id=track_id,
                track=track,
                slot=slot,
            )
            slot.attach(subscription)
            self.outgoing_subscriptions[key] = subscription

            logger.debug(
                "Track subscription attached participant=%s publisher=%s "
                "track=%s kind=%s slot=%s",
                self.participant_id,
                publisher_id,
                track_id,
                track.kind,
                "created" if created_slot else "reused",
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
            logger.debug(
                "Track subscription detached participant=%s publisher=%s track=%s",
                self.participant_id,
                publisher_id,
                track_id,
            )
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

            slots = list(self.outgoing_slots)
            self.outgoing_slots.clear()

            for slot in slots:
                slot.close()

            await self.pc.close()
            logger.debug("WebRTC session closed participant=%s", self.participant_id)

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
