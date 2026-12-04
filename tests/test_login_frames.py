"""A sign-in form inside an iframe, in a real Chrome (T-22231).

The top page is on host A and holds NO input; an iframe on host B holds an
email-then-password form that is drawn a moment after the frame loads, as the sign-in
widget of a seller portal is. Both hosts are loopback names served by one local server
(Chrome resolves ``*.localhost`` itself), so no real site, account or password is
involved. Two pairs: ``a.x.localhost`` and ``b.x.localhost`` are one SITE (Chrome
serves the frame in the page's process), ``a.localhost`` and ``b.localhost`` are two
(Chrome serves the frame from another process, which is not in the tab's frame tree
and which ``--disable-features=IsolateOrigins,site-per-process`` does not prevent:
measured on Chrome 158).

The host gate admits only ``https`` and ``127.0.0.1`` loopback, which cannot name two
hosts, so these tests stand in a gate with the same SHAPE (an exact host, ``http``):
what is under test is the plumbing around it (which frame, which top page, which form
action are asked), and the gate itself is pinned in ``test_login_flow_guards``.
"""

from __future__ import annotations

import http.server
import json
import secrets
import threading
import urllib.parse

import pytest

from e2e_helpers import get_fn, integration_pytestmark, sandbox_kwargs, warmup_once
from stealth_chrome_devtools_mcp.embedded import login_flow, login_trace
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from vault_helpers import password_entry

pytestmark = integration_pytestmark()

USER = "alice@example.test"
RIGHT = secrets.token_urlsafe(18)

#: ``(top host, frame host)``: one site, then two.
SAME_SITE = ("a.x.localhost", "b.x.localhost", "")
CROSS_SITE = ("a.localhost", "b.localhost", "")
#: One site again, but the frame is sandboxed with no ``allow-same-origin``: Chrome
#: serves it from another process too, and its own ``focus()`` does not take there.
SANDBOXED = ("a.x.localhost", "b.x.localhost", "allow-scripts allow-forms")
PAIRS = pytest.mark.parametrize(
    "pair",
    [SAME_SITE, CROSS_SITE, SANDBOXED],
    ids=["same-site", "cross-site", "sandboxed"],
)

TOP_PAGE = """<html><body><h1>partner</h1><script>
setTimeout(() => {{
  const f = document.createElement('iframe');
  f.src = 'http://{frame_host}:{port}{frame_path}?tk=one-time&lang=en-us';
  f.width = 420; f.height = 320;
  if ('{sandbox}') f.setAttribute('sandbox', '{sandbox}');
  document.body.appendChild(f);
}}, {frame_delay});
</script></body></html>"""

#: The frame's document loads empty; its email step is drawn ``FORM_DELAY`` ms later;
#: Enter moves to the password step; Enter on that sends both to ``/collect``.
SIGN_IN = """<html><body><div id=slot></div><script>
const state = {{user: ''}};
const draw = (html) => {{ slot.innerHTML = html; }};
setTimeout(() => {{
  draw('<form id=f><input id=u type=email autocomplete=username></form>');
  f.onsubmit = (e) => {{
    e.preventDefault();
    state.user = u.value;
    setTimeout(() => {{
      draw('<form id=g action="{action}" method=post>'
        + '<input id=p type=password autocomplete=current-password></form>');
      g.onsubmit = async (e2) => {{
        e2.preventDefault();
        await fetch('/collect', {{method: 'POST',
          body: JSON.stringify({{user: state.user, password: p.value}})}});
        draw('<p>thanks</p>');
      }};
    }}, 150);
  }};
}}, {form_delay});
</script></body></html>"""


#: The seller portal's sign-in document: an email-first form, and beside it the inputs
#: a fraud vendor plants for a bot to fill (named as it names them). Enter on the email
#: reports what every one of them holds to ``/collect``.
NEWEGG = """<html><body>
<div style="position:absolute;left:-9999px;top:-9999px">
<input id=_bcn_username type=text name=username autocomplete=off>
<input id=_bcn_password type=password name=password autocomplete=off>
<input id=_bcn_email type=email name=email autocomplete=off></div>
<form id=f><input id=e type=email name=signEmail autocomplete="username webauthn">
<button id=signInSubmit>SIGN IN</button></form>
<script>f.onsubmit = (ev) => { ev.preventDefault();
fetch('/collect', {method: 'POST', body: JSON.stringify({user: e.value,
bcn_user: _bcn_username.value, bcn_pw: _bcn_password.value,
bcn_email: _bcn_email.value})}); };</script></body></html>"""


TRAPS_ONLY = """<html><body><div style="position:absolute;left:-9999px">
<input id=_bcn_username type=text name=username autocomplete=off>
<input id=_bcn_password type=password name=password autocomplete=off></div>
</body></html>"""


