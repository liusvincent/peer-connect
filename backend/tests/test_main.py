from unittest.mock import AsyncMock, MagicMock

import pytest

from main import shutdown_server
from rooms import RoomManager
from webtransport import WebTransportProtocol


@pytest.mark.asyncio
async def test_shutdown_server_closes_resources_in_ownership_order():
    operations = []
    server = MagicMock()
    protocol = MagicMock(spec=WebTransportProtocol)
    room_manager = MagicMock(spec=RoomManager)

    server.close.side_effect = lambda: operations.append("server")

    async def shutdown_protocol():
        operations.append("protocol")

    async def close_rooms():
        operations.append("rooms")

    protocol.shutdown = AsyncMock(side_effect=shutdown_protocol)
    room_manager.close = AsyncMock(side_effect=close_rooms)

    await shutdown_server(server, {protocol}, room_manager)

    assert operations == ["server", "protocol", "rooms"]
