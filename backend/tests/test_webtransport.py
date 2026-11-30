import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from aioquic.h3.events import (
    DataReceived,
    HeadersReceived,
    WebTransportStreamDataReceived,
)
from aioquic.quic.events import ConnectionTerminated, ProtocolNegotiated

import webtransport
from errors import ApplicationError, ErrorCode
from meeting import MeetingState
from messages import (
    CreateRoomRequest,
    CreateUserRequest,
    CreateUserResponse,
    JoinRoomRequest,
    LeaveRoomRequest,
    UpdateMediaStateRequest,
    RequestErrorResponse,
    WebRTCOfferRequest,
    WebRTCIceCandidate,
    WebRTCIceCandidateInfo,
    WebRTCReady,
)
from rooms import RoomManager
from webtransport import (
    MAX_MESSAGE_SIZE_BYTES,
    MAX_QUEUED_MESSAGES,
    WebTransportInputError,
    WebTransportProtocol,
    WebTransportSession,
)


def stream_event(
    data: bytes,
    *,
    stream_id: int = 4,
    session_id: int = 0,
    stream_ended: bool = False,
) -> WebTransportStreamDataReceived:
    return WebTransportStreamDataReceived(
        data=data,
        stream_id=stream_id,
        session_id=session_id,
        stream_ended=stream_ended,
    )


def connect_headers(
    method: bytes = b"CONNECT",
    protocol: bytes = b"webtransport",
    path: bytes = b"/wt",
):
    return [
        (b":method", method),
        (b":protocol", protocol),
        (b":path", path),
    ]


def mock_handler(*, control_stream_id: int | None = 11):
    handler = MagicMock(spec=WebTransportSession)
    handler.control_stream_id = control_stream_id
    handler.connection = MagicMock()
    handler.transmit = MagicMock()
    return handler


def make_session(**overrides):
    kwargs = {
        "connection": MagicMock(),
        "session_id": 0,
        "transmit": MagicMock(),
        "room_manager": MagicMock(spec=RoomManager),
        "request_termination": AsyncMock(),
    }
    kwargs.update(overrides)
    return WebTransportSession(**kwargs)


@pytest_asyncio.fixture
async def session():
    """Session for tests that do not need the background worker running."""
    instance = make_session()

    worker = instance.message_worker
    assert worker is not None

    instance.message_worker = None
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)

    yield instance

    await instance.close()


@pytest.fixture
def protocol(monkeypatch):
    """Protocol without constructing a real aioquic transport."""
    monkeypatch.setattr(
        webtransport.QuicConnectionProtocol,
        "__init__",
        lambda self, *args, **kwargs: None,
    )

    instance = WebTransportProtocol(
        room_manager=MagicMock(spec=RoomManager),
    )
    instance.http = MagicMock()
    instance.transmit = MagicMock()

    return instance