class Site:
    def __init__(self):
        self.collected: list[dict[str, str]] = []
        self.server = None
        self.frame_delay = 800
        self.form_delay = 1200
        self.action = "/collect"

    @property
    def port(self):
        return self.server.server_port


@pytest.fixture(scope="module")
def site():
    state = Site()

    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, body):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parts.query)
            if parts.path == "/top":
                self._send(
                    TOP_PAGE.format(
                        frame_host=query["frame"][0],
                        port=state.port,
                        frame_path=query.get("path", ["/signin"])[0],
                        frame_delay=state.frame_delay,
                        sandbox=query.get("sandbox", [""])[0],
                    )
                )
            elif parts.path == "/traps-only":
                self._send(TRAPS_ONLY)
            elif parts.path == "/newegg":
                self._send(NEWEGG)
            elif parts.path == "/signin":
                self._send(
                    SIGN_IN.format(
                        action=state.action,
                        form_delay=state.form_delay,
                    )
                )
            else:
                self._send("")

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode()
            state.collected.append(json.loads(body) if body.startswith("{") else {})
            self._send("ok")

        def log_message(self, *args):
            return

    state.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=state.server.serve_forever, daemon=True).start()
    yield state
    state.server.shutdown()
    state.server.server_close()


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture(autouse=True)
def _quick(monkeypatch, site):
    monkeypatch.setattr(login_flow, "OUTCOME_WAIT_S", 1.5)
    monkeypatch.setattr(login_flow, "_REJECT_SETTLE_S", 0.0)
    site.collected.clear()
    site.frame_delay, site.form_delay, site.action = 800, 1200, "/collect"
    login_flow._LABEL.set("newegg")
    login_flow._SITE.set("")

    def allowed(url, hosts):
        parts = urllib.parse.urlsplit(url)
        return parts.scheme == "http" and parts.hostname in hosts

    monkeypatch.setattr(login_flow, "origin_allowed", allowed)


async def _login(site, tmp_path, pair, hosts):
    """Run the sealed login on the page of ``pair[0]`` whose iframe is on ``pair[1]``;
    ``(outcome, detail)``."""
    top, frame, sandbox = pair
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    spawned = await spawn(
        headless=True, user_data_dir=str(tmp_path / "frames"), **sandbox_kwargs()
    )
    iid = spawned["instance_id"]
    try:
        tab = await runtime.browser_manager.get_tab(iid)
        url = f"http://{top}:{site.port}/top?frame={frame}&" + urllib.parse.urlencode(
            {"sandbox": sandbox}
        )
        entry = password_entry(
            site="x.localhost",
            login_url=url,
            hosts=hosts,
            username=USER,
            password=RIGHT,
        )
        return await login_flow._sealed_login(tab, entry)
    finally:
        await close(instance_id=iid)


@PAIRS
async def test_a_form_that_a_child_iframe_draws_late_is_found_and_typed_into(
    site, tmp_path, pair
):
    """(a) + (c): the frame is added to the page after it loaded and draws its form
    after that; the login waits for it, and with the frame's host allowed the email
    and then the password are typed into the frame."""
    top, frame, _sandbox = pair
    outcome, detail = await _login(site, tmp_path, pair, [top, frame])
    assert site.collected == [{"user": USER, "password": RIGHT}], (outcome, detail)
    assert "no username or password field" not in detail
    assert RIGHT not in detail
    # the page then showed "thanks" with no form: not a rejection, not a guess
    assert outcome == "needs_user"
    assert "no clear answer" in detail


@PAIRS
async def test_a_form_in_a_frame_on_a_host_not_allowed_is_named_and_not_typed_into(
    site, tmp_path, pair
):
    """(b): the only form is in a frame on a host this login does not allow. The
    outcome names that host and the one command that allows it; nothing is typed and
    the entry's host list is not touched."""
    top, frame, _sandbox = pair
    hosts = [top]
    outcome, detail = await _login(site, tmp_path, pair, hosts)
    assert outcome == "needs_user"
    assert f"the sign-in form is in a frame on {frame}" in detail
    assert "which this login does not allow" in detail
    assert f"`stealthy login edit newegg --host {top} --host {frame}`" in detail
    assert "no username or password field" not in detail
    assert site.collected == []
    assert hosts == [top]


@PAIRS
async def test_the_page_around_the_frame_must_be_allowed_too(site, tmp_path, pair):
    """(c): the frame's host is allowed but the page that frames it is not: a login
    host's page framed inside another site is not typed into."""
    _top, frame, _sandbox = pair
    with pytest.raises(ToolError) as caught:
        await _login(site, tmp_path, pair, [frame])
    assert "not on a host" in str(caught.value)
    assert RIGHT not in str(caught.value)
    assert site.collected == []


