import base64
import hashlib
import hmac
import time

import settings
from messages import IceServerInfo


def create_client_ice_servers(
    user_id: str,
    *,
    current_time: int | None = None,
) -> list[IceServerInfo]:
    """Build browser ICE configuration with optional temporary TURN access."""
    servers = []

    if settings.STUN_URLS:
        servers.append(IceServerInfo(urls=list(settings.STUN_URLS)))

    if settings.TURN_URLS and settings.TURN_SECRET:
        timestamp = int(time.time()) if current_time is None else current_time
        expires_at = timestamp + settings.TURN_CREDENTIAL_TTL_SECONDS
        username = f"{expires_at}:{user_id}"
        digest = hmac.new(
            settings.TURN_SECRET.encode(),
            username.encode(),
            hashlib.sha1,
        ).digest()
        credential = base64.b64encode(digest).decode()

        servers.append(
            IceServerInfo(
                urls=list(settings.TURN_URLS),
                username=username,
                credential=credential,
            )
        )

    return servers
