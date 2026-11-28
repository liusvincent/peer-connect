from enum import StrEnum


class ErrorCode(StrEnum):
    INTERNAL_SERVER_ERROR = "internal-server-error"
    INVALID_MESSAGE = "invalid-message"
    REQUEST_NOT_IMPLEMENTED = "request-not-implemented"

    MEETING_ENDED = "meeting-ended"
    INVALID_MEETING_STATE = "invalid-meeting-state"
    USER_NOT_CREATED = "user-not-created"
    USER_NOT_IN_ROOM = "user-not-in-room"
    WEBRTC_UNAVAILABLE = "webrtc-unavailable"

    ROOM_CLOSED = "room-closed"
    ROOM_MANAGER_CLOSED = "room-manager-closed"
    ROOM_NOT_FOUND = "room-not-found"
    PARTICIPANT_NOT_FOUND = "participant-not-found"
    PARTICIPANT_ALREADY_JOINED = "participant-already-joined"


class ApplicationError(Exception):
    """An expected application failure that is safe to return to the client."""

    def __init__(
        self,
        code: ErrorCode,
        detail: str | None = None,
    ) -> None:
        self.code = code
        self.detail = detail
        super().__init__(detail or code.value)
