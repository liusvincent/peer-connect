import pytest
from pydantic import ValidationError

from messages import (
    CreateUserRequest,
    JoinRoomRequest,
    UpdateMediaStateRequest,
    WebRTCIceCandidate,
    parse_client_message,
    serialize_server_message,
)


@pytest.fixture
def client_message():
    return {
        "type": "create-user",
        "request_id": "request-1",
        "user_name": "Alice",
    }


def test_parse_client_message(client_message):
    result = parse_client_message(client_message)

    assert isinstance(result, CreateUserRequest)
    assert result.request_id == "request-1"
    assert result.user_name == "Alice"


def test_parse_client_message_rejects_invalid():
    with pytest.raises(ValidationError):
        parse_client_message(
            {
                "type": "invalid-type",
                "request_id": "request-1",
            }
        )


def test_parse_join_room_requires_room_id():
    message = parse_client_message(
        {
            "type": "join-room",
            "request_id": "request-1",
            "room_id": "room-1",
        }
    )

    assert isinstance(message, JoinRoomRequest)
    assert message.room_id == "room-1"

    with pytest.raises(ValidationError):
        parse_client_message(
            {
                "type": "join-room",
                "request_id": "request-1",
            }
        )

    with pytest.raises(ValidationError):
        parse_client_message(
            {
                "type": "join-lobby",
                "request_id": "request-1",
                "room_id": "room-1",
            }
        )


def test_parse_media_state_update():
    message = parse_client_message(
        {
            "type": "update-media-state",
            "request_id": "request-1",
            "microphone_enabled": False,
        }
    )

    assert isinstance(message, UpdateMediaStateRequest)
    assert message.camera_enabled is None
    assert message.microphone_enabled is False

    with pytest.raises(ValidationError):
        parse_client_message(
            {
                "type": "update-media-state",
                "request_id": "request-2",
            }
        )


@pytest.mark.parametrize(
    "candidate",
    [
        {
            "candidate": "candidate:1 1 udp 1 127.0.0.1 5000 typ host",
            "sdp_mid": "0",
            "sdp_m_line_index": 0,
        },
        None,
    ],
    ids=["candidate", "end-of-candidates"],
)
def test_parse_webrtc_ice_candidate_event(candidate):
    message = parse_client_message(
        {
            "type": "webrtc-ice-candidate",
            "event_id": "event-1",
            "candidate": candidate,
        }
    )

    assert isinstance(message, WebRTCIceCandidate)
    assert message.event_id == "event-1"

    if candidate is None:
        assert message.candidate is None
    else:
        assert message.candidate is not None
        assert message.candidate.candidate == candidate["candidate"]
        assert message.candidate.sdp_mid == "0"
        assert message.candidate.sdp_m_line_index == 0


def test_joined_room_serialization_has_no_lobby_or_roles():
    result = serialize_server_message(
        {
            "type": "joined-room",
            "request_id": "request-1",
            "room": {
                "id": "room-1",
                "participants": {
                    "user-1": {
                        "id": "user-1",
                        "name": "Alice",
                        "camera_enabled": False,
                        "microphone_enabled": False,
                    }
                },
            },
        }
    )

    assert result == {
        "type": "joined-room",
        "request_id": "request-1",
        "room": {
            "id": "room-1",
            "participants": {
                "user-1": {
                    "id": "user-1",
                    "name": "Alice",
                    "camera_enabled": False,
                    "microphone_enabled": False,
                }
            },
        },
    }


@pytest.fixture
def server_message():
    return {
        "type": "message-error",
        "message": "invalid-message",
    }


def test_serialize_server_message(server_message):
    result = serialize_server_message(server_message)

    assert result == server_message


def test_serialize_server_message_rejects_invalid():
    with pytest.raises(ValidationError):
        serialize_server_message({"type": "message-error"})


def test_serialize_request_error():
    result = serialize_server_message(
        {
            "type": "request-error",
            "request_id": "request-1",
            "message": "The requested room no longer exists",
        }
    )

    assert result == {
        "type": "request-error",
        "request_id": "request-1",
        "message": "The requested room no longer exists",
    }


def test_serialize_user_response_with_ice_servers():
    result = serialize_server_message(
        {
            "type": "user-answer",
            "request_id": "request-1",
            "id": "user-1",
            "ice_servers": [
                {
                    "urls": ["stun:stun.example.com:3478"],
                    "username": None,
                    "credential": None,
                },
                {
                    "urls": ["turn:turn.example.com:3478?transport=udp"],
                    "username": "4600:user-1",
                    "credential": "temporary-credential",
                },
            ],
        }
    )

    assert result == {
        "type": "user-answer",
        "request_id": "request-1",
        "id": "user-1",
        "ice_servers": [
            {
                "urls": ["stun:stun.example.com:3478"],
                "username": None,
                "credential": None,
            },
            {
                "urls": ["turn:turn.example.com:3478?transport=udp"],
                "username": "4600:user-1",
                "credential": "temporary-credential",
            },
        ],
    }
