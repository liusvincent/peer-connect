import os


def _positive_seconds(name: str, default: float) -> float:
    raw_value = os.getenv(name)

    if raw_value is None:
        return default

    try:
        value = float(raw_value)
    except ValueError as error:
        raise ValueError(f"{name} must be a number") from error

    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")

    return value


WEBRTC_NEGOTIATION_TIMEOUT_SECONDS = _positive_seconds(
    "PEER_CONNECT_WEBRTC_NEGOTIATION_TIMEOUT",
    30,
)
WEBTRANSPORT_HEARTBEAT_INTERVAL_SECONDS = _positive_seconds(
    "PEER_CONNECT_WEBTRANSPORT_HEARTBEAT_INTERVAL",
    20,
)
WEBTRANSPORT_HEARTBEAT_TIMEOUT_SECONDS = _positive_seconds(
    "PEER_CONNECT_WEBTRANSPORT_HEARTBEAT_TIMEOUT",
    10,
)
SERVER_SHUTDOWN_TIMEOUT_SECONDS = _positive_seconds(
    "PEER_CONNECT_SERVER_SHUTDOWN_TIMEOUT",
    15,
)
QUIC_IDLE_TIMEOUT_SECONDS = _positive_seconds(
    "PEER_CONNECT_QUIC_IDLE_TIMEOUT",
    60,
)
