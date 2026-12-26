"""The vault types into an Apple-shaped sign-in frame, in a REAL Chrome (item 3).

App Store Connect's sign-in (``appstoreconnect.apple.com/login``) holds no input of its
own: the form is an iframe on ``idmsa.apple.com``, a field that animates a floating
label while it is typed into, reveals the password field only after the username and
a click or Enter, and posts to the top page. The report (2.1.80, twice): with both
hosts allowed the login typed the username and stopped, cause ``typing_failed``, "the
username field did not take all of the typed text".

The fixture is that shape, served by two listeners of one bed (the frame is on another
ORIGIN of the page's host, which is as far as the vault's loopback allowance goes) and
the login is the real one (``login_flow.run``) with a vault the test makes. Every
credential is made up; nothing leaves this machine.

``?v=`` picks what the frame's field does while it is typed into:

* ``plain``     the markup alone;
* ``animate``   the label and the field move on every key (a transition, a transform);
* ``rerender``  the page redraws the field on its FIRST input (a new element with the
  same id and the value copied) and gives it the focus back, as a view framework does:
  the login refuses it on purpose (a replaced field is not one it judged);
* ``lag``       the page rewrites the value from its own model 120 ms after each key;
* ``mask``      the page re-groups a phone-number-looking value as it is typed (a
  masked field), so what the field holds is not as many characters as were typed.
"""

from __future__ import annotations

import http.server
import secrets
import threading
import urllib.parse

import pytest

import test_login_flow as flow
from stealth_chrome_devtools_mcp.embedded import login_cause, login_flow
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from vault_helpers import password_entry, unlocked_vault

pytestmark = flow.pytestmark
vault, _warmup = flow.vault, flow._warmup
_browser, _run = flow._browser, flow._run

USER = "fake.user.zz@example.test"
PHONE, MASKED = "5195550123", "519 555 012 3"

FRAME = """<!doctype html><html><head><style>
label{{display:block;transition:transform .25s,font-size .25s}}
.entered label{{transform:translateY(-8px);font-size:11px}}
input{{transition:transform .25s}} .nudge{{transform:translateX(2px)}}
</style></head><body><div id=app class=signin>
<label for=account_name_text_field>Apple Account</label>
<input id=account_name_text_field type=text autocomplete="username webauthn"
 autocapitalize=off autocorrect=off spellcheck=false required>
<input id=password_text_field type=password autocomplete=current-password
 tabindex=-1 style="display:none">
<button id=sign-in disabled>Continue</button></div><script>
const V = new URLSearchParams(location.search).get('v') || 'plain';
let model = '';
let user = document.getElementById('account_name_text_field');
const pass = document.getElementById('password_text_field');
const btn = document.getElementById('sign-in');
let first = true;
function wire(el) {{
  el.addEventListener('input', () => {{
    document.getElementById('app').classList.add('entered');
    btn.disabled = !el.value;
    if (V === 'animate') el.classList.toggle('nudge');
    if (V === 'rerender' && first) {{
      first = false;
      const fresh = el.cloneNode(false);
      fresh.value = el.value;
      el.replaceWith(fresh);
      user = fresh;
      wire(fresh);
      fresh.focus();
      fresh.setSelectionRange(fresh.value.length, fresh.value.length);
    }}
    if (V === 'mask') {{
      const digits = el.value.replace(/\\D/g, '');
      if (digits && digits.length === el.value.replace(/[\\s()+-]/g, '').length)
        el.value = digits.replace(/(\\d{{3}})(?=\\d)/g, '$1 ');
    }}
    if (V === 'lag') {{
      model = user.value;
      const snapshot = model;
      setTimeout(() => {{ if (user.value !== snapshot && user.value.length <= snapshot.length) user.value = snapshot; }}, 120);
    }}
  }});
  el.addEventListener('keydown', (e) => {{ if (e.key === 'Enter') next(); }});
}}
function next() {{
  if (pass.style.display === 'none') {{
    setTimeout(() => {{ pass.style.display = 'block'; pass.tabIndex = 0; pass.focus(); }}, 300);
  }}
}}
btn.addEventListener('click', next);
pass.addEventListener('keydown', (e) => {{
  if (e.key !== 'Enter') return;
  const f = document.createElement('form');
  f.method = 'post'; f.action = '{main}/login'; f.target = '_top';
  for (const [k, v] of [['username', user.value], ['password', pass.value]]) {{
    const i = document.createElement('input'); i.type = 'hidden'; i.name = k; i.value = v; f.appendChild(i);
  }}
  document.body.appendChild(f); f.submit();
}});
wire(user);
</script></body></html>"""

TOP = (
    "<!doctype html><html><head><title>Sign in</title></head><body>"
    '<iframe src="{other}/signin?v={v}" width=520 height=380></iframe></body></html>'
)


