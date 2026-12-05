"""Login discovery never submits a form (T-24029).

A walk to a sign-in form follows links and presses buttons by their words. A page shaped
like github.com/login (a form of required fields and a "Sign in" submit button) showed
Chrome's "Please fill out this field" bubble after a walk: a bubble is what a submit of
empty required fields shows, so the question is whether the walk pressed the submit
control. Real Chrome, local pages: every page reports each ``submit``, ``invalid`` and
``click`` it sees to the server (a beacon survives the navigation a submit causes),
and the form's own action is a route the server records.
"""

from __future__ import annotations

import contextlib
import http.server
import threading
import urllib.parse

import pytest

from e2e_helpers import (
    get_fn,
    integration_pytestmark,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import (
    login_discover,
    login_flow,
    login_form,
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import LOOPBACK_ENV

pytestmark = [integration_pytestmark(), pytest.mark.timeout(240)]

#: Every page tells the server what its document saw, in the capture phase (``invalid``
#: does not bubble): ``/event?<type>&<id of the target>``.
RECORD = """<script>
for (const type of ['submit', 'invalid', 'click']) {
  document.addEventListener(type, (e) => navigator.sendBeacon(
    '/event?' + type + '&' + encodeURIComponent(e.target.id || e.target.localName)
  ), true);
}
</script>"""

#: The form of github.com/login: required fields, a "Sign in" submit control.
GITHUB_FORM = """<form action="/submitted" method=post>
  <input id=login_field name=login required autocomplete="username webauthn">
  <input id=password name=password type=password required
         autocomplete=current-password>
  <input id=go type=submit value="Sign in">
</form>"""
#: The same form without a hint on the username box and no password field: a page the
#: walk reads as "maybe a form", which it takes only when nothing else is left to follow.
WEAK = '<form action="/submitted" method=post><input id=email type=email name=email required>'

PAGES = {
    "/github-shaped": GITHUB_FORM,
    "/signin": GITHUB_FORM,
    "/submit-button": WEAK + "<button id=go type=submit>Sign in</button></form>",
    "/untyped-button": WEAK + "<button id=go>Sign in</button></form>",
    "/submit-input": WEAK + '<input id=go type=submit value="Sign in"></form>',
    "/image-input": WEAK
    + '<input id=go type=image alt="Sign in" src="/none.png"></form>',
    "/button-of-form": WEAK.replace("<form ", "<form id=f ")
    + "</form><button id=go form=f>Sign in</button>",
    "/button-in-form-with-a-link": WEAK
    + "<button id=go type=submit>Sign in</button></form>"
    + '<a href="/signin">Account</a>',
    "/anchor-in-form": WEAK + "<a id=go role=button>Sign in</a></form>",
    "/menu-button-in-form": WEAK
    + """<button id=go type=button onclick="location.href='/signin'">Sign in</button></form>""",
    "/menu-button-beside-form": WEAK
    + """</form><button id=go onclick="location.href='/signin'">Sign in</button>""",
}


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture(scope="module")
def site():
    events: list[str] = []
    submitted: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _reply(self, status, body=""):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in PAGES:
                self._reply(200, RECORD + PAGES[path])
            else:
                self._reply(404)

        def do_POST(self):
            parts = urllib.parse.urlsplit(self.path)
            if parts.path == "/event":
                events.append(urllib.parse.unquote(parts.query))
            else:
                submitted.append(parts.path)
            self._reply(204 if parts.path == "/event" else 200, "")

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.events, server.submitted = events, submitted  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def loopback(monkeypatch):
    monkeypatch.setenv(LOOPBACK_ENV, "1")
    get_settings.cache_clear()
    monkeypatch.setattr(login_discover, "WAIT_S", 1.0)
    yield
    get_settings.cache_clear()


@contextlib.asynccontextmanager
async def _tab_on(url, tmp_path):
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    spawned = await spawn(
        headless=True,
        user_data_dir=str(tmp_path / "login-discover"),
        **sandbox_kwargs(),
    )
    iid = spawned["instance_id"]
    try:
        await get_fn("navigate")(instance_id=iid, url=url)
        tab = await runtime.browser_manager.get_tab(iid)
        assert tab is not None
        yield tab
    finally:
        await close(instance_id=iid)


async def _discover(server, path, tmp_path):
    base = f"http://127.0.0.1:{server.server_port}"
    server.events.clear()
    server.submitted.clear()
    hosts = vault_site.default_hosts("127.0.0.1")
    async with _tab_on(f"{base}/signin", tmp_path) as tab:
        server.events.clear()  # the page this tab started on is not the walk's
        found = await login_discover.discover(
            login_flow.ops(tab, hosts),
            f"{base}{path}",
            login_discover.trusted_hosts("127.0.0.1"),
            25.0,
        )
        pressed = [e for e in server.events if e.startswith("click&")]
        return base, found, list(server.events), list(server.submitted), pressed


def _nothing_was_submitted(events, submitted):
    """No ``submit`` and no ``invalid`` (what a bubble is) event, and no request to the
    form's own action."""
    assert [e for e in events if e.split("&")[0] in ("submit", "invalid")] == []
    assert submitted == []


async def test_a_page_shaped_like_github_login_is_the_form_and_nothing_is_pressed(
    site, tmp_path, loopback
):
    base, found, events, submitted, pressed = await _discover(
        site, "/github-shaped", tmp_path
    )
    assert isinstance(found, login_discover.Found), found
    assert found.url == f"{base}/github-shaped"
    _nothing_was_submitted(events, submitted)
    assert pressed == []


@pytest.mark.parametrize(
    "path",
    [
        "/submit-button",
        "/untyped-button",
        "/submit-input",
        "/image-input",
        "/button-of-form",
    ],
)
async def test_a_submit_control_is_never_pressed_to_reach_a_sign_in_form(
    site, tmp_path, loopback, path
):
    """A ``<button>`` (typed or not), an ``<input type=submit|image>`` and a button
    owned by a form through ``form=`` all say "Sign in" and submit the form around
    them: discovery leaves them alone, whatever their words."""
    _base, _found, events, submitted, pressed = await _discover(site, path, tmp_path)
    _nothing_was_submitted(events, submitted)
    assert pressed == []


async def test_the_link_is_followed_when_the_submit_control_is_what_ranks_first(
    site, tmp_path, loopback
):
    base, found, events, submitted, pressed = await _discover(
        site, "/button-in-form-with-a-link", tmp_path
    )
    _nothing_was_submitted(events, submitted)
    assert pressed == []
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{base}/signin"


async def test_an_anchor_that_is_a_button_is_not_pressed_either(
    site, tmp_path, loopback
):
    _base, _found, events, submitted, pressed = await _discover(
        site, "/anchor-in-form", tmp_path
    )
    _nothing_was_submitted(events, submitted)
    assert pressed == []


@pytest.mark.parametrize("path", ["/menu-button-in-form", "/menu-button-beside-form"])
async def test_a_button_that_submits_nothing_is_still_pressed(
    site, tmp_path, loopback, path
):
    """A menu button is a way to the form even beside, or inside, a form it does not
    submit (``type=button``, or no form at all): it is pressed, and nothing is sent."""
    base, found, events, submitted, pressed = await _discover(site, path, tmp_path)
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{base}/signin"
    _nothing_was_submitted(events, submitted)
    assert pressed == ["click&go"]


async def test_the_records_name_the_controls_that_submit_a_form(site, tmp_path):
    base = f"http://127.0.0.1:{site.server_port}"
    async with _tab_on(f"{base}/untyped-button", tmp_path) as tab:
        records = await login_form.link_records(tab)
    by_text = {r["text"]: r for r in records}
    assert by_text["Sign in"]["submits"] is True
