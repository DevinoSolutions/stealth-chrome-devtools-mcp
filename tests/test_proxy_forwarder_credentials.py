"""T-24630: the credentials in a proxy URL are percent-DECODED once, then sent.

A proxy URL carries its username and password percent-encoded (RFC 3986): a value with
``@``, ``:``, ``/`` or ``%`` in it can only be written that way. The forwarder used to
send the text as written, so ``us%40er`` reached the upstream as ``us%40er`` and the
login failed with the wrong string.

Every test here reads what a REAL upstream received over a real loopback socket
(``fakes.FakeHttpProxyUpstream`` for HTTP Basic, ``fakes.FakeSocks5Upstream`` for the
RFC 1929 username/password), never what the forwarder's own serializer produced. All
credentials are fake. Every wait is bounded.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

import pytest

from fakes import FakeHttpProxyUpstream, FakeSocks5Upstream
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.proxy_forwarder import (
    AuthenticatedProxyForwarder,
)
from stealth_chrome_devtools_mcp.embedded.proxy_utils import (
    ProxyConfigError,
    parse_proxy_config,
    require_valid_proxy,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import CallerError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_BUDGET = 5.0
#: A username with ``@`` and a password with ``:`` ``/`` and ``%``, as a URL carries them.
_USER_ENCODED = "us%40er"
_PASSWORD_ENCODED = "p%3Aa%2Fss%25"
_USER = "us@er"
_PASSWORD = "p:a/ss%"


@contextlib.asynccontextmanager
async def _forwarding_to(
    scheme: str, userinfo: str, upstream: FakeHttpProxyUpstream | FakeSocks5Upstream
) -> AsyncIterator[AuthenticatedProxyForwarder]:
    forwarder = AuthenticatedProxyForwarder(
        f"{scheme}://{userinfo}@127.0.0.1:{upstream.port}"
    )
    await forwarder.start()
    try:
        yield forwarder
    finally:
        await forwarder.close()


async def _http_tunnel(
    forwarder: AuthenticatedProxyForwarder, extra_headers: bytes = b""
) -> None:
    """What Chrome does: CONNECT through the forwarder and use the tunnel."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    try:
        writer.write(
            b"CONNECT example.test:443 HTTP/1.1\r\nHost: example.test:443\r\n"
            + extra_headers
            + b"\r\n"
        )
        async with asyncio.timeout(_BUDGET):
            status = await reader.readline()
            assert b" 200 " in status, status
            while (await reader.readline()) not in {b"\r\n", b""}:
                pass
            writer.write(b"ping")
            assert await reader.readexactly(4) == b"ping"
    finally:
        writer.close()