@PAIRS
async def test_the_form_around_the_field_must_submit_to_an_allowed_host(
    site, tmp_path, pair
):
    """(c): both pages are allowed but the PASSWORD form submits to a third host."""
    top, frame, _sandbox = pair
    site.action = f"http://evil.{frame}:{site.port}/collect"
    with pytest.raises(ToolError) as caught:
        await _login(site, tmp_path, pair, [top, frame])
    assert "not on a host" in str(caught.value)
    assert RIGHT not in str(caught.value)
    assert site.collected == []


@PAIRS
async def test_a_page_with_no_frame_at_all_is_still_no_form_found(
    site, tmp_path, monkeypatch, pair
):
    """The wait ends: with nothing ever drawn the answer stays the old one."""
    monkeypatch.setattr(login_flow, "FIELD_WAIT_S", 2.0)
    monkeypatch.setattr(login_flow, "RELOAD_WAIT_S", 2.0)
    site.frame_delay = 600_000
    top, frame, _sandbox = pair
    outcome, detail = await _login(site, tmp_path, pair, [top, frame])
    assert outcome == "needs_user"
    assert "no username or password field was found" in detail
    assert site.collected == []


@PAIRS
async def test_the_seller_portal_shape_types_the_email_and_never_a_trap(
    site, tmp_path, monkeypatch, pair
):
    """The real email-first form plus the vendor's off-screen traps, in a frame that
    arrives late: the email goes into the real field and nothing into any trap (they
    report back what they hold); the password step never appears here, so the login
    ends there and says so."""
    top, frame, _sandbox = pair
    original = site.server.RequestHandlerClass.do_GET

    def newegg_frame(self):
        self.path = self.path.replace("/signin", "/newegg", 1)
        return original(self)

    monkeypatch.setattr(site.server.RequestHandlerClass, "do_GET", newegg_frame)
    outcome, detail = await _login(site, tmp_path, pair, [top, frame])
    assert outcome == "needs_user", detail
    assert "did not ask for a password" in detail
    assert site.collected == [
        {"user": USER, "bcn_user": "", "bcn_pw": "", "bcn_email": ""}
    ]


@PAIRS
async def test_a_frame_holding_only_traps_is_not_a_form_and_says_what_it_held(
    site, tmp_path, monkeypatch, pair
):
    """Nothing usable anywhere: the answer is the old one, with what each frame held
    (hosts and counts only), and nothing is typed into a trap."""
    top, frame, _sandbox = pair
    monkeypatch.setattr(login_flow, "FIELD_WAIT_S", 4.0)
    monkeypatch.setattr(login_flow, "RELOAD_WAIT_S", 4.0)
    original = site.server.RequestHandlerClass.do_GET

    def traps_only(self):
        self.path = self.path.replace("/signin", "/traps-only", 1)
        return original(self)

    monkeypatch.setattr(site.server.RequestHandlerClass, "do_GET", traps_only)
    outcome, detail = await _login(site, tmp_path, pair, [top, frame])
    assert outcome == "needs_user"
    assert "no username or password field was found on the page (looked at: " in detail
    assert f"a frame at http://{frame}:" in detail
    assert ": 2 input(s); not usable: 2 offscreen" in detail
    assert f"the page at http://{top}:" in detail
    assert "?" not in detail  # and no query string
    assert RIGHT not in detail
    assert site.collected == []


@PAIRS
async def test_the_trace_names_the_frame_its_host_and_the_gates_decision(
    site, tmp_path, pair
):
    """The Newegg shape: the trace of a login whose only form is in a frame on a host
    it does not allow names that frame and host, says the gate did not allow it, and
    holds no secret, no query (the page and the frame both carry one) and no value."""
    top, frame, _sandbox = pair
    token = login_trace.start()
    login_trace.know(username=USER, password=RIGHT, show_username=False)
    try:
        outcome, detail = await _login(site, tmp_path, pair, [top])
        steps = login_trace.snapshot()
    finally:
        login_trace.end(token)
    assert outcome == "needs_user"
    seen = [saw for step in steps for saw in step.get("saw", {}).get("frames", [])]
    [framed] = [one for one in seen if one["frame"] == "frame"]
    assert framed["host"] == frame
    assert framed["allowed"] is False
    assert framed["usable"] == {"username": 1}
    [page] = {one["host"] for one in seen if one["frame"] == "page"}
    assert page == top
    gates = [step["saw"]["gate"] for step in steps if "gate" in step.get("saw", {})]
    assert gates == [f"not typed: the form is in a frame on {frame}"]
    flat = json.dumps(steps)
    for hidden in (RIGHT, USER, "one-time", "lang=", "?", "sandbox"):
        assert hidden not in flat, hidden
    assert f"`stealthy login edit newegg --host {top} --host {frame}`" in detail
