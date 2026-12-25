"""What ``login_session.already`` reads from a real page (amazon.ca, 2026-12-23).

Real Chrome, local pages. The decision on one reading is pinned in
``test_login_already_signed_in.py``; this pins that the browser really gives it what it
needs: a sign-out anchor that sits in a menu with no box (``display:none``, which the
visible controls of ``login_form.link_records`` never hold), and nothing sent to the
page beyond the load.
"""

from __future__ import annotations

import contextlib
import http.server
import threading

import pytest

from e2e_helpers import (
    get_fn,
    integration_pytestmark,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import login_flow, login_session, vault_site
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import LOOPBACK_ENV

pytestmark = integration_pytestmark()

SIGNED_IN_HOME = """<html><body>
<a href="/account">Hello, Sam Account</a>
<div style="display:none"><a href="/switch/signin">Switch Accounts</a>
<a href="/gp/flex/sign-out.html?action=sign-out">Sign Out</a></div>
</body></html>"""
#: Signed out, with an "Account" link and nothing else that says so (no "sign in").
SIGNED_OUT_ACCOUNT_ONLY = (
    '<html><body><a href="/account">Account</a> <a href="/cart">Cart</a></body></html>'
)
#: A hidden sign-out in the template, and the "Sign in" a signed-out visitor sees.
SIGNED_OUT_WITH_HIDDEN_SIGN_OUT = """<html><body><a href="/signin">Sign in</a>
<div style="display:none"><a href="/sign-out">Sign Out</a></div></body></html>"""
#: A signed-out header's closed menu: "Sign in" and "Sign Out" both in the DOM, neither
#: with a box, and nothing visible that offers a sign-in.
SIGNED_OUT_WITH_BOTH_HIDDEN = """<html><body><a href="/account">Account</a>
<div style="display:none"><a href="/signin">Sign in</a>
<a href="/sign-out">Sign Out</a></div></body></html>"""
WITH_A_FORM = """<html><body><form action="/x" method=post>
<input name=password type=password autocomplete=current-password></form>
<div style="display:none"><a href="/sign-out">Sign Out</a></div></body></html>"""

PAGES = {
    "/signed-in": SIGNED_IN_HOME,
    "/account-only": SIGNED_OUT_ACCOUNT_ONLY,
    "/hidden-sign-out-and-sign-in": SIGNED_OUT_WITH_HIDDEN_SIGN_OUT,
    "/hidden-both": SIGNED_OUT_WITH_BOTH_HIDDEN,
    "/form": WITH_A_FORM,
}


@pytest.fixture
def site():
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(f"GET {self.path}")
            body = PAGES.get(self.path.split("?")[0])
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def do_POST(self):
            seen.append(f"POST {self.path}")
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.seen = seen  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def loopback(monkeypatch):
    monkeypatch.setenv(LOOPBACK_ENV, "1")
    get_settings.cache_clear()
    monkeypatch.setattr(login_session, "WAIT_S", 3.0)
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@contextlib.asynccontextmanager
async def _tab(tmp_path):
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    spawned = await spawn(
        headless=True, user_data_dir=str(tmp_path / "login-session"), **sandbox_kwargs()
    )
    iid = spawned["instance_id"]
    try:
        tab = await runtime.browser_manager.get_tab(iid)
        assert tab is not None
        yield tab
    finally:
        await close(instance_id=iid)


async def _already(site, path, tmp_path):
    hosts = vault_site.default_hosts("127.0.0.1")
    async with _tab(tmp_path) as tab:
        answer, _walk = await login_session.already(
            login_flow.ops(tab, hosts), f"http://127.0.0.1:{site.server_port}{path}"
        )
        return answer


async def test_a_hidden_sign_out_menu_is_read_and_the_home_is_a_session(
    site, tmp_path, loopback
):
    assert await _already(site, "/signed-in", tmp_path) == login_session.SIGNED_IN
    # read, and nothing else was asked of the site (a browser asks for its icon)
    assert [s for s in site.seen if "favicon" not in s] == ["GET /signed-in"]


@pytest.mark.parametrize(
    "path",
    ["/account-only", "/hidden-sign-out-and-sign-in", "/hidden-both", "/form"],
)
async def test_a_page_without_the_evidence_is_not_a_session(
    site, tmp_path, loopback, path
):
    assert await _already(site, path, tmp_path) is None
    assert [s for s in site.seen if s.startswith("POST")] == []
