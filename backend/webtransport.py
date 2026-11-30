from __future__ import annotations

from aioquic.h3.connection import H3Connection
from aioquic.h3.events import (
    WebTransportStreamDataReceived,
    HeadersReceived,
    DataReceived,
)
from aioquic.quic.events import ProtocolNegotiated, ConnectionTerminated
from aioquic.asyncio import QuicConnectionProtocol
import asyncio
import json
import logging
import secrets

import settings
from rooms import RoomManager
from errors import ApplicationError, ErrorCode

from pydantic import ValidationError
from messages import (
    ClientRequest,
    ServerResponse,
    ServerMessage,
    ClientRequestBase,
    CreateRoomRequest,
    CreateUserRequest,
    JoinRoomRequest,
    LeaveRoomRequest,
    UpdateMediaStateRequest,
    RequestErrorResponse,
    WebRTCOfferRequest,
    WebRTCReady,
    WebRTCIceCandidate,
    MessageErrorResponse,
    ClientEvent,
    ClientEventBase,
    EventErrorResponse,
    parse_client_message,
    serialize_server_message,
)

from meeting import MeetingHandler

from collections.abc import Callable, Awaitable


logger = logging.getLogger(__name__)


MAX_MESSAGE_SIZE_BYTES = 128 * 1024
MAX_QUEUED_MESSAGES = 32


class WebTransportInputError(Exception):
    pass


