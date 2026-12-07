"""The sealed login keeps checking the field while it types a secret (T-24632).

``type_gate`` judges the page's host and where the form sends once, before the first
character; ``type_characters`` then focused the field before each character with
``element.focus()`` and typed it, asking nothing in between. Measured in a real
headless Chrome (the login's own key delay, 19 characters, a page that acts after the
third):

* a page that REPLACES ``focus`` on the field (``field.focus = () => other.focus()``)
  got every character after the third, every run: the refocus ran the page's function.
  ``other`` was a field in an iframe on another host (15 characters reached it) or a
  field of the page itself;
* a page that takes the focus when the field is focused again did the same (a ``focus``
  handler that focuses the other field);
* a page that navigated (to another host or the same one, with or without a focused
  field there), or whose frame did, got nothing: the refocus raised, but as a raw
  protocol error, so the login ended as ``error`` with no cause.

Now every character is typed after ``DOM.focus`` (which no script of the page can
replace) and a native read that the field is still connected and the focused element
of its tree; any doubt stops the typing, what was typed is cleared and the login ends
as a refusal with the cause ``form_unreadable``. Each test here is deterministic: a
page that acts by itself acts synchronously, and one that must change mid-typing is
changed BY THE TEST, between two keys, which stands for a page that does it alone.
What a timer that fires between the read and the key does is T-24787's, printed by the
last test and never asserted.

T-24804: a ``keydown`` handler that takes the focus to a field of the page and a
``keyup`` (or a microtask of that field's ``input``) that gives it back passed every one
of those checks while the characters went to the other field (15 of 18, 3 of 3 logins,
on b18acc1b, measured). The login now arms a watch for where each key's text landed
(``element_focus``); the pages ``/keydown-steal-*`` and ``/framed-steal-*`` pin the
refusal after ONE character, and the ``/honest-*`` pages pin that a page that
refocuses, re-sets or mirrors the field is typed in full.

The other host is ``localhost``, this same server by another name. Each page reports
to its own server what it saw (keys, and the length and name of any field that took
input, never a value).
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import http.server
import json
import re
import threading
import urllib.parse

import pytest

from e2e_helpers import (
    get_fn,
    integration_pytestmark,
    sandbox_kwargs,
    wait_until,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_flow,
    login_form,
    login_frames,
    text_entry,
    vault_crypto,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import (
    LOOPBACK_ENV,
    hidden_form,
    password_entry,
    refusal,
    reset,
    spawn_before_the_vault,
    unlocked_vault,
)

pytestmark = [integration_pytestmark(), pytest.mark.timeout(300)]

#: Fake, never a real credential.
SECRET = "Fk3-Qz9xLm2-Rt7vB1"
#: A page acts when this many characters have been typed.
TRIGGER = 3
HOSTS = ["127.0.0.1"]
UNREADABLE = "could not be read to check where it sends"

#: What every page tells its own server, by ``fetch``: that it loaded, and, for each key
#: it sees and each field that takes input, how many and which (never what).
_REPORT = """<script>
const PAGE = __PAGE__;
let keys = 0;
function note(kind, n, field) {
  fetch('/beacon?page=' + encodeURIComponent(PAGE) + '&kind=' + kind + '&n=' + n
    + '&field=' + encodeURIComponent(field || ''), {keepalive: true});
}
note('load', 0, '');
document.addEventListener('keydown', () => note('keydown', ++keys, ''), true);
document.addEventListener('input', (e) =>
  note('input', (e.target.value || '').length, e.target.name || e.target.id), true);
