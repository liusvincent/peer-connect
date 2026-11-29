import asyncio
import signal
from unittest.mock import AsyncMock, MagicMock

import pytest

import main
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


@pytest.mark.asyncio
async def test_shutdown_timeout_still_attempts_room_cleanup(monkeypatch):
    server = MagicMock()
    protocol = MagicMock(spec=WebTransportProtocol)
    room_manager = MagicMock(spec=RoomManager)

    async def never_finishes():
        await asyncio.Event().wait()

    monkeypatch.setattr(main.settings, "SERVER_SHUTDOWN_TIMEOUT_SECONDS", 0.01)
    protocol.shutdown = AsyncMock(side_effect=never_finishes)
    room_manager.close = AsyncMock()

    await shutdown_server(server, {protocol}, room_manager)

    server.close.assert_called_once_with()
    room_manager.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_shutdown_signals_trigger_graceful_shutdown(monkeypatch):
    server = MagicMock()
    room_manager = MagicMock(spec=RoomManager)
    configuration = MagicMock()
    shutdown = AsyncMock()
    loop = asyncio.get_running_loop()
    remove_signal_handler = MagicMock()
    installed_signals = []

    def add_signal_handler(received_signal, callback):
        installed_signals.append(received_signal)
        callback()

    monkeypatch.setattr(loop, "add_signal_handler", add_signal_handler)
    monkeypatch.setattr(loop, "remove_signal_handler", remove_signal_handler)
    monkeypatch.setattr(
        main,
        "QuicConfiguration",
        MagicMock(return_value=configuration),
    )
    monkeypatch.setattr(main, "RoomManager", MagicMock(return_value=room_manager))
    monkeypatch.setattr(main, "serve", AsyncMock(return_value=server))
    monkeypatch.setattr(main, "shutdown_server", shutdown)

    await main.main()

    assert installed_signals == [signal.SIGINT, signal.SIGTERM]
    shutdown.assert_awaited_once_with(server, set(), room_manager)
    assert [call.args[0] for call in remove_signal_handler.call_args_list] == [
        signal.SIGINT,
        signal.SIGTERM,
    ]
