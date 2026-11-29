import os


def _positive_seconds(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError as error:
        raise ValueError(f"{name} must be a number") from error

    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")

    return value


def _urls(name: str, default: str = "") -> tuple[str, ...]:
    value = os.getenv(name, default)
    return tuple(url.strip() for url in value.split(",") if url.strip())


STUN_URLS = _urls(
    "PEER_CONNECT_STUN_URLS",
    "stun:stun.l.google.com:19302",
)
TURN_URLS = _urls("PEER_CONNECT_TURN_URLS")
TURN_SECRET = os.getenv("PEER_CONNECT_TURN_SECRET", "").strip() or None

try:
    TURN_CREDENTIAL_TTL_SECONDS = int(
        os.getenv("PEER_CONNECT_TURN_CREDENTIAL_TTL", "3600")
    )
except ValueError as error:
    raise ValueError("PEER_CONNECT_TURN_CREDENTIAL_TTL must be an integer") from error

if TURN_CREDENTIAL_TTL_SECONDS <= 0:
    raise ValueError("PEER_CONNECT_TURN_CREDENTIAL_TTL must be greater than zero")

if bool(TURN_URLS) != bool(TURN_SECRET):
    raise ValueError(
        "PEER_CONNECT_TURN_URLS and PEER_CONNECT_TURN_SECRET "
        "must be configured together"
    )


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