class Bed:
    def __init__(self, variant: str, password: str) -> None:
        self.variant = variant
        self.password = password
        self.posts: list[dict[str, str]] = []
        self.sessions: set[str] = set()
        self.main = self.other = None

    def url(self, path: str, other: bool = False) -> str:
        server = self.other if other else self.main
        return f"http://127.0.0.1:{server.server_port}{path}"

    def start(self) -> None:
        handler = _handler(self)
        self.main = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        for server in (self.main, self.other):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        for server in (self.main, self.other):
            server.shutdown()
            server.server_close()


def _handler(bed: Bed):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, code, body="", headers=()):
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body.encode())

        def _signed_in(self):
            cookie = self.headers.get("Cookie", "")
            return any(f"sid={sid}" in cookie for sid in bed.sessions)

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/signin":
                return self._send(200, FRAME.format(main=bed.url("")))
            if path == "/home":
                if not self._signed_in():
                    return self._send(302, "", [("Location", "/login")])
                return self._send(200, 'HOME-SIGNED-IN <a href="/signout">Sign out</a>')
            if path == "/whoami":
                return self._send(
                    200, "SIGNED-IN" if self._signed_in() else "SIGNED-OUT"
                )
            if self._signed_in():
                return self._send(
                    200,
                    '<a href="/home">Your account</a> <a href="/signout">Sign out</a>',
                )
            return self._send(
                200, TOP.format(other=bed.url("", other=True), v=bed.variant)
            )

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            fields = dict(
                urllib.parse.parse_qsl(
                    self.rfile.read(length).decode(), keep_blank_values=True
                )
            )
            bed.posts.append(fields)
            if fields.get("password") == bed.password and fields.get("username") in (
                USER,
                MASKED,
            ):
                sid = secrets.token_hex(8)
                bed.sessions.add(sid)
                return self._send(
                    302,
                    "",
                    [("Location", "/home"), ("Set-Cookie", f"sid={sid}; Path=/")],
                )
            return self._send(403, "refused")

        def log_message(self, *args):
            return

    return Handler


@pytest.fixture
def bed(request):
    made = Bed(request.param, flow.RIGHT)
    made.start()
    yield made
    made.stop()


def _entry(bed):
    return password_entry(
        site="127.0.0.1",
        login_url=bed.url("/login"),
        hosts=["127.0.0.1"],
        username=USER,
        password=flow.RIGHT,
    )


@pytest.mark.parametrize("bed", ["plain", "animate", "lag"], indirect=True)
async def test_the_vault_types_into_an_apple_shaped_frame(bed, tmp_path):
    unlocked_vault({"work": _entry(bed)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["outcome"] == "logged_in", result
    assert bed.posts == [{"username": USER, "password": flow.RIGHT}]
    assert login_flow.KEY_DELAY_S > 0


async def test_a_masked_username_is_accepted_when_every_character_is_there(tmp_path):
    """The page re-groups a phone number as it is typed, so the field holds more
    characters than were typed; the login compares letters and digits, and submits the
    username as the page shows it, as a person's typing would."""
    bed = Bed("mask", flow.RIGHT)
    bed.start()
    try:
        unlocked_vault({"work": _entry(bed) | {"username": PHONE}})
        async with _browser(tmp_path) as iid:
            result = await _run(iid)
        assert result["outcome"] == "logged_in", result
        assert bed.posts == [{"username": MASKED, "password": flow.RIGHT}]
    finally:
        bed.stop()


async def test_a_masked_field_that_lost_a_digit_is_still_refused(tmp_path, monkeypatch):
    """A dropped key is not a formatting: with a digit missing the login submits
    nothing and ends ``typing_failed``."""
    bed = Bed("mask", flow.RIGHT)
    bed.start()
    real = login_flow.login_frames.holds_typed

    async def short(tab, field, text, kind="password"):
        await field.apply("(e) => { e.value = e.value.slice(0, -1); }")
        return await real(tab, field, text, kind)

    monkeypatch.setattr(login_flow.login_frames, "holds_typed", short)
    try:
        unlocked_vault({"work": _entry(bed) | {"username": PHONE}})
        async with _browser(tmp_path) as iid:
            result = await _run(iid)
        assert result["outcome"] == "needs_user", result
        assert result["cause"] == "typing_failed", result
        assert bed.posts == []
    finally:
        bed.stop()


async def test_a_field_the_page_redraws_is_refused_and_nothing_is_submitted(tmp_path):
    """The field the gate judged is gone after the first key: the typing stops, with the
    cause ``form_unreadable`` (by design, not the reported ``typing_failed``)."""
    bed = Bed("rerender", flow.RIGHT)
    bed.start()
    try:
        unlocked_vault({"work": _entry(bed)})
        async with _browser(tmp_path) as iid:
            with pytest.raises(ToolError) as caught:
                await _run(iid)
        assert login_cause.of("refused", str(caught.value)) == "form_unreadable"
        assert bed.posts == []
    finally:
        bed.stop()
