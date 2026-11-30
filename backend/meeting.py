import asyncio
import logging
from messages import (
    ClientRequest,
    ServerResponse,
    ServerMessage,
    CreateRoomRequest,
    CreateUserRequest,
    JoinRoomRequest,
    JoinedRoomResponse,
    LeaveRoomRequest,
    LeftRoomResponse,
    WebRTCOfferRequest,
    WebRTCAnswerResponse,
    WebRTCOfferNeeded,
    WebRTCIceCandidate,
    CreateUserResponse,
    RoomUpdated,
    UpdateMediaStateRequest,
    MediaStateUpdatedResponse,
)

from rooms import Participant, RoomManager, Room
from errors import ApplicationError, ErrorCode
from ice_servers import create_client_ice_servers
from aiortc import MediaStreamTrack
from webrtc import WebRTCSession
from typing import Callable, Awaitable
from uuid import uuid4
from enum import StrEnum


logger = logging.getLogger(__name__)


class MeetingState(StrEnum):
    CONNECTED = "connected"
    IDENTIFIED = "identified"
    IN_ROOM = "in-room"
    MEDIA_ACTIVE = "media-active"
    CLOSED = "closed"


class MeetingHandler:
    """Handler for meeting logic of a participant's session"""

    def __init__(
        self,
        room_manager: RoomManager,
        send_message: Callable[[ServerMessage], None],
        on_terminated: Callable[[], Awaitable[None]],
        session_id: str = "unknown",
    ) -> None:
        self.room_manager = room_manager
        self.send_message = send_message
        self.on_terminated = on_terminated
        self.session_id = session_id

        self.participant: Participant | None = None
        self.webrtc: WebRTCSession | None = None
        self.state = MeetingState.CONNECTED
        self._close_lock = asyncio.Lock()

    @property
    def closed(self) -> bool:
        return self.state is MeetingState.CLOSED

    @property
    def media_ready(self) -> bool:
        return self.state is MeetingState.MEDIA_ACTIVE

    def _require_state(self, *allowed: MeetingState) -> None:
        if self.closed:
            raise ApplicationError(ErrorCode.MEETING_ENDED)

        if self.state not in allowed:
            expected = ", ".join(state.value for state in allowed)
            raise ApplicationError(
                ErrorCode.INVALID_MEETING_STATE,
                detail=f"expected {expected}; current state is {self.state.value}",
            )

    def _is_open(self) -> None:
        if self.closed:
            raise ApplicationError(ErrorCode.MEETING_ENDED)

    def _require_participant(self) -> Participant:
        self._is_open()

        participant = self.participant

        if participant is None:
            raise ApplicationError(ErrorCode.USER_NOT_CREATED)

        return participant

    def _require_participant_in_room(self) -> tuple[Participant, str]:
        participant = self._require_participant()

        if participant.room_id is None:
            raise ApplicationError(ErrorCode.USER_NOT_IN_ROOM)

        return participant, participant.room_id

    async def _handle_webrtc_terminated(self) -> None:
        if self.closed:
            return

        try:
            await self.close()
        finally:
            await self.on_terminated()

    async def handle_webrtc_offer(self, request: ClientRequest) -> ServerResponse:
        self._require_state(MeetingState.IN_ROOM, MeetingState.MEDIA_ACTIVE)

        assert isinstance(request, WebRTCOfferRequest)

        if self.webrtc is None:
            participant = self._require_participant()
            self.webrtc = WebRTCSession(
                self._publish_track,
                self._unpublish_track,
                self._handle_webrtc_terminated,
                participant_id=participant.id,
            )

        try:
            answer_sdp, outgoing_media = await self.webrtc.handle_offer(request.sdp)
        except TimeoutError as error:
            await self.close()
            raise ApplicationError(
                ErrorCode.WEBRTC_UNAVAILABLE,
                detail="WebRTC negotiation timed out",
            ) from error
        except Exception:
            await self.close()
            raise

        return WebRTCAnswerResponse(
            request_id=request.request_id, sdp=answer_sdp, media_info=outgoing_media
        )

    async def handle_webrtc_ice_candidate(
        self,
        event: WebRTCIceCandidate,
    ) -> None:
        self._require_state(MeetingState.IN_ROOM, MeetingState.MEDIA_ACTIVE)
        webrtc = self._require_webrtc()
        candidate = event.candidate

        try:
            await webrtc.add_ice_candidate(
                candidate.candidate if candidate else None,
                candidate.sdp_mid if candidate else None,
                candidate.sdp_m_line_index if candidate else None,
            )
        except ValueError as error:
            raise ApplicationError(
                ErrorCode.INVALID_MESSAGE,
                detail="Invalid ICE candidate",
            ) from error

    async def _publish_track(self, track: MediaStreamTrack):
        """Callback helper function: for WebRTCSession
        If an incoming track arrives from this participant,
        Publish it to the other participants in room
        """
        if not self.media_ready:
            return

        participant, room_id = self._require_participant_in_room()

        logger.debug(
            "Track published participant=%s room=%s track=%s kind=%s",
            participant.id,
            room_id,
            track.id,
            track.kind,
        )

        await self.room_manager.publish_track(
            participant_id=participant.id,
            room_id=room_id,
            track=track,
        )

    async def _unpublish_track(self, track_id: str) -> None:
        """Callback helper function: for WebRTCSession"""
        if not self.media_ready:
            return

        participant, room_id = self._require_participant_in_room()

        logger.debug(
            "Track unpublished participant=%s room=%s track=%s",
            participant.id,
            room_id,
            track_id,
        )

        await self.room_manager.unpublish_track(
            participant_id=participant.id,
            room_id=room_id,
            track_id=track_id,
        )

    async def handle_create_user(self, request: ClientRequest) -> ServerResponse:
        self._require_state(MeetingState.CONNECTED)

        assert isinstance(request, CreateUserRequest)

        user_id = str(uuid4())
        user_name = request.user_name

        self.participant = Participant(
            id=user_id,
            name=user_name,
            on_track_published=self._subscribe_to_track,
            on_track_unpublished=self._unsubscribe_from_track,
            on_negotiation_needed=self._request_negotiation,
            on_room_updated=self._send_room_update,
        )
        self.state = MeetingState.IDENTIFIED

        logger.info(
            "Participant created session=%s participant=%s name=%r",
            self.session_id,
            user_id,
            user_name if len(user_name) <= 64 else f"{user_name[:61]}...",
        )

        return CreateUserResponse(
            request_id=request.request_id,
            id=user_id,
            ice_servers=create_client_ice_servers(user_id),
        )

    async def _subscribe_to_track(
        self,
        publisher_id: str,
        track_id: str,
        track: MediaStreamTrack,
    ) -> None:
        """Callback helper function: for Participant
        if another participant in room has published a track,
        this participant should receive it
        """
        webrtc = self.webrtc

        if (
            self.closed
            or webrtc is None
            or webrtc.closed
            or webrtc.pc.connectionState in ("failed", "closed")
        ):
            track.stop()
            return

        await webrtc.add_remote_participant_track(
            publisher_id=publisher_id,
            track_id=track_id,
            track=track,
        )

    async def _unsubscribe_from_track(
        self,
        publisher_id: str,
        track_id: str,
    ) -> None:
        """Callback helper function: for Participant"""
        webrtc = self.webrtc

        if (
            self.closed
            or webrtc is None
            or webrtc.closed
            or webrtc.pc.connectionState in ("failed", "closed")
        ):
            return

        await webrtc.remove_remote_participant_track(
            publisher_id,
            track_id,
        )

    def _request_negotiation(self) -> None:
        webrtc = self.webrtc

        if (
            self.closed
            or webrtc is None
            or webrtc.closed
            or webrtc.pc.connectionState in ("failed", "closed")
        ):
            return

        participant = self.participant
        logger.debug(
            "WebRTC negotiation requested participant=%s subscriptions=%s",
            participant.id if participant else "unknown",
            len(webrtc.outgoing_subscriptions),
        )

        self.send_message(
            WebRTCOfferNeeded(
                event_id=str(uuid4()),
                media_hint=webrtc._get_media_hints(),
            )
        )

    def _send_room_update(self, room: Room) -> None:
        self.send_message(
            RoomUpdated(
                event_id=str(uuid4()),
                room=room,
            )
        )

    def _require_webrtc(self) -> WebRTCSession:
        self._is_open()

        webrtc = self.webrtc

        if (
            webrtc is None
            or webrtc.closed
            or webrtc.pc.connectionState in ("failed", "closed")
        ):
            raise ApplicationError(ErrorCode.WEBRTC_UNAVAILABLE)

        return webrtc

    async def handle_webrtc_ready(self) -> None:
        if self.state is MeetingState.MEDIA_ACTIVE:
            return

        self._require_state(MeetingState.IN_ROOM)
        participant, room_id = self._require_participant_in_room()
        webrtc = self._require_webrtc()

        # Enable publication before taking the current-track snapshot so a track
        # arriving during activation is published instead of being missed.
        self.state = MeetingState.MEDIA_ACTIVE
        incoming_tracks = list(webrtc.incoming_tracks.values())

        try:
            await self.room_manager.activate_participant_media(
                participant_id=participant.id,
                room_id=room_id,
                incoming_tracks=incoming_tracks,
            )
        except Exception:
            await self.close()
            raise

        logger.info(
            "Participant media activated participant=%s room=%s tracks=%s",
            participant.id,
            room_id,
            len(incoming_tracks),
        )

    async def handle_join_room(self, request: ClientRequest) -> ServerResponse:
        assert isinstance(request, JoinRoomRequest)

        self._require_state(MeetingState.IDENTIFIED)
        participant = self._require_participant()

        room = await self.room_manager.join_room(
            participant,
            request.room_id,
        )
        self.state = MeetingState.IN_ROOM

        return JoinedRoomResponse(
            request_id=request.request_id,
            room=room,
        )

    async def handle_create_room(self, request: ClientRequest) -> ServerResponse:
        assert isinstance(request, CreateRoomRequest)

        self._require_state(MeetingState.IDENTIFIED)
        participant = self._require_participant()

        room = await self.room_manager.create_room(
            participant,
        )
        self.state = MeetingState.IN_ROOM

        return JoinedRoomResponse(
            request_id=request.request_id,
            room=room,
        )

    async def handle_leave_room(self, request: ClientRequest) -> ServerResponse:
        assert isinstance(request, LeaveRoomRequest)

        self._require_state(MeetingState.IN_ROOM, MeetingState.MEDIA_ACTIVE)
        _, room_id = self._require_participant_in_room()

        await self.close()

        return LeftRoomResponse(
            request_id=request.request_id,
            room_id=room_id,
        )

    async def handle_update_media_state(
        self,
        request: ClientRequest,
    ) -> ServerResponse:
        assert isinstance(request, UpdateMediaStateRequest)

        self._require_state(MeetingState.IN_ROOM, MeetingState.MEDIA_ACTIVE)
        participant, room_id = self._require_participant_in_room()

        await self.room_manager.update_media_state(
            participant_id=participant.id,
            room_id=room_id,
            camera_enabled=request.camera_enabled,
            microphone_enabled=request.microphone_enabled,
        )

        logger.debug(
            "Participant media state updated participant=%s room=%s "
            "camera=%s microphone=%s",
            participant.id,
            room_id,
            request.camera_enabled,
            request.microphone_enabled,
        )

        return MediaStateUpdatedResponse(request_id=request.request_id)

    async def close(self) -> None:
        async with self._close_lock:
            if self.closed:
                return

            self.state = MeetingState.CLOSED

            participant = self.participant
            webrtc = self.webrtc
            room_id = participant.room_id if participant else None

            try:
                if participant and room_id:
                    await self.room_manager.leave_room(
                        participant_id=participant.id,
                        room_id=room_id,
                    )
            finally:
                try:
                    if webrtc is not None:
                        await webrtc.close()
                finally:
                    self.webrtc = None
                    self.participant = None