class WebTransportSession:
    """WebTransport Session Handler:
    Handles webtransport events, requests from the client
    """

    def __init__(
        self,
        connection: H3Connection,
        session_id: int,
        transmit: Callable[[], None],
        room_manager: RoomManager,
        request_termination: Callable[[int], Awaitable[None]],
        connection_id: str = "unknown",
    ) -> None:
        # transport dependencies
        self.connection = connection
        self.session_id = session_id
        self.transmit = transmit
        self.request_termination = request_termination
        self.connection_id = connection_id
        self.control_stream_id: int | None = None

        # session-owned states
        self.meeting = MeetingHandler(
            room_manager,
            self.send_message,
            self.terminate,
            session_id=f"{connection_id}/{session_id}",
        )
        self.closed = False
        self.terminated = False
        self.input_ended = False
        self._close_complete = asyncio.Event()

        # message handling
        self.event_lock = asyncio.Lock()
        self.buffer = b""
        # Reserve one additional slot for the normal end-of-input sentinel.
        self.message_queue: asyncio.Queue[bytes | None] = asyncio.Queue(
            maxsize=MAX_QUEUED_MESSAGES + 1
        )
        self.message_worker: asyncio.Task[None] | None = asyncio.create_task(
            self.process_messages()
        )

    async def handle_event(self, event: WebTransportStreamDataReceived) -> None:
        """Listens for messages from the WebTransport stream
        appends messages into a queue to be processed by self.message_worker
        """
        async with self.event_lock:
            if self.closed or self.input_ended:
                return

            # capture stream_id from event
            if self.control_stream_id is None:
                self.control_stream_id = event.stream_id

            elif event.stream_id != self.control_stream_id:
                raise RuntimeError(
                    f"Unexpected stream {event.stream_id}; "
                    f"expected control stream {self.control_stream_id}"
                )

            data = self.buffer + event.data
            parts = data.split(b"\n")
            trailing_data = parts.pop()
            messages = [message for message in parts if message]

            if len(trailing_data) > MAX_MESSAGE_SIZE_BYTES or any(
                len(message) > MAX_MESSAGE_SIZE_BYTES for message in messages
            ):
                raise WebTransportInputError("message-too-large")

            if self.message_queue.qsize() + len(messages) > MAX_QUEUED_MESSAGES:
                raise WebTransportInputError("message-queue-full")

            self.buffer = trailing_data

            for message in messages:
                self.message_queue.put_nowait(message)

    async def process_messages(self) -> None:
        """Process messages sequentially until input ends or the session closes."""
        try:
            while True:
                message = await self.message_queue.get()

                if message is None:
                    return

                try:
                    await self.dispatch_message(message)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Message handler failed connection=%s session=%s",
                        self.connection_id,
                        self.session_id,
                    )

                if self.closed:
                    return
        finally:
            self._discard_pending_messages()

    async def finish_input(self) -> None:
        """Process accepted messages before ending the input side normally."""
        async with self.event_lock:
            if not self.closed and not self.input_ended:
                self.input_ended = True
                self.message_queue.put_nowait(None)

            worker = self.message_worker

        if worker is not None and worker is not asyncio.current_task():
            await asyncio.gather(worker, return_exceptions=True)

    def _discard_pending_messages(self) -> None:
        while True:
            try:
                self.message_queue.get_nowait()
            except asyncio.QueueEmpty:
                return

    async def dispatch_message(self, raw_message: bytes) -> None:
        try:
            message = parse_client_message(json.loads(raw_message))
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
            logger.warning(
                "Client message rejected connection=%s session=%s "
                "error=%s",
                self.connection_id,
                self.session_id,
                ErrorCode.INVALID_MESSAGE.value,
            )
            self.send_message(
                MessageErrorResponse(message=ErrorCode.INVALID_MESSAGE.value)
            )
            return

        message_id = (
            message.event_id
            if isinstance(message, ClientEventBase)
            else message.request_id
        )
        logger.debug(
            "Client message received connection=%s session=%s message=%s type=%s",
            self.connection_id,
            self.session_id,
            message_id,
            message.type,
        )

        try:
            match message:
                case ClientEventBase():
                    response = await self.dispatch_event(message)

                    if response:
                        self.send_message(response)

                case ClientRequestBase():
                    response = await self.dispatch_request(message)
                    self.send_message(response)

        finally:
            if self.meeting.closed:
                await self.terminate()

    async def dispatch_event(self, event: ClientEvent) -> ServerMessage | None:
        try:
            match event:
                case WebRTCReady():
                    await self.meeting.handle_webrtc_ready()
                    return None
                case WebRTCIceCandidate():
                    await self.meeting.handle_webrtc_ice_candidate(event)
                    return None

        except ApplicationError as error:
            logger.debug(
                "Client event rejected connection=%s session=%s event=%s "
                "type=%s error=%s detail=%r",
                self.connection_id,
                self.session_id,
                event.event_id,
                event.type,
                error.code.value,
                error.detail,
            )
            return EventErrorResponse(
                event_id=event.event_id,
                message=str(error),
            )

        except Exception:
            logger.exception(
                "Unexpected client event failure connection=%s session=%s "
                "event=%s type=%s",
                self.connection_id,
                self.session_id,
                event.event_id,
                event.type,
            )
            return EventErrorResponse(
                event_id=event.event_id,
                message=ErrorCode.INTERNAL_SERVER_ERROR.value,
            )

    async def dispatch_request(self, request: ClientRequest) -> ServerResponse:
        """Dispatches request to its correct request_handler
        returns a ServerResponse to be sent back to the client
        """
        try:
            match request:
                case WebRTCOfferRequest():
                    return await self.meeting.handle_webrtc_offer(request)
                case CreateUserRequest():
                    return await self.meeting.handle_create_user(request)
                case CreateRoomRequest():
                    return await self.meeting.handle_create_room(request)
                case JoinRoomRequest():
                    return await self.meeting.handle_join_room(request)
                case LeaveRoomRequest():
                    return await self.meeting.handle_leave_room(request)
                case UpdateMediaStateRequest():
                    return await self.meeting.handle_update_media_state(request)
                case _:
                    return RequestErrorResponse(
                        request_id=request.request_id,
                        message=ErrorCode.REQUEST_NOT_IMPLEMENTED.value,
                    )

        except ApplicationError as error:
            logger.debug(
                "Client request rejected connection=%s session=%s request=%s "
                "type=%s error=%s detail=%r",
                self.connection_id,
                self.session_id,
                request.request_id,
                request.type,
                error.code.value,
                error.detail,
            )
            return RequestErrorResponse(
                request_id=request.request_id,
                message=str(error),
            )

        except Exception:
            logger.exception(
                "Unexpected client request failure connection=%s session=%s "
                "request=%s type=%s",
                self.connection_id,
                self.session_id,
                request.request_id,
                request.type,
            )
            return RequestErrorResponse(
                request_id=request.request_id,
                message=ErrorCode.INTERNAL_SERVER_ERROR.value,
            )

    def send_message(self, message: ServerMessage) -> None:
        """Send a message through the WebTransport stream
        serialize the message according to Server Message
        """
        if self.closed:
            return

        if self.control_stream_id is None:
            raise RuntimeError("Control stream has not been established")

        payload = serialize_server_message(message)
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode()

        self.connection._quic.send_stream_data(
            stream_id=self.control_stream_id,
            data=data,
            end_stream=False,
        )

        self.transmit()

    async def close(self) -> None:
        """Release resources owned by this session:
        - clear worker
        - clear webrtc
        - clear participant
        """
        async with self.event_lock:
            if self.closed:
                wait_for_close = True
                worker = None
            else:
                wait_for_close = False
                self.closed = True
                self.input_ended = True
                worker = self.message_worker
                self.message_worker = None

        if wait_for_close:
            await self._close_complete.wait()
            return

        try:
            if worker is not None and worker is not asyncio.current_task():
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

            self._discard_pending_messages()

            try:
                await self.meeting.close()
            except Exception:
                logger.exception(
                    "Meeting cleanup failed connection=%s session=%s",
                    self.connection_id,
                    self.session_id,
                )
        finally:
            logger.info(
                "WebTransport session ended connection=%s session=%s",
                self.connection_id,
                self.session_id,
            )
            self._close_complete.set()

    async def terminate(self) -> None:
        if self.closed or self.terminated:
            return

        self.terminated = True

        try:
            await self.request_termination(self.session_id)
        except Exception:
            self.terminated = False
            raise


