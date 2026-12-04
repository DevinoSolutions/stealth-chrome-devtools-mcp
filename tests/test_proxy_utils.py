"""Behavioral tests for proxy_utils — proxy URL parsing, arg merging, redaction.

Pure functions, no browser. These guard the launch path: a malformed proxy must
raise (not silently launch Chrome unproxied), IPv6 hosts must be bracketed, and
credentials must never leak into logged/echoed launch args.
"""

import pytest

from stealth_chrome_devtools_mcp.embedded.proxy_utils import (
    ProxyConfig,
    ProxyConfigError,
    merge_proxy_server_arg,
    parse_proxy_config,
    redact_launch_arg,
)


class TestParseProxyConfig:
    def test_full_url_with_credentials(self):
        cfg = parse_proxy_config("http://user:pass@host.example:8080")
        assert cfg == ProxyConfig(
            server="http://host.example:8080", username="user", password="pass"
        )

    def test_bare_host_port_defaults_to_http(self):
        cfg = parse_proxy_config("10.0.0.5:3128")
        assert cfg.server == "http://10.0.0.5:3128"
        assert cfg.username is None and cfg.password is None

    def test_scheme_preserved(self):
        assert (
            parse_proxy_config("socks5://1.2.3.4:1080").server
            == "socks5://1.2.3.4:1080"
        )

    def test_ipv6_host_is_bracketed(self):
        cfg = parse_proxy_config("http://[::1]:8080")
        assert cfg.server == "http://[::1]:8080"

    def test_empty_raises(self):
        with pytest.raises(ProxyConfigError):
            parse_proxy_config("   ")

    def test_missing_port_raises(self):
        with pytest.raises(ProxyConfigError):
            parse_proxy_config("http://host.example")

    def test_username_without_password_raises(self):
        with pytest.raises(ProxyConfigError):
            parse_proxy_config("http://user@host.example:8080")

    def test_password_without_username_raises(self):
        # urlsplit gives username="" here (not None); the guard must still fire.
        with pytest.raises(ProxyConfigError):
            parse_proxy_config("http://:pass@host.example:8080")

    def test_username_with_empty_password_raises(self):
        # Symmetric to the above: "user:@host" -> password="" must be rejected,
        # not silently accepted as a real credential.
        with pytest.raises(ProxyConfigError):
            parse_proxy_config("http://user:@host.example:8080")

    @pytest.mark.characterization
    def test_proxy_creds_percent_encoding(self):
        """PIN (finding A12): credentials are NOT percent-decoded — fix owned by
        plan_RELEASE W-B3 (the proxy suite). ``urlsplit`` returns userinfo
        percent-ENCODED, so a proxy password like ``p@ss`` (written ``p%40ss`` in
        the URL) is forwarded literally as ``p%40ss`` and auth fails. This pins
        the current (encoded) behaviour so W-B3's ``urllib.parse.unquote`` fix
        surfaces as a deliberate pin update, not a silent pass. C8 changes NO
        production code (proxy_utils.py / proxy_forwarder.py stay untouched)."""
        cfg = parse_proxy_config("http://us%40er:p%40ss@host.example:8080")
        # Current behaviour: still-encoded (the bug W-B3 will fix to us@er / p@ss).
        assert cfg.username == "us%40er"
        assert cfg.password == "p%40ss"


class TestMergeProxyServerArg:
    def test_none_leaves_args_untouched(self):
        args = ["--headless", "--no-sandbox"]
        assert merge_proxy_server_arg(args, None) == args

    def test_appends_single_proxy_arg(self):
        out = merge_proxy_server_arg(["--headless"], "http://host:8080")
        assert out == ["--headless", "--proxy-server=http://host:8080"]

    def test_replaces_existing_proxy_arg(self):
        out = merge_proxy_server_arg(
            ["--proxy-server=http://old:1", "--headless"], "http://new:2"
        )
        assert out.count("--proxy-server=http://new:2") == 1
        assert "--proxy-server=http://old:1" not in out
        assert "--headless" in out