class TestWebTransportSessionLifecycle:
    @pytest.mark.asyncio
    async def test_close_cancels_worker_and_closes_meeting(self):
        session = make_session(session_id=10)
        session.meeting.close = AsyncMock()
        worker = session.message_worker

        assert worker is not None

        await session.close()

        assert session.closed is True
        assert session.message_worker is None
        assert worker.cancelled()
        session.meeting.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_close_is_idempotent(self, caplog):
        session = make_session(session_id=10)
        session.meeting.close = AsyncMock()
        caplog.set_level("INFO", logger="webtransport")

        await session.close()
        await session.close()

        session.meeting.close.assert_awaited_once_with()
        ended_logs = [
            record
            for record in caplog.records
            if record.getMessage().startswith("WebTransport session ended")
        ]
        assert len(ended_logs) == 1

    @pytest.mark.asyncio
    async def test_concurrent_close_waits_for_cleanup(self):
        session = make_session(session_id=10)
        cleanup_started = asyncio.Event()
        allow_cleanup = asyncio.Event()

        async def close_meeting():
            cleanup_started.set()
            await allow_cleanup.wait()

        session.meeting.close = AsyncMock(side_effect=close_meeting)

        first_close = asyncio.create_task(session.close())
        await cleanup_started.wait()

        second_close = asyncio.create_task(session.close())
        await asyncio.sleep(0)

        assert second_close.done() is False

        allow_cleanup.set()
        await asyncio.gather(first_close, second_close)

        session.meeting.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_normal_input_end_processes_queued_messages(self):
        session = make_session(session_id=10)
        processed = []

        async def record_message(message):
            processed.append(message)

        session.dispatch_message = AsyncMock(side_effect=record_message)

        await session.handle_event(stream_event(b"first\nsecond\n"))
        await asyncio.wait_for(session.finish_input(), timeout=0.1)

        assert processed == [b"first", b"second"]
        assert session.input_ended is True
        assert session.message_worker is not None
        assert session.message_worker.done()

        await session.close()

    @pytest.mark.asyncio
    async def test_terminal_message_discards_pending_messages_without_hanging(self):
        session = make_session(session_id=10)
        processed = []
        worker = session.message_worker

        assert worker is not None

        async def close_on_first_message(message):
            processed.append(message)
            await session.close()

        session.dispatch_message = AsyncMock(side_effect=close_on_first_message)

        await session.handle_event(stream_event(b"leave-room\ncreate-room\n"))
        await asyncio.wait_for(session.finish_input(), timeout=0.1)
        await asyncio.wait_for(worker, timeout=0.1)

        assert processed == [b"leave-room"]
        assert session.closed is True
        assert session.message_queue.empty()

    @pytest.mark.asyncio
    async def test_close_does_not_request_termination(self, session):
        await session.close()

        session.request_termination.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_terminate_requests_termination_once(self, session):
        await session.terminate()
        await session.terminate()

        session.request_termination.assert_awaited_once_with(session.session_id)

    @pytest.mark.asyncio
    async def test_failed_termination_can_be_retried(self, session):
        session.request_termination = AsyncMock(
            side_effect=RuntimeError("termination failed")
        )

        with pytest.raises(RuntimeError, match="termination failed"):
            await session.terminate()

        assert session.terminated is False

        session.request_termination = AsyncMock()
        await session.terminate()

        session.request_termination.assert_awaited_once_with(session.session_id)
        assert session.terminated is True

    @pytest.mark.asyncio
    async def test_terminal_meeting_sends_response_before_termination(self, session):
        operations = []
        response = RequestErrorResponse(
            request_id="request-1",
            message=ErrorCode.MEETING_ENDED.value,
        )

        session.dispatch_request = AsyncMock(return_value=response)
        session.meeting.state = MeetingState.CLOSED
        session.send_message = lambda message: operations.append(("response", message))

        async def request_termination(session_id):
            operations.append(("termination", session_id))

        session.request_termination = request_termination

        await session.dispatch_message(
            b'{"type":"create-room","request_id":"request-1"}'
        )

        assert operations == [
            ("response", response),
            ("termination", session.session_id),
        ]

    @pytest.mark.asyncio
    async def test_open_meeting_does_not_request_termination(self, session):
        response = RequestErrorResponse(
            request_id="request-1",
            message=ErrorCode.INVALID_MEETING_STATE.value,
        )
        session.dispatch_request = AsyncMock(return_value=response)
        session.send_message = MagicMock()
        session.meeting.state = MeetingState.CONNECTED

        await session.dispatch_message(
            b'{"type":"create-room","request_id":"request-1"}'
        )

        session.send_message.assert_called_once_with(response)
        session.request_termination.assert_not_awaited()