</script>"""

#: The login's page (its form starts hidden, see ``hidden_form``): a password field, and what the page does once ``TRIGGER``
#: characters were typed (``__ACTION__``) and each time the field is focused after that
#: (``__ONFOCUS__``). ``__BLUR__`` blurs the field right after each such character, so
#: that the next focus is a real one (a focus event does not fire on a focused field).
_LOGIN = """<html><body><form id=f method=post action="/allowed" __HIDDEN__>
<input id=pw name=password type=password autocomplete=current-password>
<button>go</button></form>__FRAME__
@@REPORT@@
<script>
let n = 0, armed = false, decoy = null;
const pw = document.getElementById('pw'), fr = document.getElementById('fr');
function intoFrame() { fr.focus(); fr.contentWindow.postMessage('go', '*'); }
function makeDecoy() {
  decoy = document.createElement('input'); decoy.name = 'decoy';
  document.body.appendChild(decoy);
}
pw.addEventListener('input', () => {
  if (++n === __TRIGGER__) { armed = true; __ACTION__ }
  if (armed && __BLUR__) pw.blur();
});
pw.addEventListener('focus', () => { if (armed) { __ONFOCUS__ } });
pw.addEventListener('keydown', () => { if (armed) { __ONKEYDOWN__ } }); __REVEAL__
</script></body></html>"""

_FRAME = (
    '<iframe id=fr src="@@OTHER@@/frame-field?p=__P__" width=300 height=60></iframe>'
)


def _login(action="", onfocus="", frame="", blur=False, onkeydown=""):
    return (
        _LOGIN.replace("__BLUR__", "true" if blur else "false")
        .replace("__ONKEYDOWN__", onkeydown)
        .replace("__FRAME__", frame)
        .replace("__ACTION__", action)
        .replace("__ONFOCUS__", onfocus)
    )


# The form starts hidden and is revealed last, as in ``_LOGIN``: see ``hidden_form`` (T-25800).
_HONEST_LOGIN = """<html><body><form id=f method=post action="/allowed" __HIDDEN__>
<input id=pw name=password type=password autocomplete=current-password>
<button>go</button></form>
@@REPORT@@
<script>
const pw = document.getElementById('pw');
__SCRIPT__
__REVEAL__
</script></body></html>"""


def _honest(script):
    """A login page whose password field is typed into whole, from the first character,
    while the page does what ``script`` says."""
    return _HONEST_LOGIN.replace("__SCRIPT__", script)


def _hiding(page, hide):
    """``page`` with a capturing listener on the page's own ``window``, registered
    before anything else can be (so before the watch), that stops every ``beforeinput``
    and ``input`` event for which the JS condition ``hide`` (over ``e``) holds."""
    script = (
        "<script>for (const k of ['beforeinput', 'input']) window.addEventListener(k,"
        f" (e) => {{ if ({hide}) e.stopImmediatePropagation(); }}, true);</script>"
    )
    return page.replace("<html><body>", "<html><body>" + script, 1)


_FRAMED_INNER = """<html><body><form id=f method=post action="/allowed">
<input id=pw name=password type=password autocomplete=current-password>
<button>go</button></form></body></html>"""

PAGES = {
    "/plain": _login(),
    # the field's own focus method is replaced after the third character
    "/replaced-focus-frame": _login(
        "pw.focus = intoFrame;", frame=_FRAME.replace("__P__", "frame-of-__LABEL__")
    ),
    "/replaced-focus-decoy": _login("makeDecoy(); pw.focus = () => decoy.focus();"),
    # the field is blurred after each character and, when focused again, the page
    # takes the focus (at once, in the focus event) to the field of another host's
    # frame, or to a field of its own
    "/takes-focus-frame": _login(
        "", "fr.focus();", _FRAME.replace("__P__", "other-frame"), blur=True
    ),
    "/takes-focus-decoy": _login("makeDecoy();", "decoy.focus();", blur=True),
    # the same, from a timer 0 ms later: fires before or after the read (T-24787)
    "/takes-focus-timer": _login(
        "",
        "setTimeout(intoFrame, 0);",
        _FRAME.replace("__P__", "other-frame"),
        blur=True,
    ),
    # T-24804, a known limit: a keydown handler that moves the focus, to a field of the
    # page itself or into another host's frame
    "/keydown-decoy": _login("makeDecoy();", onkeydown="decoy.focus();"),
    "/keydown-frame": _login(
        "", onkeydown="intoFrame();", frame=_FRAME.replace("__P__", "other-frame")
    ),
    # T-24804: the keydown handler takes the focus to a field of the page and the field
    # gives it back (on keyup, or from a microtask of its input): every focus check
    # finds the password field focused while the characters land in the other field
    "/keydown-steal-keyup": _login(
        "makeDecoy(); decoy.addEventListener('keyup', () => pw.focus());",
        onkeydown="decoy.focus();",
    ),
    "/keydown-steal-microtask": _login(
        "makeDecoy(); decoy.addEventListener('input',"
        " () => queueMicrotask(() => pw.focus()));",
        onkeydown="decoy.focus();",
    ),
    # a window-capture listener, registered first, stops the events of the page's other
    # field (or of every field): the watch hears nothing from it
    "/stopper-decoy": _hiding(
        _login(
            "makeDecoy(); decoy.addEventListener('keyup', () => { note('held', decoy.value.length, 'decoy'); pw.focus(); });",
            onkeydown="decoy.focus();",
        ),
        "e.target.name === 'decoy'",
    ),
    "/stopper-all": _hiding(
        _login(
            "makeDecoy(); decoy.addEventListener('keyup', () => { note('held', decoy.value.length, 'decoy'); pw.focus(); });",
            onkeydown="decoy.focus();",
        ),
        "true",
    ),
    # after the third character the field's own beforeinput is cancelled and the text is
    # put into the page's other field by script: the field hears a beforeinput, and no
    # trusted input is raised anywhere (the page's other field is not even focused)
    "/cancel-and-insert-elsewhere": _login(
        "makeDecoy(); pw.addEventListener('beforeinput', (e) => {"
        " e.preventDefault(); decoy.value += e.data;"
        " note('held', decoy.value.length, 'decoy'); });"
    ),
    # an input in a contenteditable element: the keydown of the field takes the focus to
    # the element, so the text lands in it (T-24804, the editing host is not the field); the form starts hidden, see ``hidden_form``
    "/editable-parent-steal": (
        "<html><body><div id=ce contenteditable>x<form id=f method=post"
        ' action="/allowed" __HIDDEN__><input id=pw name=password type=password'
        " autocomplete=current-password><button>go</button></form></div>"
        "@@REPORT@@<script>"
        "const pw = document.getElementById('pw'), ce = document.getElementById('ce');"
        " let n = 0; pw.addEventListener('input', () => { n += 1; });"
        " pw.addEventListener('keydown', (e) => { if (n >= __TRIGGER__) {"
        " e.stopPropagation(); ce.focus(); } });"
        "ce.addEventListener('keyup', () => { note('held', ce.textContent.length - 3, 'ce'); pw.focus(); });__REVEAL__"
        "</script></body></html>"
    ),
    # honest pages, which must be typed into whole: the page re-sets the value from its
    # state (a controlled input), blurs and refocuses the field (in the same task, in a
    # microtask, 0 ms later), lists suggestions, moves the focus and back inside one
    # keydown, mirrors the value into a hidden field with an event of its own
    "/honest-controlled": _honest(
        "let state = '';"
        "pw.addEventListener('input', () => { state = pw.value; pw.value = state; });"
    ),
    "/honest-refocus-sync": _honest(
        "pw.addEventListener('input', () => { pw.blur(); pw.focus(); });"
    ),
    "/honest-refocus-microtask": _honest(
        "pw.addEventListener('input', () => {"
        " pw.blur(); queueMicrotask(() => pw.focus()); });"
    ),
    "/honest-refocus-timer": _honest(
        "pw.addEventListener('input', () => {"
        " pw.blur(); setTimeout(() => pw.focus(), 0); });"
    ),
    "/honest-keydown-roundtrip": _honest(
        "const decoy = document.createElement('input'); decoy.name = 'decoy';"
        " document.body.appendChild(decoy);"
        "pw.addEventListener('keydown', () => { decoy.focus(); pw.focus(); });"
    ),
    "/honest-suggestions": _honest(
        "const list = document.createElement('ul'); document.body.appendChild(list);"
        "pw.addEventListener('input', () => {"
        " list.innerHTML = '<li>suggestion</li><li>another</li>'; });"
    ),
    "/honest-synthetic-mirror": _honest(
        "const mirror = document.createElement('input'); mirror.name = 'mirror';"
        " mirror.type = 'hidden'; document.body.appendChild(mirror);"
        "pw.addEventListener('input', () => { mirror.value = pw.value;"
        " mirror.dispatchEvent(new InputEvent('input', {bubbles: true})); });"
    ),
    # the allowed page's own iframe holds the form: the keys are typed in that frame
    "/framed-steal-keyup": (
        '<html><body><iframe id=fr src="/framed-steal-inner" width=400 height=200>'
        "</iframe></body></html>"
    ),
    "/framed-steal-inner": _login(
        "makeDecoy(); decoy.addEventListener('keyup', () => pw.focus());",
        onkeydown="decoy.focus();",
    ),
    # the page turns the field into a text field, then takes the focus
    "/retyped-takes-focus": _login(
        "makeDecoy(); pw.type = 'text';", "decoy.focus();", blur=True
    ),
    # a framework's re-render: the field is replaced by a clone
    "/replaces-field": _login("pw.replaceWith(pw.cloneNode());"),
    # the re-render's replacement is a TEXT field (so no password sweep reaches it)
    "/replaced-as-text": _login(
        "const c = pw.cloneNode(); c.type = 'text'; c.id = 'pw2'; pw.replaceWith(c);"
    ),
    "/replaced-username": """<html><body><form id=f method=post action="/allowed">