class TestRedactLaunchArg:
    def test_redacts_credentials_in_proxy_arg(self):
        out = redact_launch_arg("--proxy-server=http://user:secret@host:8080")
        assert "user" not in out and "secret" not in out
        assert out == "--proxy-server=http://host:8080"

    def test_redacts_credentials_in_bare_url(self):
        out = redact_launch_arg("http://user:secret@host:8080/path")
        assert "secret" not in out and "user" not in out
        assert "host:8080" in out

    def test_proxy_arg_without_credentials_unchanged(self):
        arg = "--proxy-server=http://host:8080"
        assert redact_launch_arg(arg) == arg

    def test_plain_flag_unchanged(self):
        assert redact_launch_arg("--headless") == "--headless"

    def test_non_string_coerced(self):
        assert redact_launch_arg(12345) == "12345"


class TestProxySchemeAllowlist:
    """T-23747: the scheme is validated at spawn, by name, never echoing creds."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://h.example:1",
            "https://h.example:1",
            "socks4://h.example:1",
            "socks5://h.example:1",
            "socks5h://h.example:1",
            "SOCKS5://u:p@h.example:1",
            "socks5://u:p@h.example:1",
        ],
    )
    def test_allowed_schemes_still_parse(self, url):
        assert parse_proxy_config(url).server.endswith("h.example:1")

    @pytest.mark.parametrize("scheme", ["ftp", "bogus", "socks", "socks4a"])
    @pytest.mark.parametrize("creds", ["", "u:p@"])
    def test_unknown_scheme_refused_naming_scheme_and_accepted(self, scheme, creds):
        with pytest.raises(ProxyConfigError) as info:
            parse_proxy_config(f"{scheme}://{creds}h.example:1")
        text = str(info.value)
        assert f"{scheme}://" in text
        for accepted in ("http://", "https://", "socks4://", "socks5://", "socks5h://"):
            assert accepted in text

    def test_socks4_without_credentials_allowed(self):
        assert parse_proxy_config("socks4://h.example:1080").server == (
            "socks4://h.example:1080"
        )

    def test_socks4_with_credentials_refused_with_reason_and_alternative(self):
        with pytest.raises(ProxyConfigError) as info:
            parse_proxy_config("socks4://sekret-user:sekret-pass@h.example:1080")
        text = str(info.value)
        assert "socks4://" in text and "SOCKS5 only" in text and "socks5://" in text

    @pytest.mark.parametrize(
        "url",
        [
            "socks4://sekret-user:sekret-pass@h.example:1080",
            "bogus://sekret-user:sekret-pass@h.example:1080",
            "http://sekret-user:sekret-pass@h.example",
            "http://sekret-user@h.example:8080",
            "sekret-user:sekret-pass@h.example:notaport",
            "http://sekret-user:sekret-pass@:8080",
        ],
    )
    def test_no_refusal_echoes_credentials(self, url):
        with pytest.raises(ProxyConfigError) as info:
            parse_proxy_config(url)
        assert "sekret" not in str(info.value)

    def test_refusal_is_a_tool_error(self):
        from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

        with pytest.raises(ToolError):
            parse_proxy_config("bogus://h.example:1")


def test_spawn_path_raises_tool_error_not_plain_exception():
    from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager
    from stealth_chrome_devtools_mcp.embedded.models import BrowserOptions
    from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

    manager = BrowserManager.__new__(BrowserManager)
    with pytest.raises(ToolError, match="Unsupported proxy scheme bogus://"):
        manager._resolve_proxy(BrowserOptions(proxy="bogus://u:p@h.example:1"))
    config, forwarder, server = manager._resolve_proxy(
        BrowserOptions(proxy="socks4://h.example:1")
    )
    assert (forwarder, server) == (None, "socks4://h.example:1")
