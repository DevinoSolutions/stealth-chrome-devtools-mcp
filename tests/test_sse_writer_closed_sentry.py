"""The SDK's GET-stream writer finding its stream closed is not a Sentry issue (T-23931).

Sentry STEALTH-CHROME-DEVTOOLS-MCP-H7 (1 656 events, 2.1.68-2.1.70): the MCP
SDK's ``StreamableHTTPServerTransport._handle_get_request`` starts a
``standalone_sse_writer`` task that iterates the session's GET-stream reader. When
the session ends (``terminate()``: a client's DELETE, backend shutdown) that reader
is closed under it, the next ``__anext__`` raises ``anyio.ClosedResourceError``, and
the SDK logs ``Error in standalone SSE writer`` at ERROR with the traceback. Our
logging integration turned every one into an event, though the stream is exactly what
was being closed on purpose.

``expected_events``' ``sse-writer-closed`` drops that one record, keyed on the
logger, the whole message AND the exception type. These tests build the record the
way the SDK does -- the real transport, a real GET, a real ``terminate()``, the
real ``logging`` machinery, the real ``LoggingIntegration`` handler class -- and
pin both directions: this record is dropped, and every neighbour that shares a
leg of the key still ships.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys

import anyio
import pytest
from mcp.server.streamable_http import GET_STREAM_KEY, StreamableHTTPServerTransport
from starlette.requests import Request

from stealth_chrome_devtools_mcp import expected_events, observability

sentry_sdk = pytest.importorskip("sentry_sdk")
EventHandler = pytest.importorskip("sentry_sdk.integrations.logging").EventHandler
Transport = pytest.importorskip("sentry_sdk.transport").Transport

#: The logger the SDK's transport logs on, as ``expected_events`` names it -- read
#: off the library so a rename there fails here instead of silently never matching.
SDK_LOGGER = sys.modules[StreamableHTTPServerTransport.__module__].logger.name


class _NoTransport(Transport):
    def capture_envelope(self, envelope) -> None:
        return None


@contextlib.contextmanager
def _sdk_client():
    """A live client whose ``before_send`` hands back the event the SDK BUILT."""
    seen = []
    client = sentry_sdk.Client(
        dsn="https://public@example.invalid/1",
        before_send=lambda event, hint: seen.append((event, hint)) or None,
        transport=_NoTransport(),
        default_integrations=False,
    )
    with sentry_sdk.isolation_scope() as scope:
        scope.set_client(client)
        yield seen


def _event_for(record: logging.LogRecord):
    """The (event, hint) pair the real ``LoggingIntegration`` handler builds."""
    with _sdk_client() as seen:
        EventHandler(level=logging.ERROR).emit(record)
    assert seen, "the SDK built no event"
    return seen[-1]


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _real_writer_records() -> list[logging.LogRecord]:
    """Open a real GET stream on the real transport and end its session.

    ``terminate()`` is what a client's DELETE runs; it closes the GET stream's
    reader while ``standalone_sse_writer`` is blocked iterating it, which is the
    one event the H7 issue is made of.
    """
    capture = _Records()
    logger = logging.getLogger(SDK_LOGGER)
    sent: list[dict] = []

    async def run() -> None:
        transport = StreamableHTTPServerTransport(mcp_session_id="s1")
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/mcp",
            "query_string": b"",
            "headers": [
                (b"accept", b"text/event-stream"),
                (b"mcp-session-id", b"s1"),
                (b"mcp-protocol-version", b"2025-06-18"),
            ],
        }

        async def receive() -> dict:
            await anyio.sleep_forever()
            raise AssertionError("unreachable")

        async def send(message: dict) -> None:
            sent.append(message)

        async with transport.connect():
            get = asyncio.create_task(
                transport._handle_get_request(Request(scope, receive), send)
            )
            for _ in range(200):
                if GET_STREAM_KEY in transport._request_streams:
                    break
                await asyncio.sleep(0.01)
            else:  # pragma: no cover  PERMANENT(a harness that never got its stream)
                get.cancel()
                raise AssertionError("the GET stream never opened")
            await transport.terminate()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(get, 5)

    logger.addHandler(capture)
    previous = logger.level
    logger.setLevel(logging.DEBUG)
    try:
        asyncio.run(run())
    finally:
        logger.removeHandler(capture)
        logger.setLevel(previous)
    return capture.records


@pytest.fixture(scope="module")
def writer_error() -> logging.LogRecord:
    errors = [
        r
        for r in _real_writer_records()
        if r.levelno >= logging.ERROR
        and r.getMessage() == "Error in standalone SSE writer"
    ]
    assert len(errors) == 1, "the real transport did not log the H7 record"
    return errors[0]


def _log(exc: BaseException, *, name: str = SDK_LOGGER, message: str):
    """A record at ERROR for a really-raised ``exc``, through ``logger.exception``."""
    try:
        raise exc  # noqa: TRY301  PERMANENT(a raised exception is the fixture: an unraised one has no traceback)
    except BaseException:  # noqa: BLE001  PERMANENT(the fixture catches what it raised)
        info = sys.exc_info()
    return logging.LogRecord(name, logging.ERROR, __file__, 1, message, (), info)


class TestTheRealRecord:
    def test_the_sdk_logs_a_closed_resource_error_under_the_names_we_key_on(
        self, writer_error
    ):
        """The premise: what the real transport logs IS what the rule describes."""
        assert writer_error.name == expected_events.STREAMABLE_HTTP_LOGGER
        assert writer_error.getMessage() == expected_events.SSE_WRITER_MESSAGE
        assert writer_error.exc_info is not None
        assert isinstance(writer_error.exc_info[1], anyio.ClosedResourceError)

    def test_it_is_dropped_with_the_live_exception(self, writer_error):
        event, hint = _event_for(writer_error)

        assert observability._scrub_event(event, hint) is None

    def test_it_is_dropped_from_the_serialized_payload_alone(self, writer_error):
        event, _ = _event_for(writer_error)

        assert observability._scrub_event(event, {}) is None

    def test_the_drop_is_attributed_to_its_own_class(self, writer_error):
        event, hint = _event_for(writer_error)
        chain = observability._exception_chain(hint["exc_info"][1])

        assert (
            expected_events.classify(event, chain, None)
            == expected_events.SSE_WRITER_CLOSED
        )


class TestNothingElseIsDropped:
    def test_another_error_from_the_same_logger_ships(self):
        """Logger leg alone is not the key: the SDK's other ERRORs still go."""
        record = _log(
            anyio.ClosedResourceError(), message="Error in standalone SSE response"
        )
        event, hint = _event_for(record)

        assert observability._scrub_event(event, hint) is not None
        assert observability._scrub_event(event, {}) is not None

    def test_the_same_message_with_another_exception_ships(self):
        """Message leg alone is not the key either: any other writer failure ships."""
        record = _log(
            RuntimeError("serializing the event failed"),
            message="Error in standalone SSE writer",
        )
        event, hint = _event_for(record)

        assert observability._scrub_event(event, hint) is not None
        assert observability._scrub_event(event, {}) is not None

    def test_a_closed_resource_error_on_another_logger_ships(self):
        """Type leg alone is not the key: the same exception elsewhere is a defect."""
        record = _log(
            anyio.ClosedResourceError(),
            name="stealth_chrome_devtools_mcp.somewhere",
            message="Error in standalone SSE writer",
        )
        event, hint = _event_for(record)

        assert observability._scrub_event(event, hint) is not None
        assert observability._scrub_event(event, {}) is not None

    def test_a_closed_resource_error_over_a_foreign_cause_ships(self):
        """Every link must be the closed stream: one that hid something else ships."""
        try:
            try:
                raise ValueError("the real failure")  # noqa: TRY301  PERMANENT(an in-flight cause is the fixture)
            except ValueError:
                raise anyio.ClosedResourceError  # noqa: B904  PERMANENT(an implicit __context__ is the shape under test)
        except anyio.ClosedResourceError:
            info = sys.exc_info()
        record = logging.LogRecord(
            SDK_LOGGER,
            logging.ERROR,
            __file__,
            1,
            "Error in standalone SSE writer",
            (),
            info,
        )
        event, hint = _event_for(record)

        assert observability._scrub_event(event, hint) is not None
        assert observability._scrub_event(event, {}) is not None

    def test_a_lookalike_closed_resource_error_outside_anyio_ships(self):
        lookalike = type(
            "ClosedResourceError", (Exception,), {"__module__": "somelib.streams"}
        )
        record = _log(lookalike(), message="Error in standalone SSE writer")
        event, hint = _event_for(record)

        assert observability._scrub_event(event, hint) is not None
        assert observability._scrub_event(event, {}) is not None

    def test_the_message_is_compared_whole_not_by_prefix(self):
        record = _log(
            anyio.ClosedResourceError(),
            message="Error in standalone SSE writer: disk full",
        )
        event, hint = _event_for(record)

        assert observability._scrub_event(event, hint) is not None