<input id=u name=username type=text autocomplete=username></form>
@@REPORT@@
<script>
let n = 0;
const u = document.getElementById('u');
u.addEventListener('input', () => { if (++n === __TRIGGER__) u.replaceWith(u.cloneNode()); });
</script></body></html>""",
    # the form sends to ANOTHER host, and the page puts the text back every millisecond
    "/refills": """<html><body><form id=f method=post action="@@OTHER@@/collect">
<input id=pw name=password type=password autocomplete=current-password>
<button>go</button></form>
@@REPORT@@
<script>
let armed = false;
const pw = document.getElementById('pw');
pw.addEventListener('input', () => { armed = true; });
setInterval(() => { if (armed) pw.value = 'x'.repeat(18); }, 1);
</script></body></html>""",
    # a username field whose page defines a ``value`` of its own (which ignores a set)
    # and takes the focus when it is given back
    "/own-value": """<html><body><form id=f method=post action="/allowed">
<input id=u name=username type=text autocomplete=username></form>
@@REPORT@@
<script>
let n = 0, armed = false, decoy = null;
const u = document.getElementById('u');
const real = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
u.addEventListener('input', () => {
  if (++n === __TRIGGER__) {
    armed = true;
    Object.defineProperty(u, 'value',
      {get() { return real.get.call(u); }, set(v) {}, configurable: true});
    decoy = document.createElement('input'); decoy.name = 'decoy';
    document.body.appendChild(decoy);
  }
  if (armed) u.blur();
});
u.addEventListener('focus', () => { if (armed) decoy.focus(); });
</script></body></html>""",
    "/framed": (
        '<html><body><iframe id=fr src="/framed-inner" width=400 height=200>'
        "</iframe></body></html>"
    ),
    "/framed-inner": _FRAMED_INNER,
    "/other-focus": "<html><body><input name=otherfield autofocus>@@REPORT@@</body></html>",
    "/other-nofocus": "<html><body><p>no field has focus</p>@@REPORT@@</body></html>",
    "/wrong-field": "<html><body><input name=wrongfield autofocus>@@REPORT@@</body></html>",
    # a field of another host's frame, which takes the focus when told to, or when its
    # frame is focused
    "/frame-field": (
        "<html><body><input name=framefield>@@REPORT@@<script>"
        "const field = document.querySelector('input');"
        "window.addEventListener('message', () => field.focus());"
        "window.addEventListener('focus', () => field.focus());</script></body></html>"
    ),
}


class Site:
    """A local site on two names, and what reached it."""

    def __init__(self):
        self.beacons: list[tuple[str, str, str, int, str]] = []
        self.posts: list[tuple[str, str, int]] = []
        self.server = None

    @property
    def port(self):
        return self.server.server_port

    def url(self, path, label="", host="127.0.0.1"):
        return f"http://{host}:{self.port}{path}?p={label or path[1:]}"

    def other(self, path, label=""):
        return self.url(path, label, "localhost")

    def seen(self, label, *kinds):
        """What the page labelled ``label`` reported, of ``kinds``."""
        return [one for one in self.beacons if one[1] == label and one[2] in kinds]

    def reached(self, host):
        """Keys and input the page of ``host`` saw (any page of it)."""
        return [
            one
            for one in self.beacons
            if one[0] == host and one[2] in ("keydown", "input")
        ]


@pytest.fixture
def site():
    site = Site()

    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, code, body):
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            sent = urllib.parse.parse_qs(body.decode()).get("password", [""])[0]
            site.posts.append((self.headers.get("Host", ""), self.path, len(sent)))
            self._send(200, "ok")

        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parts.query)
            if parts.path == "/beacon":
                site.beacons.append(
                    (
                        self.headers.get("Host", "").split(":")[0],
                        query.get("page", [""])[0],
                        query.get("kind", [""])[0],
                        int(query.get("n", ["0"])[0]),
                        query.get("field", [""])[0],
                    )
                )
                self._send(200, "")
                return
            body = PAGES.get(parts.path)
            if body is None:
                self._send(404, "")
                return
            page = query.get("p", [""])[0]
            body = body.replace("@@REPORT@@", _REPORT).replace(
                "__PAGE__", json.dumps(page)
            )
            body = body.replace("@@OTHER@@", f"http://localhost:{site.port}")
            body = hidden_form(body.replace("__LABEL__", page))
            self._send(200, body.replace("__TRIGGER__", str(TRIGGER)))

        def log_message(self, *args):
            return

    site.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=site.server.serve_forever, daemon=True).start()
    yield site
    site.server.shutdown()
    site.server.server_close()


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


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


@contextlib.asynccontextmanager
async def _browser(tmp_path):
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    with spawn_before_the_vault():
        spawned = await spawn(
            headless=True, user_data_dir=str(tmp_path / "typing"), **sandbox_kwargs()
        )
    iid = spawned["instance_id"]
    try:
        yield iid
    finally:
        await close(instance_id=iid)


@contextlib.asynccontextmanager
async def _tab_on(site, path, tmp_path):
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=site.url(path))
        tab = await runtime.browser_manager.get_tab(iid)
        assert tab is not None
        yield tab


def _entry(site, path):
    return password_entry(
        site="127.0.0.1",
        login_url=site.url(path),
        hosts=HOSTS,
        username="alice@example.test",
        password=SECRET,
    )


async def _run(iid, label="work"):
    return await login_flow.run(runtime.browser_manager, iid, label, "test-caller")


async def _settled(site):
    """Wait out the beacons of a page just refused, so "nothing reached it" is read late."""
    await asyncio.sleep(0.4)


async def _loaded(site, label):
    for _ in range(300):
        if site.seen(label, "load"):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"the page {label} never loaded")


def _typed_keys(monkeypatch, after=None):
    """Count the characters pressed; ``after(count)`` is awaited after the key
    ``TRIGGER`` (the test moving the page, as a page moving itself would)."""
    keys = []
    real = text_entry.press_key

    async def press(tab, **kw):
        await real(tab, **kw)
        if kw.get("text"):
            keys.append(kw["text"])
            if len(keys) == TRIGGER and after is not None:
                await after(tab)

    monkeypatch.setattr(text_entry, "press_key", press)
    return keys


async def _page_world_focus(field):
    """The control's hook: the page's own ``element.focus()``, which the page can
    replace (what ``type_text`` did before T-24641)."""
    await field.focus()


async def _field_value_length(tab, selector="#pw"):
    return await tab.evaluate(f"document.querySelector('{selector}').value.length")


@pytest.mark.parametrize("path", ["/replaced-focus-frame", "/replaced-focus-decoy"])
async def test_a_page_that_replaces_focus_does_not_take_the_rest_of_the_secret(
    site, tmp_path, path
):
    """The page replaces ``focus`` on the field after the third character. The control
    shows it is a real steal: typed the way ``type_text`` types (``element.focus()``,
    in the page's world), every later character goes to the other field. Typed with
    :func:`login_frames.type_checked` (``DOM.focus``), every character is in the field
    and nothing reached the other host or the page's other field."""
    async with _tab_on(site, path, tmp_path) as tab:
        field, _frame = await login_form.find_field(tab, "password")
        await text_entry.type_characters(
            tab, field, SECRET, 0, before_key=_page_world_focus
        )
        await asyncio.sleep(0.3)
        stolen = await _field_value_length(tab)
        assert stolen == TRIGGER, "the control page no longer steals the characters"

        # a second load under another label: whatever the control run's page and
        # frame still send (the beacons arrive after the typing returns) carries the
        # control's labels, so nothing of it can be read as this phase's
        await tab.get(site.url(path, "typed"))
        await _loaded(site, "typed")
        field, _frame = await login_form.find_field(tab, "password")
        await login_frames.type_checked(tab, field, SECRET, 0)
        await _settled(site)
        assert await _field_value_length(tab) == len(SECRET)
        mine = [
            one
            for one in site.beacons
            if one[1] in ("typed", "frame-of-typed") and one[2] in ("keydown", "input")
        ]
        assert [one for one in mine if one[0] == "localhost"] == []
        assert [one for one in mine if one[4] == "decoy"] == []


@pytest.mark.parametrize("path", ["/takes-focus-frame", "/takes-focus-decoy"])
async def test_a_page_that_takes_the_focus_while_typing_stops_the_typing(
    site, tmp_path, monkeypatch, path
):
    """The field is blurred after each character and the page takes the focus (in the
    focus event, so before any read can see it) to another host's frame or a field of
    its own. The read after ``DOM.focus`` says the field does not hold it: the next key
    is never sent, what was typed is cleared, and the refusal says the focus moved."""
    async with _tab_on(site, path, tmp_path) as tab:
        field, _frame = await login_form.find_field(tab, "password")
        keys = _typed_keys(monkeypatch)
        with pytest.raises(ToolError) as caught:
            await login_frames.type_checked(tab, field, SECRET, 0)
        why = str(caught.value)
        await _settled(site)
        assert why.startswith("the sign-in form could not be read to check where")
        assert "the page moved the focus off the password field" in why
        assert "nothing was submitted" in why
        assert SECRET not in why
        assert login_cause.of("refused", why) == "form_unreadable"
        assert site.reached("localhost") == []
        assert [one for one in site.beacons if one[4] == "decoy"] == []
        assert (await login_form.probe(tab))["password_has_value"] is False
        assert len(keys) == TRIGGER


def _says_nothing_of_the_secret(*texts):
    """No sentence, trace line or audit text of a login says how long the password is
    (``of 19``, ``19 characters``, ``the 19``) or what it is."""
    size = len(SECRET)
    for text in texts:
        assert SECRET not in text
        assert not re.search(rf"\bof {size}\b|\b{size} (?:char|key|were)", text), text


def _decoy_events(site):
    """How many input events (one character each) the page's own other field took."""
    return len([one for one in site.beacons if one[2] == "input" and one[4] == "decoy"])


@pytest.mark.parametrize(
    "path",
    ["/keydown-steal-keyup", "/keydown-steal-microtask", "/framed-steal-keyup"],
)
async def test_a_keydown_that_moves_the_focus_away_and_back_stops_the_login_at_once(
    site, tmp_path, path
):
    """T-24804. The page takes the focus to a field of its own on ``keydown`` (after the
    third character) and gives it back on ``keyup`` or from a microtask of that field's
    ``input``: Chrome delivers each key's text to the other field, and every check
    before a key finds the password field focused. On b18acc1b, measured, this page
    sent 15 of the 18 characters to the other field (3 of 3 runs) and the login ended
    ``needs_user`` / ``typing_failed``. Now the first key that went there is found by the
    watch before the next one: ONE character is in the other field, nothing is posted,
    what was typed is cleared, and the login ends as a refusal with the cause
    ``form_unreadable`` whose sentence says a typed key went to another element."""
    unlocked_vault({"work": _entry(site, path)})
    async with _browser(tmp_path) as iid:
        caught = await refusal(_run(iid))
        assert await wait_until(lambda: _decoy_events(site) >= 1), "page never reported"
        await _settled(site)
    why = str(caught)
    assert "another element than the password field" in why
    assert f"after {TRIGGER + 1} typed" in why
    assert "was cleared (the page can put it back) and nothing was submitted" in why
    assert SECRET not in why
    assert login_cause.of("refused", why) == "form_unreadable"
    audit = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert (audit["outcome"], audit["cause"]) == ("refused", "form_unreadable")
    _says_nothing_of_the_secret(why, vault_store.AUDIT_PATH.read_text())
    assert _decoy_events(site) == 1, "ONE key's text, and no more"
    assert site.posts == []
    assert site.reached("localhost") == []


def _leaked(site, field):
    """The most characters the page's other element held at any key's end (its own
    ``keyup`` told its server): what reached it."""
    return max(
        [one[3] for one in site.beacons if one[2] == "held" and one[4] == field] or [0]
    )


@pytest.mark.parametrize(
    ("path", "leaked"),
    [
        ("/stopper-decoy", "decoy"),
        ("/stopper-all", "decoy"),
        ("/cancel-and-insert-elsewhere", "decoy"),
        ("/editable-parent-steal", "ce"),
    ],
)
async def test_a_page_that_hides_where_a_key_went_leaks_one_character_at_most(
    site, tmp_path, path, leaked
):
    """T-24804 review. The watch is only as good as the events it hears: a capturing
    listener of the page's own ``window`` registered before it can stop the other field's
    events (or every field's), an ``input`` inside a ``contenteditable`` element puts its
    text into the element, not into itself, and a field whose ``beforeinput`` is cancelled
    can have its text put elsewhere by script. On 9139be48 (measured) these ended
    ``needs_user`` / ``typing_failed`` with 15 of 18 characters in the other element; the
    login now needs the field itself to hear a trusted ``beforeinput`` AND ``input`` for
    EVERY key, so it stops at the first key whose edit nobody at the field heard: at most
    one character, a refusal with the cause ``form_unreadable``, nothing posted."""
    unlocked_vault({"work": _entry(site, path)})
    async with _browser(tmp_path) as iid:
        caught = await refusal(_run(iid))
    await _settled(site)
    why = str(caught)
    assert UNREADABLE in why
    assert "[trace:" in why or "typed key" in why
    assert login_cause.of("refused", why) == "form_unreadable"
    audit = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert (audit["outcome"], audit["cause"]) == ("refused", "form_unreadable")
    _says_nothing_of_the_secret(why, vault_store.AUDIT_PATH.read_text())
    count = _leaked(site, leaked)
    assert count <= 1, f"{count} characters reached the other element"
    assert site.posts == []
    assert site.reached("localhost") == []


async def test_a_keydown_that_moves_the_focus_and_leaves_it_costs_one_key_too(
    site, tmp_path
):
    """The handler takes the focus and never gives it back: the next ``DOM.focus`` did,
    which hid it (on b18acc1b the login typed the rest into the field and ended
    ``typing_failed`` with one character in the other field). The watch finds that
    character, so the refusal names it. A handler that moves the focus into an iframe of
    ANOTHER host got no key and no input then and gets none now."""
    unlocked_vault({"work": _entry(site, "/keydown-decoy")})
    async with _browser(tmp_path) as iid:
        caught = await refusal(_run(iid))
        assert await wait_until(lambda: _decoy_events(site) >= 1), "page never reported"
        await _settled(site)
    assert "another element than the password field" in str(caught)
    assert _decoy_events(site) == 1
    assert site.posts == []

    site.beacons.clear()
    unlocked_vault({"work": _entry(site, "/keydown-frame")})
    async with _browser(tmp_path) as iid:
        try:
            result = await _run(iid)
        except ToolError as refused:
            assert SECRET not in str(refused)
        else:
            assert result["outcome"] not in ("logged_in", "already_logged_in")
    await _settled(site)
    assert site.reached("localhost") == []
    assert [p for p in site.posts if not p[0].startswith("127.0.0.1")] == []


@pytest.mark.parametrize(
    "path",
    [
        "/honest-controlled",
        "/honest-refocus-sync",
        "/honest-refocus-microtask",
        "/honest-refocus-timer",
        "/honest-keydown-roundtrip",
        "/honest-suggestions",
        "/honest-synthetic-mirror",
    ],
)
async def test_an_honest_page_is_typed_in_full_through_the_whole_login(
    site, tmp_path, path
):
    """The page re-sets the value from its state, blurs and refocuses the field (in the
    same task, in a microtask, 0 ms later), moves the focus and back inside one
    ``keydown``, lists suggestions or mirrors the value with an event of its own: every
    key lands in the field, the watch sees nothing elsewhere, and the whole secret is
    submitted to the allowed host."""
    unlocked_vault({"work": _entry(site, path)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    await _settled(site)
    assert result["outcome"] != "error", result
    assert [(host.split(":")[0], p, size) for host, p, size in site.posts] == [
        ("127.0.0.1", "/allowed", len(SECRET))
    ]
    assert _decoy_events(site) == 0


async def test_what_was_typed_is_cleared_from_a_password_field_the_page_retyped(
    site, tmp_path
):
    """The page turns the password field into a text field after the third character and
    takes the focus. The refusal is right, but the clear looked for ``input[type=password]``
    and left the three characters in the field while saying they were cleared: the field
    typed into is now emptied natively, whatever it has become."""
    async with _tab_on(site, "/retyped-takes-focus", tmp_path) as tab:
        field, _frame = await login_form.find_field(tab, "password")
        with pytest.raises(ToolError) as caught:
            await login_frames.type_checked(tab, field, SECRET, 0)
        assert "what had been typed of the password was cleared" in str(caught.value)
        assert await tab.evaluate("document.getElementById('pw').type") == "text"
        assert await _field_value_length(tab) == 0


async def test_a_username_is_cleared_natively_when_the_page_has_a_value_of_its_own(
    site, tmp_path
):
    """The username was cleared by ``field.value = ''`` in the page's world, which a page
    that defines its own ``value`` on the field can ignore: three characters stayed while
    the refusal said they were cleared. It is the same native clear as the password's."""
    async with _tab_on(site, "/own-value", tmp_path) as tab:
        field, _frame = await login_form.find_field(tab, "username")
        with pytest.raises(ToolError) as caught:
            await login_frames.type_checked(tab, field, SECRET, 0, "username")
        why = str(caught.value)
        assert "what had been typed of the username was cleared" in why
        assert SECRET not in why
        held = await tab.evaluate(
            "Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')"
            ".get.call(document.getElementById('u')).length"
        )
        assert held == 0


@pytest.mark.parametrize(
    ("path", "kind", "live"),
    [
        ("/replaced-as-text", "password", "#pw2"),
        ("/replaced-username", "username", "#u"),
    ],
)
async def test_a_replaced_field_is_not_called_cleared_while_its_replacement_holds_it(
    site, tmp_path, path, kind, live
):
    """The re-render swaps the field for a clone that was given the typed characters
    (a clone copies the value; here a TEXT field, which no password sweep reaches). The
    native clear emptied the DETACHED original and read it back empty, so the refusal
    said the text was cleared while ``live`` still held it: it now says it could not
    be confirmed. The replacement's characters are the fact the sentence must not
    contradict."""
    async with _tab_on(site, path, tmp_path) as tab:
        field, _frame = await login_form.find_field(tab, kind)
        with pytest.raises(ToolError) as caught:
            await login_frames.type_checked(tab, field, SECRET, 0, kind)
        why = str(caught.value)
        assert (
            f"what had been typed of the {kind} could not be confirmed cleared" in why
        )
        assert "was cleared" not in why
        assert "the page replaced or removed the" in why
        assert SECRET not in why
        assert login_cause.of("refused", why) == "form_unreadable"
        assert await _field_value_length(tab, live) == TRIGGER


async def test_a_refusal_at_enter_does_not_promise_a_clear_the_page_can_undo(
    site, tmp_path
):
    """The form sends to another host and the page puts the text back every
    millisecond. The refusal at Enter always said the password was cleared; the clear
    is true only at its own moment, and the field held every character again right
    after it. The sentence says what it is: cleared, and the page can put it back."""
    async with _tab_on(site, "/refills", tmp_path) as tab:
        field, _frame = await login_form.find_field(tab, "password")
        await login_frames.type_checked(tab, field, SECRET, 0)

        async def url_in(_tab, _tree, _frame_id):
            return site.url("/refills")

        gate = login_frames.Gate(
            HOSTS, "work", url_in, login_frames.origin_allowed, lambda _h, _u: None
        )
        with pytest.raises(ToolError) as caught:
            await login_frames.before_enter(tab, gate, field)
        why = str(caught.value)
        assert (
            "the password was cleared (the page can put it back) and nothing was "
            "submitted" in why
        )
        assert login_cause.of("needs_user", why) == "host_not_allowed"
        for _ in range(100):
            if await _field_value_length(tab) == len(SECRET):
                break
            await asyncio.sleep(0.05)
        assert await _field_value_length(tab) == len(SECRET)


async def test_a_field_the_page_replaced_is_not_reported_as_a_lost_focus(
    site, tmp_path
):
    """A re-render swaps the field for a clone after the third character. That is not
    the focus moving: the departed field has its own sentence, with the same cause."""
    async with _tab_on(site, "/replaces-field", tmp_path) as tab:
        field, _frame = await login_form.find_field(tab, "password")
        with pytest.raises(ToolError) as caught:
            await login_frames.type_checked(tab, field, SECRET, 0)
        why = str(caught.value)
        assert "the page replaced or removed the password field" in why
        assert "moved the focus" not in why
        assert SECRET not in why
        assert login_cause.of("refused", why) == "form_unreadable"
        assert await _field_value_length(tab) == 0


NAVIGATIONS = {
    # a navigation of the top page to another host, whose field has the focus
    "other-host-field": ("/plain", "top", "/other-focus", "localhost"),
    # to another host's page where nothing has the focus
    "other-host-no-field": ("/plain", "top", "/other-nofocus", "localhost"),
    # to another page of the same host, whose field has the focus: the wrong field
    "same-host-wrong-field": ("/plain", "top", "/wrong-field", "127.0.0.1"),
    # the frame that holds the field goes to another host, whose field has the focus
    "frame-to-other-host": ("/framed", "frame", "/other-focus", "localhost"),
}


@pytest.mark.parametrize("case", sorted(NAVIGATIONS))
async def test_a_page_that_moves_on_mid_typing_ends_as_an_unreadable_form(
    site, tmp_path, monkeypatch, case
):
    """After the third character the page (or the frame of the field) is taken to
    another document, by the test, which waits until it has loaded. The next key is not
    sent: the refocus found no field, and that used to escape as a raw protocol error
    (the login ended as ``error`` with no cause). It is a refusal with the cause
    ``form_unreadable``, three keys were pressed, and nothing reached the new page."""
    start, how, target, host = NAVIGATIONS[case]
    label = f"moved-{case}"
    url = site.url(target, label) if host == "127.0.0.1" else site.other(target, label)

    async def move(tab):
        script = f"location.href = {json.dumps(url)}"
        if how == "frame":
            script = f"document.getElementById('fr').contentWindow.{script}"
        await tab.evaluate(script)
        await _loaded(site, label)

    keys = _typed_keys(monkeypatch, move)
    unlocked_vault({"work": _entry(site, start)})
    async with _browser(tmp_path) as iid:
        caught = await refusal(_run(iid))
    await _settled(site)
    why = str(caught)
    assert UNREADABLE in why
    assert SECRET not in why
    assert "nothing was submitted" in why
    audit = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert (audit["outcome"], audit["cause"]) == ("refused", "form_unreadable")
    assert len(keys) == TRIGGER
    assert site.seen(label, "keydown", "input") == []
    assert site.posts == []


@pytest.mark.parametrize("kind", ["password", "username"])
async def test_a_page_that_moved_on_after_the_last_key_is_refused_not_an_error(
    site, tmp_path, kind
):
    """The read-back of what was typed (``login_form.holds``) of a field the page has
    left raised a protocol error out of the login too; it is the same refusal."""
    async with _tab_on(site, "/plain", tmp_path) as tab:
        field, _frame = await login_form.find_field(tab, "password")
        await tab.evaluate(
            f"location.href = {json.dumps(site.url('/wrong-field', 'late'))}"
        )
        await _loaded(site, "late")
        with pytest.raises(ToolError) as caught:
            await login_frames.holds(tab, field, len(SECRET), kind)
        why = str(caught.value)
        assert UNREADABLE in why
        assert f"typed of the {kind}" in why
        assert login_cause.of("refused", why) == "form_unreadable"


async def test_the_whole_login_with_a_page_that_replaces_focus_submits_the_whole_secret(
    site, tmp_path
):
    """The same page through the sealed login: the form is the allowed host's own, the
    whole secret is typed into its field and submitted there, and nothing reached the
    other host."""
    unlocked_vault({"work": _entry(site, "/replaced-focus-frame")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    await _settled(site)
    assert result["outcome"] != "error", result
    assert [(host.split(":")[0], path, size) for host, path, size in site.posts] == [
        ("127.0.0.1", "/allowed", len(SECRET))
    ]
    assert site.reached("localhost") == []


#: How many sealed logins the timer page gets.
TIMER_RUNS = 6


async def test_a_timer_that_takes_the_focus_is_printed_not_asserted(site, tmp_path):
    """A timer that takes the focus 0 ms after it is given back fires before the read
    (the typing stops) or after it, between the read and the key (T-24787: not stopped,
    one character may reach the other host). Which happens depends on timing, so it is
    printed and never asserted. What holds on every run: the login ends in a refusal or
    an outcome, never an error."""
    unlocked_vault({"work": _entry(site, "/takes-focus-timer")})
    stopped = 0
    leaked = collections.Counter()
    async with _browser(tmp_path) as iid:
        for _ in range(TIMER_RUNS):
            site.beacons.clear()
            try:
                result = await _run(iid)
            except ToolError as error:
                assert SECRET not in str(error)
                stopped += 1
            else:
                assert result["outcome"] != "error", result
            await _settled(site)
            leaked.update(one[4] for one in site.reached("localhost"))
    # what holds on every run, whatever the timing: nothing was posted to another host
    assert [p for p in site.posts if not p[0].startswith("127.0.0.1")] == []
    print(
        f"timer page: {TIMER_RUNS} runs, {stopped} refused, "
        f"{sum(leaked.values())} events reached the other host"
    )