class TestWebTransportSessionBuffer:
    @pytest.mark.asyncio
    async def test_incomplete_message_buffer(self, session):
        await session.handle_event(stream_event(b'{"type":"create-room"'))

        assert session.buffer == b'{"type":"create-room"'
        assert session.message_queue.empty()

    @pytest.mark.asyncio
    async def test_message_across_events(self, session):
        await session.handle_event(stream_event(b'{"type":"create-'))
        await session.handle_event(stream_event(b'room","request_id":"123"}\n'))

        assert session.buffer == b""
        assert session.message_queue.get_nowait() == (
            b'{"type":"create-room","request_id":"123"}'
        )
        assert session.message_queue.empty()

    @pytest.mark.asyncio
    async def test_extracts_multiple_messages_from_one_event(self, session):
        await session.handle_event(stream_event(b"first\nsecond\nthird\n"))

        assert session.buffer == b""
        assert session.message_queue.get_nowait() == b"first"
        assert session.message_queue.get_nowait() == b"second"
        assert session.message_queue.get_nowait() == b"third"
        assert session.message_queue.empty()

    @pytest.mark.asyncio
    async def test_retains_trailing_partial_message(self, session):
        await session.handle_event(stream_event(b"first\nsecond\npartial"))

        assert session.message_queue.get_nowait() == b"first"
        assert session.message_queue.get_nowait() == b"second"
        assert session.message_queue.empty()
        assert session.buffer == b"partial"

    @pytest.mark.asyncio
    async def test_ignores_empty_lines(self, session):
        await session.handle_event(stream_event(b"\n\nmessage\n\n"))

        assert session.message_queue.get_nowait() == b"message"
        assert session.message_queue.empty()
        assert session.buffer == b""

    @pytest.mark.asyncio
    async def test_accepts_partial_message_at_size_limit(self, session):
        message = b"x" * MAX_MESSAGE_SIZE_BYTES

        await session.handle_event(stream_event(message))

        assert session.buffer == message
        assert session.message_queue.empty()

    @pytest.mark.asyncio
    async def test_rejects_oversized_partial_message(self, session):
        message = b"x" * (MAX_MESSAGE_SIZE_BYTES + 1)

        with pytest.raises(WebTransportInputError, match="message-too-large"):
            await session.handle_event(stream_event(message))

        assert session.buffer == b""
        assert session.message_queue.empty()

    @pytest.mark.asyncio
    async def test_rejects_oversized_complete_message_atomically(self, session):
        oversized = b"x" * (MAX_MESSAGE_SIZE_BYTES + 1)

        with pytest.raises(WebTransportInputError, match="message-too-large"):
            await session.handle_event(stream_event(b"valid\n" + oversized + b"\n"))

        assert session.buffer == b""
        assert session.message_queue.empty()

    @pytest.mark.asyncio
    async def test_rejects_message_when_queue_is_full(self, session):
        await session.handle_event(stream_event(b"message\n" * MAX_QUEUED_MESSAGES))

        with pytest.raises(WebTransportInputError, match="message-queue-full"):
            await session.handle_event(stream_event(b"one-too-many\n"))

        assert session.message_queue.qsize() == MAX_QUEUED_MESSAGES

    @pytest.mark.asyncio
    async def test_rejects_batch_that_exceeds_remaining_queue_capacity(self, session):
        await session.handle_event(
            stream_event(b"existing\n" * (MAX_QUEUED_MESSAGES - 1))
        )

        with pytest.raises(WebTransportInputError, match="message-queue-full"):
            await session.handle_event(stream_event(b"first\nsecond\n"))

        assert session.message_queue.qsize() == MAX_QUEUED_MESSAGES - 1