class WebTransportProtocol(QuicConnectionProtocol):
    """QUIC protocol implementation for a WebTransport connection:
    Filters HTTP/3 events from QUIC events,
    instantiates a WebTransport session,
    and forwards relevant events to the session.
    """

    def __init__(
        self,
        *args,
        room_manager: RoomManager,
        on_shutdown: Callable[[WebTransportProtocol], None] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.http: H3Connection | None = None
        self.handlers: dict[int, WebTransportSession] = {}
        self.room_manager = room_manager
        self.on_shutdown = on_shutdown
        self.tasks: set[asyncio.Task] = set()
        self.keepalive_task: asyncio.Task | None = None
        self._keepalive_id = 0
        self._shutdown_task: asyncio.Task | None = None
        self.closed = False
        self._shutdown_lock = asyncio.Lock()
        self._shutdown_complete = asyncio.Event()
        self.connection_id = secrets.token_hex(4)

    async def keepalive(self) -> None:
        while not self.closed:
            await asyncio.sleep(settings.WEBTRANSPORT_KEEPALIVE_INTERVAL_SECONDS)

            self._keepalive_id += 1
            self._quic.send_ping(self._keepalive_id)
            self.transmit()

    def _start_keepalive(self) -> None:
        if self.keepalive_task is None or self.keepalive_task.done():
            self.keepalive_task = self.spawn(self.keepalive())

    async def _stop_keepalive(self) -> None:
        task = self.keepalive_task
        self.keepalive_task = None

        if task is None or task is asyncio.current_task():
            return

        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def quic_event_received(self, event) -> None:
        if isinstance(event, ProtocolNegotiated):
            self.http = H3Connection(self._quic, enable_webtransport=True)
            logger.info(
                "QUIC connection established connection=%s protocol=%s",
                self.connection_id,
                event.alpn_protocol,
            )

        if isinstance(event, ConnectionTerminated):
            logger.info(
                "QUIC connection terminated connection=%s error=%s reason=%r",
                self.connection_id,
                event.error_code,
                event.reason_phrase,
            )
            self.start_shutdown()

        if self.http is not None:
            for h3_event in self.http.handle_event(event):
                self.http_event_received(h3_event)

    def http_event_received(self, event) -> None:
        if self.closed:
            return

        if isinstance(event, HeadersReceived):
            headers = dict(event.headers)

            if (
                headers.get(b":method") == b"CONNECT"
                and headers.get(b":protocol") == b"webtransport"
                and headers.get(b":path") == b"/wt"
            ):
                handler = WebTransportSession(
                    connection=self.http,
                    session_id=event.stream_id,
                    transmit=self.transmit,
                    room_manager=self.room_manager,
                    request_termination=self.terminate_handler,
                    connection_id=self.connection_id,
                )

                self.handlers[event.stream_id] = handler
                self._start_keepalive()

                self.http.send_headers(
                    stream_id=event.stream_id,
                    headers=[
                        (b":status", b"200"),
                        (b"sec-webtransport-http3-draft", b"draft02"),
                    ],
                )

                logger.info(
                    "WebTransport session created connection=%s session=%s",
                    self.connection_id,
                    event.stream_id,
                )

            else:
                self.http.send_headers(
                    stream_id=event.stream_id,
                    headers=[(b":status", b"404")],
                    end_stream=True,
                )

            self.transmit()

        elif isinstance(event, WebTransportStreamDataReceived):
            self.spawn(self.handle_webtransport_event(event))

        elif (
            isinstance(event, DataReceived)
            and event.stream_ended
            and event.stream_id in self.handlers
        ):
            self.spawn(self.close_handler(event.stream_id))

    def spawn(self, coro) -> asyncio.Task | None:
        if self.closed:
            coro.close()
            return None

        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self._task_finished)
        return task

    def _task_finished(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)

        if task.cancelled():
            return

        error = task.exception()
        if error is not None:
            logger.error(
                "Protocol task failed connection=%s",
                self.connection_id,
                exc_info=(type(error), error, error.__traceback__),
            )

    def start_shutdown(self) -> None:
        if self.closed or self._shutdown_task is not None:
            return

        self._shutdown_task = asyncio.create_task(self.shutdown())
        self._shutdown_task.add_done_callback(self._shutdown_finished)

    def _shutdown_finished(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return

        error = task.exception()
        if error is not None:
            logger.error(
                "Protocol cleanup failed connection=%s",
                self.connection_id,
                exc_info=(type(error), error, error.__traceback__),
            )

    async def handle_webtransport_event(self, event) -> None:
        handler = self.handlers.get(event.session_id)

        if handler is None:
            return

        try:
            await handler.handle_event(event)
        except WebTransportInputError as error:
            logger.warning(
                "WebTransport input rejected connection=%s session=%s reason=%s",
                self.connection_id,
                event.session_id,
                error,
            )
            await self._close_failed_stream(handler, event)
            return
        except Exception:
            logger.exception(
                "WebTransport session failed connection=%s session=%s",
                self.connection_id,
                event.session_id,
            )
            await self._close_failed_stream(handler, event)
            return

        if event.stream_ended:
            await handler.finish_input()
            await self.close_handler(event.session_id)

    async def _close_failed_stream(
        self,
        handler: WebTransportSession,
        event: WebTransportStreamDataReceived,
    ) -> None:
        await self.close_handler(event.session_id)

        handler.connection._quic.send_stream_data(
            stream_id=event.stream_id,
            data=b"",
            end_stream=True,
        )
        handler.transmit()

    async def close_handler(self, session_id: int) -> None:
        handler = self.handlers.pop(session_id, None)

        if handler is None:
            return

        try:
            await handler.close()
        except Exception:
            logger.exception(
                "WebTransport handler cleanup failed connection=%s session=%s",
                self.connection_id,
                session_id,
            )

        if not self.handlers:
            await self._stop_keepalive()

    async def shutdown(self) -> None:
        """Stop protocol work and release every application-owned resource."""
        async with self._shutdown_lock:
            if self.closed:
                wait_for_shutdown = True
                handlers: list[WebTransportSession] = []
                tasks: list[asyncio.Task] = []
            else:
                wait_for_shutdown = False
                self.closed = True

                handlers = list(self.handlers.values())
                self.handlers.clear()

                current_task = asyncio.current_task()
                keepalive_task = self.keepalive_task
                self.keepalive_task = None
                tasks = [
                    task
                    for task in self.tasks
                    if task is not current_task and task is not keepalive_task
                ]

        if wait_for_shutdown:
            await self._shutdown_complete.wait()
            return

        try:
            if keepalive_task is not None and keepalive_task is not current_task:
                keepalive_task.cancel()
                await asyncio.gather(keepalive_task, return_exceptions=True)

            await asyncio.gather(
                *(handler.close() for handler in handlers),
                *tasks,
                return_exceptions=True,
            )
        finally:
            self._shutdown_complete.set()

            if self.on_shutdown is not None:
                self.on_shutdown(self)

    async def terminate_handler(self, session_id: int) -> None:
        handler = self.handlers.get(session_id)

        if handler is None:
            return

        if handler.control_stream_id is not None:
            handler.connection._quic.send_stream_data(
                stream_id=handler.control_stream_id,
                data=b"",
                end_stream=True,
            )
            handler.transmit()

        await self.close_handler(session_id)
