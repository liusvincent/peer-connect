from aioquic.quic.configuration import QuicConfiguration
from aioquic.h3.connection import H3_ALPN
from aioquic.asyncio import serve

import asyncio
import logging
import signal

import settings
from webtransport import WebTransportProtocol
from rooms import RoomManager

import os


logger = logging.getLogger(__name__)

APPLICATION_LOGGERS = (
    "__main__",
    "main",
    "meeting",
    "rooms",
    "webrtc",
    "webtransport",
)


def configure_logging() -> None:
    level_name = os.getenv("PEER_CONNECT_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, None)

    if not isinstance(level, int):
        raise ValueError(f"Invalid PEER_CONNECT_LOG_LEVEL: {level_name}")

    # Keep dependency logs quiet by default while allowing application modules
    # to provide a useful lifecycle story.
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    for logger_name in APPLICATION_LOGGERS:
        logging.getLogger(logger_name).setLevel(level)


async def shutdown_server(server, protocols, room_manager: RoomManager) -> None:
    """Stop network input before closing protocols and shared room state."""
    server.close()

    try:
        async with asyncio.timeout(settings.SERVER_SHUTDOWN_TIMEOUT_SECONDS):
            results = await asyncio.gather(
                *(protocol.shutdown() for protocol in list(protocols)),
                return_exceptions=True,
            )
    except TimeoutError:
        logger.error("Protocol shutdown timed out")
        results = []

    for result in results:
        if isinstance(result, BaseException):
            logger.error(
                "Protocol cleanup failed",
                exc_info=(type(result), result, result.__traceback__),
            )

    try:
        async with asyncio.timeout(settings.SERVER_SHUTDOWN_TIMEOUT_SECONDS):
            await room_manager.close()
    except TimeoutError:
        logger.error("Room manager shutdown timed out")


async def main():
    configure_logging()

    host = os.getenv("PEER_CONNECT_HOST", "127.0.0.1")
    port = int(os.getenv("PEER_CONNECT_PORT", "4433"))
    cert_path = os.getenv("PEER_CONNECT_CERT_PATH", "cert.pem")
    key_path = os.getenv("PEER_CONNECT_KEY_PATH", "key.pem")

    configuration = QuicConfiguration(
        is_client=False,
        alpn_protocols=H3_ALPN,
        idle_timeout=settings.QUIC_IDLE_TIMEOUT_SECONDS,
    )
    configuration.load_cert_chain(cert_path, key_path)

    room_manager = RoomManager()
    protocols: set[WebTransportProtocol] = set()

    def create_protocol(*args, **kwargs) -> WebTransportProtocol:
        protocol = WebTransportProtocol(
            *args,
            room_manager=room_manager,
            on_shutdown=protocols.discard,
            **kwargs,
        )
        protocols.add(protocol)
        return protocol

    server = await serve(
        host=host,
        port=port,
        configuration=configuration,
        create_protocol=create_protocol,
    )
    logger.info("WebTransport server running on https://%s:%s/wt", host, port)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_signals = []

    try:
        for shutdown_signal in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(shutdown_signal, stop_event.set)
            installed_signals.append(shutdown_signal)
    except NotImplementedError:
        # asyncio signal handlers are unavailable on Windows.
        pass

    try:
        await stop_event.wait()
    finally:
        for shutdown_signal in installed_signals:
            loop.remove_signal_handler(shutdown_signal)

        logger.info("Shutting down WebTransport server")

        await shutdown_server(server, protocols, room_manager)

        logger.info("WebTransport server ended")


if __name__ == "__main__":
    asyncio.run(main())