class TestWebTransportSessionDispatch:
    @pytest.mark.asyncio
    async def test_invalid_message_returns_error(self, session, caplog):
        session.send_message = MagicMock()
        caplog.set_level("WARNING", logger="webtransport")

        await session.dispatch_message(b"not-json")

        error = session.send_message.call_args.args[0]
        assert error.type == "message-error"
        assert error.message == ErrorCode.INVALID_MESSAGE.value
        assert "error=invalid-message" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("client_request", "handler_name"),
        [
            (
                WebRTCOfferRequest(
                    type="webrtc-offer",
                    request_id="request-1",
                    sdp="test-sdp",
                ),
                "handle_webrtc_offer",
            ),
            (
                CreateUserRequest(
                    type="create-user",
                    request_id="request-1",
                    user_name="john doe",
                ),
                "handle_create_user",
            ),
            (
                CreateRoomRequest(type="create-room", request_id="request-1"),
                "handle_create_room",
            ),
            (
                JoinRoomRequest(
                    type="join-room",
                    request_id="request-1",
                    room_id="room-1",
                ),
                "handle_join_room",
            ),
            (
                LeaveRoomRequest(type="leave-room", request_id="request-1"),
                "handle_leave_room",
            ),
            (
                UpdateMediaStateRequest(
                    type="update-media-state",
                    request_id="request-1",
                    camera_enabled=True,
                    microphone_enabled=False,
                ),
                "handle_update_media_state",
            ),
        ],
    )
    async def test_routes_request_to_correct_handler(
        self,
        session,
        client_request,
        handler_name,
    ):
        expected = RequestErrorResponse(
            request_id=client_request.request_id,
            message=ErrorCode.REQUEST_NOT_IMPLEMENTED.value,
        )
        handler = AsyncMock(return_value=expected)
        setattr(session.meeting, handler_name, handler)

        response = await session.dispatch_request(client_request)

        handler.assert_awaited_once_with(client_request)
        assert response is expected

    @pytest.mark.asyncio
    async def test_dispatch_message_parses_and_sends_response(self, session):
        expected = CreateUserResponse(
            request_id="request-1",
            id="user-1",
            ice_servers=[],
        )
        session.meeting.handle_create_user = AsyncMock(return_value=expected)
        session.send_message = MagicMock()

        await session.dispatch_message(
            b'{"type":"create-user","request_id":"request-1","user_name":"john doe"}'
        )

        session.meeting.handle_create_user.assert_awaited_once()
        request = session.meeting.handle_create_user.await_args.args[0]

        assert request.type == "create-user"
        assert request.request_id == "request-1"
        assert request.user_name == "john doe"
        session.send_message.assert_called_once_with(expected)

    @pytest.mark.asyncio
    async def test_dispatches_webrtc_ready_event(self, session):
        session.meeting.handle_webrtc_ready = AsyncMock()
        session.send_message = MagicMock()

        await session.dispatch_message(b'{"type":"webrtc-ready","event_id":"event-1"}')

        session.meeting.handle_webrtc_ready.assert_awaited_once_with()
        session.send_message.assert_not_called()

    @pytest.mark.asyncio
    async def test_dispatches_webrtc_ice_candidate_event(self, session):
        session.meeting.handle_webrtc_ice_candidate = AsyncMock()
        event = WebRTCIceCandidate(
            event_id="event-1",
            candidate=WebRTCIceCandidateInfo(
                candidate="candidate:1 1 udp 1 127.0.0.1 5000 typ host",
                sdp_mid="0",
                sdp_m_line_index=0,
            ),
        )

        response = await session.dispatch_event(event)

        session.meeting.handle_webrtc_ice_candidate.assert_awaited_once_with(event)
        assert response is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (
                ApplicationError(ErrorCode.USER_NOT_CREATED),
                ErrorCode.USER_NOT_CREATED.value,
            ),
            (
                RuntimeError("unexpected failure"),
                ErrorCode.INTERNAL_SERVER_ERROR.value,
            ),
        ],
        ids=["application-error", "unexpected-error"],
    )
    async def test_request_errors_are_converted(self, session, error, message):
        session.meeting.handle_create_room = AsyncMock(side_effect=error)
        request = CreateRoomRequest(
            type="create-room",
            request_id="request-1",
        )

        response = await session.dispatch_request(request)

        assert response.type == "request-error"
        assert response.request_id == "request-1"
        assert response.message == message

    @pytest.mark.asyncio
    async def test_application_error_detail_is_returned(self, session, caplog):
        session.meeting.handle_create_room = AsyncMock(
            side_effect=ApplicationError(
                ErrorCode.INVALID_MEETING_STATE,
                detail="current state is connected",
            )
        )
        caplog.set_level("DEBUG", logger="webtransport")

        response = await session.dispatch_request(
            CreateRoomRequest(type="create-room", request_id="request-1")
        )

        assert response.message == "current state is connected"
        assert "error=invalid-meeting-state" in caplog.text
        assert "detail='current state is connected'" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (
                ApplicationError(ErrorCode.USER_NOT_CREATED),
                ErrorCode.USER_NOT_CREATED.value,
            ),
            (
                RuntimeError("unexpected failure"),
                ErrorCode.INTERNAL_SERVER_ERROR.value,
            ),
        ],
        ids=["application-error", "unexpected-error"],
    )
    async def test_event_errors_are_converted(self, session, error, message):
        session.meeting.handle_webrtc_ready = AsyncMock(side_effect=error)

        response = await session.dispatch_event(WebRTCReady(event_id="event-1"))

        assert response is not None
        assert response.type == "event-error"
        assert response.event_id == "event-1"
        assert response.message == message