async def _socks5_tunnel(forwarder: AuthenticatedProxyForwarder) -> bool:
    """What Chrome does: a SOCKS5 CONNECT through the forwarder. True when the
    upstream accepted the credentials and the tunnel carried a payload back."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    try:
        async with asyncio.timeout(_BUDGET):
            writer.write(b"\x05\x01\x00")
            assert await reader.readexactly(2) == b"\x05\x00"
            writer.write(b"\x05\x01\x00\x03\x0cexample.test\x01\xbb")
            reply = await reader.read(10)
            if len(reply) < 10 or reply[1] != 0:
                return False
            writer.write(b"ping")
            return await reader.readexactly(4) == b"ping"
    except (asyncio.IncompleteReadError, ConnectionError):
        return False
    finally:
        writer.close()


async def _http_credentials_received(userinfo: str) -> bytes:
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to("http", userinfo, upstream) as forwarder:
            await _http_tunnel(forwarder)
        return upstream.basic_credentials()


async def _socks5_credentials_received(userinfo: str) -> tuple[bytes, bytes]:
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to("socks5", userinfo, upstream) as forwarder:
            assert await _socks5_tunnel(forwarder)
        assert upstream.declared_username_length == len(upstream.username)
        assert upstream.declared_password_length == len(upstream.password)
        return upstream.username, upstream.password


# --- HTTP Basic ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_encoded_credentials_reach_the_upstream_decoded():
    received = await _http_credentials_received(f"{_USER_ENCODED}:{_PASSWORD_ENCODED}")
    assert received == f"{_USER}:{_PASSWORD}".encode()


@pytest.mark.asyncio
async def test_http_plain_credentials_are_unchanged():
    assert await _http_credentials_received("user:pass") == b"user:pass"


@pytest.mark.asyncio
async def test_http_a_plus_stays_a_plus():
    # ``unquote`` and not ``unquote_plus``: "+" is not a space in a URL's userinfo.
    received = await _http_credentials_received("a+b:p+q%2Bz")
    assert received == b"a+b:p+q+z"


@pytest.mark.asyncio
async def test_http_a_percent_that_is_no_escape_stays_as_written():
    received = await _http_credentials_received("user:100%zz%")
    assert received == b"user:100%zz%"


@pytest.mark.asyncio
async def test_http_the_value_is_decoded_exactly_once():
    # "%2540" is the text "%40" encoded; one decode gives "%40", never "@".
    received = await _http_credentials_received("user:pw%2540")
    assert received == b"user:pw%40"


@pytest.mark.asyncio
async def test_http_non_ascii_credentials_go_as_utf8():
    received = await _http_credentials_received("us%C3%A9r:p%C3%A4ss")
    assert received == "usér:päss".encode()
    assert received == b"us\xc3\xa9r:p\xc3\xa4ss"


@pytest.mark.asyncio
async def test_http_non_ascii_credentials_written_raw_go_as_utf8():
    received = await _http_credentials_received("usér:päss")
    assert received == b"us\xc3\xa9r:p\xc3\xa4ss"


@pytest.mark.asyncio
async def test_http_the_clients_own_authorization_is_replaced_not_added_to():
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to("http", "user:pw%40x", upstream) as forwarder:
            await _http_tunnel(
                forwarder, b"Proxy-Authorization: Basic Zm9vOmJhcg==\r\n"
            )
        assert upstream.basic_credentials() == b"user:pw@x"


def test_http_no_credentials_is_refused():
    with pytest.raises(ValueError, match="username and password"):
        AuthenticatedProxyForwarder("http://127.0.0.1:8080")


def test_http_a_username_with_a_colon_is_refused_before_it_is_sent_wrong():
    # Basic joins the two with ":" and a proxy splits at the FIRST one (RFC 7617 §2),
    # so "a:b" + "c" would authenticate as "a". A refusal names the rule, never the value.
    for build in (
        lambda: AuthenticatedProxyForwarder("http://Wk%3Aq:pw@127.0.0.1:8080"),
        lambda: parse_proxy_config("http://Wk%3Aq:pw@127.0.0.1:8080"),
    ):
        with pytest.raises(ProxyConfigError) as info:
            build()
        assert "colon" in str(info.value)
        assert "Wk" not in str(info.value)


# --- SOCKS5 (RFC 1929) --------------------------------------------------------------


@pytest.mark.asyncio
async def test_socks5_encoded_credentials_reach_the_upstream_decoded():
    received = await _socks5_credentials_received(
        f"{_USER_ENCODED}:{_PASSWORD_ENCODED}"
    )
    assert received == (_USER.encode(), _PASSWORD.encode())


@pytest.mark.asyncio
async def test_socks5_plain_credentials_are_unchanged():
    assert await _socks5_credentials_received("user:pass") == (b"user", b"pass")


@pytest.mark.asyncio
async def test_socks5_a_plus_stays_a_plus():
    assert await _socks5_credentials_received("a+b:p+q%2Bz") == (b"a+b", b"p+q+z")


@pytest.mark.asyncio
async def test_socks5_the_value_is_decoded_exactly_once():
    assert await _socks5_credentials_received("user:pw%2540") == (b"user", b"pw%40")


@pytest.mark.asyncio
async def test_socks5_non_ascii_lengths_are_counted_in_bytes():
    # "é" is ONE character and TWO bytes: ULEN and PLEN say bytes, or the
    # upstream reads a shifted field.
    received = await _socks5_credentials_received("us%C3%A9r:p%C3%A4ss")
    assert received == (b"us\xc3\xa9r", b"p\xc3\xa4ss")


@pytest.mark.asyncio
async def test_socks5_non_ascii_credentials_written_raw_go_as_utf8():
    received = await _socks5_credentials_received("usér:päss")
    assert received == (b"us\xc3\xa9r", b"p\xc3\xa4ss")


@pytest.mark.asyncio
async def test_socks5_255_bytes_after_decoding_are_accepted():
    # 255 bytes decoded, 765 characters as written: the limit is on what is SENT.
    name, password = "%61" * 255, "%62" * 255
    received = await _socks5_credentials_received(f"{name}:{password}")
    assert received == (b"a" * 255, b"b" * 255)


@pytest.mark.parametrize(
    "userinfo",
    [
        f"{'a' * 256}:pw",
        f"user:{'b' * 256}",
        # 128 characters, 256 bytes: counted in bytes, not characters.
        f"{'%C3%A9' * 128}:pw",
        f"user:{'%C3%A9' * 128}",
        # A username or password of no bytes is not one RFC 1929 can carry.
        ":pw",
        "user:",
    ],
)
def test_socks5_credentials_outside_1_to_255_bytes_are_refused(userinfo):
    url = f"socks5://{userinfo}@127.0.0.1:1080"
    with pytest.raises(ValueError, match="255") as info:
        AuthenticatedProxyForwarder(url)
    assert "a" * 20 not in str(info.value)
    assert "b" * 20 not in str(info.value)


@pytest.mark.parametrize("scheme", ["socks5", "socks5h", "socks"])
def test_socks5_the_spawn_preflight_refuses_what_the_forwarder_would(scheme):
    url = f"{scheme}://user:{'p' * 256}@127.0.0.1:1080"
    with pytest.raises(ProxyConfigError, match="255"):
        parse_proxy_config(url)
    with pytest.raises(CallerError, match="255"):
        require_valid_proxy(url)


@pytest.mark.asyncio
async def test_socks5_an_upstream_that_refuses_the_credentials_is_reported_not_hung():
    with FakeSocks5Upstream(auth_status=1) as upstream:
        async with _forwarding_to("socks5", "user:pass", upstream) as forwarder:
            assert not await _socks5_tunnel(forwarder)
        assert upstream.password == b"pass"


# --- One decode, in the one place the URL is parsed -----------------------------------


@pytest.mark.parametrize("scheme", ["http", "socks5"])
def test_credentials_that_are_not_utf8_once_decoded_are_refused_by_name(scheme):
    # "%ff" is no UTF-8: replacing it would send a string nobody typed.
    url = f"{scheme}://user:p%ffw@127.0.0.1:1080"
    with pytest.raises(ProxyConfigError) as info:
        AuthenticatedProxyForwarder(url)
    assert "UTF-8" in str(info.value)
    assert "write a literal % as %25" in str(info.value)
    assert "ffw" not in str(info.value)
    with pytest.raises(CallerError, match="UTF-8"):
        require_valid_proxy(url)


def test_what_the_spawn_tool_documents_about_writing_credentials_is_true():
    """``spawn_browser``'s ``proxy`` argument says: ``/``, ``?`` and ``#`` are written
    percent-encoded, ``@`` and ``:`` in a password work either way, a ``:`` in a username
    is ``%3A``."""
    raw = parse_proxy_config("http://user:p@s:s@h.example:8080")
    assert (raw.username, raw.password) == ("user", "p@s:s")
    assert parse_proxy_config("http://user:p%40s%3As@h.example:8080") == raw
    assert (
        parse_proxy_config(
            "http://us%3Aer:pw@h.example:1080".replace("http", "socks5")
        ).username
        == "us:er"
    )
    for written in ("/", "?", "#"):
        with pytest.raises(ProxyConfigError):
            parse_proxy_config(f"http://user:p{written}w@h.example:8080")
    encoded = parse_proxy_config("http://user:p%2F%3F%23w@h.example:8080")
    assert encoded.password == "p/?#w"


def test_the_parsed_config_carries_the_decoded_credentials_once():
    config = parse_proxy_config(
        f"http://{_USER_ENCODED}:{_PASSWORD_ENCODED}@h.example:8080"
    )
    assert (config.username, config.password) == (_USER, _PASSWORD)
    assert config.server == "http://h.example:8080"
    # "%2540" decoded once is "%40": the launch path never decodes it again.
    again = parse_proxy_config("http://user:pw%2540@h.example:8080")
    assert again.password == "pw%40"


# --- No log line carries a credential -------------------------------------------------


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []
        self._formatter = logging.Formatter("%(name)s %(levelname)s %(message)s")

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self._formatter.format(record))  # includes the traceback


@pytest.fixture
def everything_logged():
    """Every record the process logs, plus what the debug logger keeps in memory."""
    handler = _Capture()
    root = logging.getLogger()
    previous = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield lambda: "\n".join(
            [
                *handler.lines,
                str(debug_logger._errors),  # noqa: SLF001  PERMANENT(the debug logger's own memory is what the test reads)
                str(debug_logger._warnings),  # noqa: SLF001  PERMANENT(the debug logger's own memory is what the test reads)
                str(debug_logger._info),  # noqa: SLF001  PERMANENT(the debug logger's own memory is what the test reads)
            ]
        )
    finally:
        root.removeHandler(handler)
        root.setLevel(previous)


def test_the_log_capture_would_see_a_credential_if_one_were_logged(everything_logged):
    debug_logger.log_info("proxy_forwarder", "canary", "canary-secret-1")
    logging.getLogger("stealth.proxy").warning("canary-secret-2")
    seen = everything_logged()
    assert "canary-secret-1" in seen
    assert "canary-secret-2" in seen


@pytest.mark.asyncio
async def test_no_log_line_carries_the_encoded_or_the_decoded_credentials(
    everything_logged,
):
    user_enc, pass_enc = "Zq%7Bu9%40w", "Zq%3Dx9%2Fw%25V"
    user_dec, pass_dec = "Zq{u9@w", "Zq=x9/w%V"
    for scheme, upstream, tunnel in (
        ("http", FakeHttpProxyUpstream(), _http_tunnel),
        ("socks5", FakeSocks5Upstream(), _socks5_tunnel),
        ("socks5", FakeSocks5Upstream(auth_status=1), _socks5_tunnel),  # a refusal
    ):
        with upstream:
            async with _forwarding_to(
                scheme, f"{user_enc}:{pass_enc}", upstream
            ) as forwarder:
                await tunnel(forwarder)
    # The refusal paths too: none echoes the value it refused.
    for url in (
        f"socks5://{user_enc}:{'p' * 300}@127.0.0.1:1",
        f"http://{user_enc}%3A:{pass_enc}%ff@127.0.0.1:1",
    ):
        with pytest.raises(ProxyConfigError):
            AuthenticatedProxyForwarder(url)

    seen = everything_logged()
    assert "Started http forwarder" in seen  # the capture saw this run
    for secret in (user_enc, pass_enc, user_dec, pass_dec, "Zq", "p" * 20):
        assert secret not in seen, "a credential reached a log line"
