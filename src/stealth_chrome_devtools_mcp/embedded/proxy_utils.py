"""Proxy parsing and Chrome launch-arg helpers."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote, urlsplit, urlunsplit

from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.tool_errors import CallerError

# THE one allowlist of proxy schemes (T-23747): the spellings a CALLER may use.
# Chrome's own URI schemes are narrower: it knows no ``socks5h``, and ``socks``
# is its SOCKS5, so both reach Chrome as ``socks5`` (``CHROME_SCHEME``). An
# authenticated proxy goes through ``AuthenticatedProxyForwarder``, which speaks
# HTTP(S) CONNECT and SOCKS5 only.
PROXY_SCHEMES = ("http", "https", "socks4", "socks5", "socks", "socks5h")
CHROME_SCHEME = {"socks": "socks5", "socks5h": "socks5"}
#: RFC 1929 §2: the username and the password of a SOCKS5 login are 1 to 255 octets
#: each (a one-byte length in front of each).
SOCKS5_FIELD_MAX_BYTES = 255


class ProxyConfigError(ValueError):
    """Raised when a proxy URL cannot be parsed safely. The spawn tool turns it
    into a ``CallerError`` before any profile is created."""


def _without_userinfo(raw: str) -> str:
    """``raw`` with any ``user:pass@`` removed, so no message echoes credentials."""
    if "@" not in raw:
        return raw
    head, _, tail = raw.rpartition("@")
    scheme, sep, _ = head.partition("://")
    return f"{scheme}{sep}{tail}" if sep else tail


def decode_userinfo(value: str) -> str:
    """The username or password of a proxy URL, percent-decoded ONCE (RFC 3986 §3.2.1).

    THE one decode of a proxy URL's credentials: a value with ``@``, ``:``, ``/`` or
    ``%`` in it can only be written percent-encoded (``us%40er`` is ``us@er``), and
    every consumer wants the text the proxy knows. ``unquote``, never ``unquote_plus``:
    a ``+`` in a URL's userinfo is a plus. A ``%`` that starts no escape stays as
    written (``100%zz``), and a literal ``%`` that IS followed by two hex digits must be
    written ``%25``. The decoded bytes must be UTF-8 (the encoding every consumer
    sends them in), or this refuses, by name and without the value, rather than send a
    replacement character nobody typed."""
    try:
        return unquote(value, errors="strict")
    except UnicodeDecodeError:
        raise ProxyConfigError(
            "Invalid proxy URL (a username or password is not UTF-8 once "
            "percent-decoded; write a literal % as %25)"
        ) from None


def check_credentials_fit(scheme: str, username: str, password: str) -> None:
    """Refuse a DECODED login its scheme's wire format cannot carry, by name and
    without the value: sending it would authenticate as something else.

    SOCKS5 (RFC 1929): each of the two is 1 to 255 UTF-8 bytes, counted after
    decoding. HTTP Basic (RFC 7617 §2): the username has no ``:``, because a proxy
    splits the pair at the first one."""
    if scheme.startswith("socks"):
        for name, value in (("username", username), ("password", password)):
            if not 1 <= len(value.encode()) <= SOCKS5_FIELD_MAX_BYTES:
                raise ProxyConfigError(
                    f"A SOCKS5 {name} must be 1 to {SOCKS5_FIELD_MAX_BYTES} bytes "
                    "once percent-decoded (RFC 1929)"
                )
    elif ":" in username:
        raise ProxyConfigError(
            "An HTTP proxy username cannot contain a colon once percent-decoded: "
            "Basic authentication joins it to the password with one (RFC 7617)"
        )


@dataclass(frozen=True)
class ProxyConfig:
    """Parsed proxy configuration. ``username`` and ``password`` are DECODED."""

    server: str
    username: str | None = None
    password: str | None = None


def _format_host(hostname: str) -> str:
    if ":" in hostname and not hostname.startswith("["):
        return f"[{hostname}]"
    return hostname


def parse_proxy_config(proxy_url: str) -> ProxyConfig:
    """Parse a proxy URL into a Chrome-compatible server string + credentials.

    Refuses, at spawn and by name, a scheme outside ``PROXY_SCHEMES`` and a
    ``socks4`` proxy WITH credentials. No message carries the username or
    password."""

    if not isinstance(proxy_url, str) or not proxy_url.strip():
        raise ProxyConfigError("Proxy URL is empty")

    raw = proxy_url.strip()
    shown = _without_userinfo(raw)
    value = raw if "://" in raw else f"http://{raw}"

    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ProxyConfigError(f"Invalid proxy URL: {shown}") from None

    hostname = parsed.hostname
    if not hostname:
        raise ProxyConfigError(f"Invalid proxy URL (missing hostname): {shown}")
    if port is None:
        raise ProxyConfigError(f"Invalid proxy URL (missing port): {shown}")
    # urlsplit yields "" (not None) for an empty userinfo component, e.g.
    # ":pass@host" -> username="". Normalize empty -> None so the both-or-neither
    # credential guard below actually fires on malformed userinfo instead of
    # silently launching a proxy with an empty username/password.
    username = parsed.username or None
    password = parsed.password or None
    if username is not None and password is None:
        raise ProxyConfigError(
            f"Invalid proxy URL (username requires password): {shown}"
        )
    if password is not None and username is None:
        raise ProxyConfigError(
            f"Invalid proxy URL (password requires username): {shown}"
        )

    if "@" in raw and username is None:
        # ``http://user:pw/x@host:80``: the "@" sits past the authority, so the
        # username and password would become host and port. Never echoed.
        raise ProxyConfigError("Invalid proxy URL (an '@' outside user:password@host)")

    scheme = parsed.scheme or "http"
    accepted = ", ".join(f"{name}://" for name in PROXY_SCHEMES)
    if scheme not in PROXY_SCHEMES:
        raise ProxyConfigError(
            f"Unsupported proxy scheme {scheme}:// - accepted schemes are {accepted}"
        )
    if scheme == "socks4" and username is not None:
        raise ProxyConfigError(
            "socks4:// proxy with a username and password is not supported: the "
            "local forwarder that carries credentials speaks SOCKS5 only. Use "
            "socks5:// for an authenticated SOCKS proxy, or socks4:// without "
            "credentials"
        )

    if username is not None and password is not None:
        username, password = decode_userinfo(username), decode_userinfo(password)
        check_credentials_fit(scheme, username, password)

    scheme = CHROME_SCHEME.get(scheme, scheme)
    server = urlunsplit((scheme, f"{_format_host(hostname)}:{port}", "", "", ""))

    return ProxyConfig(
        server=server,
        username=username,
        password=password,
    )


def require_valid_proxy(proxy_url: str | None) -> None:
    """The spawn tool's pre-flight: a bad proxy is the caller's own input, so it
    refuses as a ``CallerError`` before any profile is created."""
    if proxy_url:
        try:
            parse_proxy_config(proxy_url)
        except ProxyConfigError as error:
            raise CallerError(str(error)) from None


def merge_proxy_server_arg(args: list[str], proxy_server: str | None) -> list[str]:
    """Ensure args contain exactly one --proxy-server=... entry."""

    if not proxy_server:
        return args
    prefix = "--proxy-server="
    filtered = [arg for arg in args if not arg.startswith(prefix)]
    filtered.append(f"{prefix}{proxy_server}")
    return filtered


def redact_launch_arg(arg: str) -> str:
    """Redact any userinfo embedded in URL-ish launch args (best-effort)."""

    if not isinstance(arg, str):
        return str(arg)

    prefix = "--proxy-server="
    if arg.startswith(prefix):
        value = arg[len(prefix) :]
        try:
            parsed = urlsplit(value if "://" in value else f"http://{value}")
            if parsed.username or parsed.password:
                hostname = parsed.hostname or ""
                host = _format_host(hostname)
                netloc = host
                if parsed.port is not None:
                    netloc = f"{host}:{parsed.port}"
                sanitized = urlunsplit(
                    (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
                )
                return f"{prefix}{sanitized}"
        except Exception as e:  # noqa: BLE001  plan_M10a (F-181 row 11)
            # SECURITY: log only the exception TYPE, never
            # str(e) or `value` - the un-redacted value may embed real proxy
            # credentials, which is exactly what this function exists to
            # protect, and urlsplit's message format is not contractually
            # guaranteed to never echo fragments of its malformed input.
            debug_logger.log_warning(
                "proxy_utils", "redact_launch_arg", type(e).__name__
            )
            return prefix + "<redacted>"

    if "://" in arg and "@" in arg:
        try:
            parsed = urlsplit(arg)
            if parsed.username or parsed.password:
                hostname = parsed.hostname or ""
                host = _format_host(hostname)
                netloc = host
                if parsed.port is not None:
                    netloc = f"{host}:{parsed.port}"
                return urlunsplit(
                    (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
                )
        except Exception as e:  # noqa: BLE001  plan_M10a (F-181 row 12)
            # SECURITY: same constraint as above - type only, see row 11.
            debug_logger.log_warning(
                "proxy_utils", "redact_launch_arg", type(e).__name__
            )
            return "<redacted>"

    return arg