class TestWebTransportProtocolConnect:
    def test_protocol_negotiation_does_not_start_keepalive(
        self,
        protocol,
        monkeypatch,
    ):
        protocol._quic = MagicMock()
        monkeypatch.setattr(webtransport, "H3Connection", MagicMock())

        protocol.quic_event_received(ProtocolNegotiated(alpn_protocol="h3"))

        assert protocol.keepalive_task is None

    @pytest.mark.asyncio
    async def test_accepts_valid_connect(self, protocol, monkeypatch):
        handler = mock_handler()
        session_factory = MagicMock(return_value=handler)
        monkeypatch.setattr(
            webtransport,
            "WebTransportSession",
            session_factory,
        )

        event = HeadersReceived(
            headers=connect_headers(),
            stream_id=0,
            stream_ended=False,
        )

        try:
            protocol.http_event_received(event)

            session_factory.assert_called_once_with(
                connection=protocol.http,
                session_id=0,
                transmit=protocol.transmit,
                room_manager=protocol.room_manager,
                request_termination=protocol.terminate_handler,
                connection_id=protocol.connection_id,
            )
            assert protocol.handlers[0] is handler
            assert protocol.keepalive_task is not None
            protocol.http.send_headers.assert_called_once_with(
                stream_id=0,
                headers=[
                    (b":status", b"200"),
                    (b"sec-webtransport-http3-draft", b"draft02"),
                ],
            )
            protocol.transmit.assert_called_once_with()
        finally:
            await protocol.shutdown()

    @pytest.mark.parametrize(
        "headers",
        [
            connect_headers(method=b"GET"),
            connect_headers(protocol=b"invalid-protocol"),
            connect_headers(path=b"/invalid-path"),
        ],
    )
    def test_rejects_invalid_connect(self, protocol, headers):
        event = HeadersReceived(
            headers=headers,
            stream_id=0,
            stream_ended=False,
        )

        protocol.http_event_received(event)

        assert protocol.handlers == {}
        protocol.http.send_headers.assert_called_once_with(
            stream_id=0,
            headers=[(b":status", b"404")],
            end_stream=True,
        )
        protocol.transmit.assert_called_once_with()


class TestWebTransportProtocolEventRouting:
    @pytest.mark.asyncio
    async def test_routes_event_using_session_id(self, protocol):
        handler = mock_handler()
        protocol.handlers[7] = handler
        event = stream_event(
            b"message\n",
            session_id=7,
            stream_id=11,
        )

        await protocol.handle_webtransport_event(event)

        handler.handle_event.assert_awaited_once_with(event)

    @pytest.mark.asyncio
    async def test_ignores_unknown_session(self, protocol):
        await protocol.handle_webtransport_event(
            stream_event(
                b"message\n",
                session_id=999,
                stream_id=11,
            )
        )

        assert protocol.handlers == {}

    @pytest.mark.asyncio
    async def test_stream_end_finishes_input_before_closing(self, protocol):
        handler = mock_handler()
        protocol.handlers[7] = handler
        protocol.close_handler = AsyncMock()

        event = stream_event(
            b"final-message\n",
            session_id=7,
            stream_id=11,
            stream_ended=True,
        )

        await protocol.handle_webtransport_event(event)

        handler.handle_event.assert_awaited_once_with(event)
        handler.finish_input.assert_awaited_once_with()
        protocol.close_handler.assert_awaited_once_with(7)

    @pytest.mark.asyncio
    async def test_handler_error_closes_session_and_stream(self, protocol):
        handler = mock_handler()
        handler.handle_event.side_effect = RuntimeError("handler failed")
        protocol.handlers[7] = handler

        await protocol.handle_webtransport_event(
            stream_event(
                b"message\n",
                session_id=7,
                stream_id=11,
            )
        )

        assert 7 not in protocol.handlers
        handler.close.assert_awaited_once_with()
        handler.connection._quic.send_stream_data.assert_called_once_with(
            stream_id=11,
            data=b"",
            end_stream=True,
        )
        handler.transmit.assert_called_once_with()


