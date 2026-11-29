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


def _positive_int(name: str, default: int) -> int:
    raw_value = os.getenv(name)

    if raw_value is None:
        return default

    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error

    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")

    return value


def _urls(name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    raw_value = os.getenv(name)

    if raw_value is None:
        return default

    return tuple(url.strip() for url in raw_value.split(",") if url.strip())


def _optional_secret(name: str) -> str | None:
    raw_value = os.getenv(name)

    if raw_value is None:
        return None

    value = raw_value.strip()
    return value or None


STUN_URLS = _urls(
    "PEER_CONNECT_STUN_URLS",
    ("stun:stun.l.google.com:19302",),
)
TURN_URLS = _urls("PEER_CONNECT_TURN_URLS")
TURN_SECRET = _optional_secret("PEER_CONNECT_TURN_SECRET")
TURN_CREDENTIAL_TTL_SECONDS = _positive_int(
    "PEER_CONNECT_TURN_CREDENTIAL_TTL",
    3600,
)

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