class TestWebTransportProtocolTermination:
    @pytest.mark.asyncio
    async def test_terminate_ends_stream_and_closes_handler(self, protocol):
        handler = mock_handler()
        protocol.handlers[7] = handler

        await protocol.terminate_handler(7)

        handler.connection._quic.send_stream_data.assert_called_once_with(
            stream_id=11,
            data=b"",
            end_stream=True,
        )
        handler.transmit.assert_called_once_with()
        handler.close.assert_awaited_once_with()
        assert 7 not in protocol.handlers

    @pytest.mark.asyncio
    async def test_terminate_without_control_stream(self, protocol):
        handler = mock_handler(control_stream_id=None)
        protocol.handlers[7] = handler

        await protocol.terminate_handler(7)

        handler.connection._quic.send_stream_data.assert_not_called()
        handler.transmit.assert_not_called()
        handler.close.assert_awaited_once_with()
        assert 7 not in protocol.handlers

    @pytest.mark.asyncio
    async def test_terminate_unknown_handler_is_noop(self, protocol):
        await protocol.terminate_handler(999)

        assert protocol.handlers == {}


class TestWebTransportProtocolClosing:
    @pytest.mark.asyncio
    async def test_keepalive_sends_quic_ping(
        self,
        protocol,
        monkeypatch,
    ):
        monkeypatch.setattr(
            webtransport.settings,
            "WEBTRANSPORT_KEEPALIVE_INTERVAL_SECONDS",
            0,
        )
        protocol._quic = MagicMock()
        protocol.transmit.side_effect = lambda: setattr(protocol, "closed", True)

        await protocol.keepalive()

        protocol._quic.send_ping.assert_called_once_with(1)
        protocol.transmit.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_close_handler_removes_and_closes_handler(self, protocol):
        handler = mock_handler()
        protocol.handlers[7] = handler

        await protocol.close_handler(7)

        assert 7 not in protocol.handlers
        handler.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_close_handler_is_idempotent(self, protocol):
        handler = mock_handler()
        protocol.handlers[7] = handler

        await protocol.close_handler(7)
        await protocol.close_handler(7)

        handler.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_closing_one_of_multiple_sessions_keeps_keepalive(self, protocol):
        first = mock_handler()
        second = mock_handler()
        protocol.handlers = {1: first, 2: second}
        keepalive = protocol.spawn(protocol.keepalive())
        protocol.keepalive_task = keepalive

        assert keepalive is not None

        await protocol.close_handler(1)

        assert protocol.keepalive_task is keepalive
        assert keepalive.done() is False

        await protocol.shutdown()

    @pytest.mark.asyncio
    async def test_closing_final_session_stops_keepalive(self, protocol):
        handler = mock_handler()
        protocol.handlers[7] = handler
        keepalive = protocol.spawn(protocol.keepalive())
        protocol.keepalive_task = keepalive

        assert keepalive is not None

        await protocol.close_handler(7)

        assert protocol.keepalive_task is None
        assert keepalive.cancelled()
        assert protocol.closed is False

    @pytest.mark.asyncio
    async def test_shutdown_closes_all_handlers(self, protocol):
        first = mock_handler()
        second = mock_handler()
        protocol.handlers = {1: first, 2: second}

        await protocol.shutdown()

        assert protocol.closed is True
        assert protocol.handlers == {}
        first.close.assert_awaited_once_with()
        second.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_shutdown_is_idempotent(self, protocol):
        handler = mock_handler()
        protocol.handlers[7] = handler

        await protocol.shutdown()
        await protocol.shutdown()

        handler.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_concurrent_shutdown_waits_for_handler_cleanup(self, protocol):
        handler = mock_handler()
        cleanup_started = asyncio.Event()
        allow_cleanup = asyncio.Event()

        async def close_handler():
            cleanup_started.set()
            await allow_cleanup.wait()

        handler.close.side_effect = close_handler
        protocol.handlers[7] = handler

        first_shutdown = asyncio.create_task(protocol.shutdown())
        await cleanup_started.wait()

        second_shutdown = asyncio.create_task(protocol.shutdown())
        await asyncio.sleep(0)

        assert second_shutdown.done() is False

        allow_cleanup.set()
        await asyncio.gather(first_shutdown, second_shutdown)

        handler.close.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_shutdown_cancels_and_awaits_keepalive(self, protocol):
        task_started = asyncio.Event()

        async def background_work():
            task_started.set()
            await asyncio.Event().wait()

        task = protocol.spawn(background_work())
        protocol.keepalive_task = task

        assert task is not None

        await task_started.wait()

        await protocol.shutdown()

        assert task.cancelled()
        assert protocol.tasks == set()

    @pytest.mark.asyncio
    async def test_shutdown_waits_for_in_flight_protocol_tasks(self, protocol):
        task_started = asyncio.Event()
        allow_task_to_finish = asyncio.Event()

        async def event_work():
            task_started.set()
            await allow_task_to_finish.wait()

        protocol.spawn(event_work())
        await task_started.wait()

        shutdown = asyncio.create_task(protocol.shutdown())
        await asyncio.sleep(0)

        assert shutdown.done() is False

        allow_task_to_finish.set()
        await shutdown

        assert protocol.tasks == set()

    @pytest.mark.asyncio
    async def test_shutdown_task_does_not_cancel_itself(self, protocol):
        protocol.spawn(protocol.shutdown())
        shutdown_task = next(iter(protocol.tasks))

        await shutdown_task

        assert shutdown_task.cancelled() is False
        assert protocol.closed is True

    @pytest.mark.asyncio
    async def test_shutdown_notifies_registry_once(self, protocol):
        protocol.on_shutdown = MagicMock()

        await protocol.shutdown()
        await protocol.shutdown()

        protocol.on_shutdown.assert_called_once_with(protocol)

    @pytest.mark.asyncio
    async def test_connection_termination_starts_shutdown(self, protocol):
        protocol.http = None
        protocol.shutdown = AsyncMock()

        protocol.quic_event_received(
            ConnectionTerminated(
                error_code=0,
                frame_type=None,
                reason_phrase="connection closed",
            )
        )

        shutdown_task = protocol._shutdown_task
        assert shutdown_task is not None

        await shutdown_task

        protocol.shutdown.assert_awaited_once_with()


class TestWebTransportProtocolConnectStreamLifecycle:
    @pytest.mark.asyncio
    async def test_connect_stream_end_closes_handler(self, protocol):
        handler = mock_handler()
        protocol.handlers[7] = handler
        protocol.close_handler = AsyncMock()

        protocol.http_event_received(
            DataReceived(
                data=b"",
                stream_id=7,
                stream_ended=True,
            )
        )

        tasks = list(protocol.tasks)
        assert len(tasks) == 1

        await asyncio.gather(*tasks)

        protocol.close_handler.assert_awaited_once_with(7)

    @pytest.mark.parametrize(
        ("stream_id", "stream_ended"),
        [
            (7, False),
            (999, True),
        ],
        ids=["unfinished-stream", "unknown-stream"],
    )
    def test_does_not_close_when_not_applicable(
        self,
        protocol,
        stream_id,
        stream_ended,
    ):
        if stream_id == 7:
            protocol.handlers[7] = mock_handler()

        protocol.close_handler = AsyncMock()

        protocol.http_event_received(
            DataReceived(
                data=b"some-data" if not stream_ended else b"",
                stream_id=stream_id,
                stream_ended=stream_ended,
            )
        )

        assert protocol.tasks == set()
        protocol.close_handler.assert_not_awaited()
