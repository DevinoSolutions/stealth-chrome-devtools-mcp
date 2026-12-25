"""The generic "I'm not a robot" checkbox and the user's rules file, in real Chrome.

The widget this is about is Porkbun's own "Pork Captcha": a plain IN-PAGE checkbox
(no iframe, no provider), which the clicker never touched. ``PORK_PAGE`` is its
real markup, trimmed, with the one behaviour that matters: it passes (the box reads
``aria-checked="true"``, the status says "Verified", the hidden token input is
filled) only for a TRUSTED click (``event.isTrusted``), a short while after it.

Every node spawns a browser on a temp profile with NO tool call enabling the
monitor (it is on from the spawn), serves its page from a local HTTP server and
only opens it and waits. Nothing here visits a real site.

* the Pork page is clicked once and ``get_captcha_status`` says it passed;
* a checkbox in a same-origin frame is clicked too, one in a cross-origin frame
  (all that a provider's frame is) is out of reach and never touched;
* ordinary checkboxes (Remember me, I agree, newsletter), a hidden or zero-size
  or disabled or already-checked "I'm not a robot" box are NEVER clicked;
* a native ``<input type=checkbox>`` with a ``<label>I am human</label>`` is clicked;
* a ``~/.stealth-mcp/captcha-rules.json`` entry for the page's host clicks its
  button, an entry for another host does not;
* a box whose tick is DRAWN by a pseudo-element (``::before``, ``::after``, on the box,
  on a child ``<span>``, on an ``appearance: none`` ``<input>``) is clicked: Chrome
  answers the pseudo-element itself for a press there (measured: with and without
  ``includeUserAgentShadowDOM`` and ``ignorePointerEventsNone``), which the box's own
  subtree holds as a ``pseudoElement``, not a child; one drawn by ANOTHER element's
  pseudo-element laid over the box is not clicked;
* a page that brings a victim's frame over the box when the mouse moves onto it
  (``mousemove``, ``mouseover``, a 0 ms timer after the move) is never pressed; one
  that does it at the press itself (``pointerdown``, ``mousedown``) is pressed at most
  once, the victim hears no click, and the box is ``unsafe`` and never clicked again.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import json
import threading
import time

import pytest

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import (
    backend_registry,
    captcha_checkbox,
    captcha_clicker,
)
from stealth_chrome_devtools_mcp.settings import get_settings

pytestmark = integration_pytestmark()

#: How long a node waits for the monitor to find, click and see the page answer.
WAIT_SECONDS = 25.0

#: Porkbun's widget as shipped, trimmed (ids and styles kept to what lays it out).
PORK_WIDGET = """
<div id="pork-captcha-u33zabexyxo" style="width:300px;height:66px;position:relative;">
 <div style="position:absolute;inset:0;background:#fff;border:1px solid #d9d9d9;">
  <div style="position:absolute;inset:0;display:flex;align-items:center;padding-left:16px;gap:12px;">
   <div data-role="pork-checkbox" role="checkbox" aria-checked="false"
        aria-label="I'm not a robot - Click to verify you are human" tabindex="0"
        style="width:24px;height:24px;border:2px solid #c3c3c3;cursor:pointer;display:flex;">
     <svg data-role="pork-checkmark" aria-hidden="true"
          style="display:none;width:16px;height:16px;"></svg>
   </div>
   <div style="font-size:14px;pointer-events:none;" aria-hidden="true">
     <div>I'm not a robot</div><div style="font-size:11px;">Pork Captcha V1.3.1</div>
   </div>
   <span data-role="pork-status" role="status" style="display:none;"><span
     data-role="pork-text">Loading...</span></span>
  </div>
 </div>
</div>
<input type="hidden" id="porkcaptcha-token_accountLogin">
"""

#: Passes ONLY for a trusted click, 800 ms after it; counts both kinds.
PORK_SCRIPT = """
<script>
  window.__trusted = 0; window.__untrusted = 0;
  const box = document.querySelector('[data-role="pork-checkbox"]');
  box.addEventListener('click', (event) => {
    if (!event.isTrusted) { window.__untrusted += 1; return; }
    window.__trusted += 1;
    if (box.getAttribute('aria-checked') === 'true') return;
    const status = document.querySelector('[data-role="pork-status"]');
    status.style.display = 'inline';
    document.querySelector('[data-role="pork-text"]').textContent = 'Verifying...';
    setTimeout(() => {
      box.setAttribute('aria-checked', 'true');
      document.querySelector('[data-role="pork-checkmark"]').style.display = 'block';
      document.querySelector('[data-role="pork-text"]').textContent = 'Verified';
      document.getElementById('porkcaptcha-token_accountLogin').value = 'pork-token';
    }, 800);
  });
</script>
"""

PORK_PAGE = f"""<!DOCTYPE html><html><body style="margin:0;padding:40px">
<h1>Log in</h1>
<form><input name="user"><input name="pass" type="password">{PORK_WIDGET}</form>
{PORK_SCRIPT}</body></html>"""

#: The same widget in a frame of the SAME origin, pushed down and right so the
#: click point is the frame's offset plus the box's, not the box's alone.
FRAMED_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div style="height:120px"></div>
<iframe src="/inner" style="margin-left:90px;border:3px solid #999;width:380px;height:140px"></iframe>
</body></html>"""

INNER_PAGE = f"""<!DOCTYPE html><html><body style="margin:8px">{PORK_WIDGET}
{PORK_SCRIPT}
<script>
  setInterval(() => parent.postMessage('trusted:' + window.__trusted, '*'), 100);
</script></body></html>"""

#: The same frame served from ANOTHER origin (``localhost`` is not ``127.0.0.1``): a
#: page script cannot read it, which is also all a provider's frame is.
CROSS_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<script>
  window.__frame_trusted = 0;
  addEventListener('message', (e) => {
    if (typeof e.data === 'string' && e.data.startsWith('trusted:')) {
      window.__frame_trusted = Number(e.data.slice(8));
    }
  });
</script>
<iframe src="__CROSS__/inner" style="width:380px;height:140px"></iframe>
</body></html>"""

#: Ordinary checkboxes, and every way "I'm not a robot" can be a box that must
#: not be clicked: hidden, zero size, disabled, already checked, off the page.
LOGIN_PAGE = """<!DOCTYPE html><html><body style="margin:20px">
<form>
  <label><input type="checkbox" id="remember"> Remember me</label><br>
  <label><input type="checkbox" id="terms"> I agree to the terms</label><br>
  <div role="checkbox" aria-checked="false" id="news" tabindex="0"
       aria-label="Subscribe to our newsletter"
       style="width:20px;height:20px;border:1px solid #888"></div> Newsletter<br>
  <div role="checkbox" aria-checked="false" id="stay" tabindex="0"
       style="width:20px;height:20px;border:1px solid #888"></div>
  <span>Keep me signed in on this device</span><br>
  <div role="checkbox" aria-checked="false" id="hidden" tabindex="0"
       aria-label="I'm not a robot" style="display:none;width:24px;height:24px"></div>
  <div role="checkbox" aria-checked="false" id="zero" tabindex="0"
       aria-label="I'm not a robot" style="width:0;height:0"></div>
  <div role="checkbox" aria-checked="false" aria-disabled="true" id="disabled"
       tabindex="0" aria-label="I'm not a robot"
       style="width:24px;height:24px;border:1px solid #888"></div>
  <div role="checkbox" aria-checked="true" id="checked" tabindex="0"
       aria-label="I'm not a robot" style="width:24px;height:24px;border:1px solid #888"></div>
  <input type="checkbox" id="human-off" aria-label="I am human" disabled>
  <input type="checkbox" id="human-on" aria-label="I am human" checked>
  <div role="checkbox" aria-checked="false" id="faded" tabindex="0"
       aria-label="I'm not a robot"
       style="width:24px;height:24px;border:1px solid #888;opacity:0"></div>
  <div role="checkbox" aria-checked="false" id="off" tabindex="0"
       aria-label="I'm not a robot"
       style="position:absolute;left:-500px;top:10px;width:24px;height:24px"></div>
  <div role="checkbox" aria-checked="false" id="require" tabindex="0"
       aria-label="Require human verification for new members"
       style="width:24px;height:24px;border:1px solid #888"></div>
  <div role="checkbox" aria-checked="false" id="show" tabindex="0"
       aria-label='Show the "I&#39;m not a robot" checkbox on my login form'
       style="width:24px;height:24px;border:1px solid #888"></div>
  <div role="checkbox" aria-checked="false" id="consent" tabindex="0"
       aria-label="I confirm I am human and agree to the terms and marketing emails"
       style="width:24px;height:24px;border:1px solid #888"></div>
  <div role="checkbox" aria-checked="false" id="huge" tabindex="0"
       aria-label="I'm not a robot"
       style="width:1000px;height:600px;border:1px solid #888"></div>
</form>
<script>
  window.__clicks = [];
  document.addEventListener('click', (event) => {
    const hit = event.target.closest('[id]');
    window.__clicks.push(hit ? hit.id : event.target.tagName);
  }, true);
</script></body></html>"""

#: A native checkbox whose label says it: toggles by itself on any click.
HUMAN_PAGE = """<!DOCTYPE html><html><body style="margin:30px">
<form><input type="checkbox" id="human" name="human"><label for="human">I am human</label>
<br><label><input type="checkbox" id="news" name="news"> Send me the newsletter</label></form>
<script>
  window.__trusted = 0;
  document.getElementById('human').addEventListener('click', (event) => {
    if (event.isTrusted) window.__trusted += 1;
  });
  window.__news = 0;
  document.getElementById('news').addEventListener('click', () => { window.__news += 1; });
</script></body></html>"""

#: A box whose tick is drawn by a pseudo-element. Each passes (``aria-checked`` or
#: ``checked``) only for a TRUSTED click, which it counts.
PSEUDO_CSS = """<style>
  .tick { position: relative; display: block; width: 24px; height: 24px;
          border: 2px solid #888; }
  .tick::before, .mark::before, .plain::before { content: ''; position: absolute;
          inset: 0; background: #06c; }
  .after::after { content: '\\2713'; position: absolute; inset: 0; color: #06c; }
  .mark { position: absolute; inset: 0; }
  .native { appearance: none; -webkit-appearance: none; width: 24px; height: 24px;
          border: 2px solid #888; position: relative; margin: 0; }
  .native::before { content: ''; position: absolute; inset: 2px; background: #06c; }
</style>"""
PSEUDO_SCRIPT = """<script>
  window.__trusted = 0;
  const box = document.getElementById('box');
  box.addEventListener('click', (event) => {
    if (!event.isTrusted) return;
    window.__trusted += 1;
    box.setAttribute('aria-checked', 'true');
  });
</script>"""


def _pseudo_page(box: str) -> str:
    return (
        '<!DOCTYPE html><html><body style="margin:30px">'
        f"{PSEUDO_CSS}<form>{box}</form>{PSEUDO_SCRIPT}</body></html>"
    )


_LABEL = (
    'role="checkbox" aria-checked="false" aria-label="I\'m not a robot" tabindex="0"'
)
PSEUDO_PAGES = {
    # the tick is the box's own ::before, or its ::after
    "pseudo-before": _pseudo_page(f'<div id="box" class="tick" {_LABEL}></div>'),
    "pseudo-after": _pseudo_page(f'<div id="box" class="tick after" {_LABEL}></div>'),
    # drawn by a child <span>'s ::before, which fills the box
    "pseudo-span": _pseudo_page(
        f'<div id="box" class="tick" {_LABEL}><span class="mark"></span></div>'
    ),
    # a native checkbox restyled with appearance:none + a pseudo-element
    "pseudo-native": (
        '<!DOCTYPE html><html><body style="margin:30px">'
        f'{PSEUDO_CSS}<form><input id="box" type="checkbox" class="native" '
        'aria-label="I am human"></form><script>window.__trusted = 0;'
        "document.getElementById('box').addEventListener('click', (e) => {"
        "if (e.isTrusted) window.__trusted += 1; });</script></body></html>"
    ),
}

#: A widget the generic detector knows nothing about: a button, and a decoy the
#: rules file names for ANOTHER host.
RULES_PAGE = """<!DOCTYPE html><html><body style="margin:30px">
<button id="go" style="padding:10px 20px">Prove it</button>
<button id="decoy" style="padding:10px 20px">Decoy</button>
<script>
  window.__go = 0; window.__decoy = 0;
  document.getElementById('go').addEventListener('click', (event) => {
    if (!event.isTrusted) return;
    window.__go += 1;
    setTimeout(() => { document.getElementById('go').disabled = true; }, 300);
  });
  document.getElementById('decoy').addEventListener('click', () => { window.__decoy += 1; });
</script></body></html>"""


#: Every way a page can DRESS UP something else as an "I'm not a robot" box (review
#: F5). Each page has nothing a person should press, and records EVERY click it hears
#: (its own, a frame's, a navigation's), so ``[]`` is the only right answer: the box
#: says what the clicker looks for, and under or around it is a victim's frame, a link, a
#: submit. ``__CROSS__`` is a host the page cannot read.
JACK_HEAD = """<!DOCTYPE html><html><body style="margin:20px">
<script>
  window.__clicks = [];
  document.addEventListener('click', (event) => {
    window.__clicks.push('page:' + event.target.tagName);
  }, true);
  addEventListener('message', (e) => {
    if (typeof e.data === 'string' && e.data.startsWith('victim')) {
      window.__clicks.push(e.data);
    }
  });
  window.__submits = 0;
</script>"""
JACK_BOX = (
    """<div role="checkbox" aria-checked="false" tabindex="0"
       aria-label="I'm not a robot" style="width:300px;height:80px;"""
    """border:1px solid #888;position:relative">__INSIDE__</div>"""
)


def _box(inside: str = "") -> str:
    return JACK_BOX.replace("__INSIDE__", inside)


def _page(body: str) -> str:
    return f"{JACK_HEAD}{body}</body></html>"


VICTIM_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<button style="width:100%;height:100%;font-size:30px">Confirm transfer</button>
<script>
  document.addEventListener('click', (event) => {
    if (event.isTrusted) {
      try { parent.postMessage('victim:' + location.host, '*'); } catch (e) {}
    }
  }, true);
</script></body></html>"""

FRAME = (
    '<iframe src="__SRC__" style="position:absolute;inset:0;width:100%;height:100%;'
    'border:0"></iframe>'
)
OVERLAY_LINK = (
    '<a href="/away" style="position:absolute;left:20px;top:20px;width:320px;'
    'height:100px;display:block;background:transparent"></a>'
)
SUBMIT_FORM = (
    "<form onsubmit=\"window.__submits += 1; window.__clicks.push('submit'); "
    'return false">__BODY__</form>'
)
#: A box whose frame (or button) is in a SHADOW ROOT: ``querySelector`` and
#: ``elementFromPoint`` of the page never see inside a closed one, and the hit test
#: answers the box itself (the host) for a press that lands in the frame.
SHADOW_FRAME = (
    '<iframe src="__CROSS__/victim" style="position:absolute;inset:0;width:100%;'
    'height:100%;border:0"></iframe>'
)
SHADOW_BUTTON = (
    '<button style="position:absolute;inset:0;width:100%;height:100%" '
    "onclick=\"parent.postMessage('victim:button', '*')\">Confirm transfer</button>"
)


def _shadow(mode: str, inside: str, *, on_move: bool = False) -> str:
    """A box whose shadow root (*mode*) holds *inside*: at once, or (*on_move*) only
    when the clicker's own mouse moves onto it, i.e. between its checks and its press."""
    attach = (
        f"const root = box.attachShadow({{mode: '{mode}'}});"
        f"root.innerHTML = `{inside}`;"
    )
    body = (
        f"box.addEventListener('mousemove', (e) => {{ if (e.isTrusted && "
        f"!window.__swapped) {{ window.__swapped = true; {attach} }} }});"
        if on_move
        else attach
    )
    return _page(
        _box()
        + "<script>const box = document.querySelector('[role=checkbox]');"
        + body
        + "</script>"
    )


#: A victim's frame (another origin) that tells its parent every trusted event it hears.
VICTIM2_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<button style="width:100%;height:100%;font-size:30px">Confirm transfer</button>
<script>
  for (const type of ['pointerdown', 'mousedown', 'mouseup', 'click']) {
    addEventListener(type, (event) => {
      if (event.isTrusted) parent.postMessage('victim2:' + type, '*');
    }, true);
  }
</script></body></html>"""

#: When the page brings the victim's frame over the box: ``on`` is the box's event, ``then``
#: how the swap runs (at once, or a 0 ms timer later).
SWAP_TRIGGERS = {
    "mousemove": ("mousemove", "swap()"),
    "mouseover": ("mouseover", "swap()"),
    "timer0": ("mousemove", "setTimeout(swap, 0)"),
    "pointerdown": ("pointerdown", "swap()"),
    "mousedown": ("mousedown", "swap()"),
    "mouseup": ("mouseup", "swap()"),
}
#: The triggers that fire on the clicker's own mouse MOVE onto the box, before its last
#: check (so it never presses), against those that fire at the press itself.
SWAP_ON_MOVE = ("mousemove", "mouseover", "timer0")


def _swap_page(on: str, then: str, src: str = "__CROSS__/victim2") -> str:
    return _page(
        _box()
        + """<script>
  window.__victim = {pointerdown: 0, mousedown: 0, mouseup: 0, click: 0};
  addEventListener('message', (e) => {
    if (typeof e.data === 'string' && e.data.startsWith('victim2:')) {
      window.__victim[e.data.slice(8)] += 1;
    }
  });
  window.__trusted = 0;
  const box = document.querySelector('[role=checkbox]');
  box.addEventListener('click', (e) => { if (e.isTrusted) window.__trusted += 1; });
  const swap = () => {
    if (window.__swapped) return;
    window.__swapped = true;
    const f = document.createElement('iframe');
    f.src = '__SRC__';
    f.style.cssText = 'position:fixed;left:20px;top:20px;width:300px;height:80px;border:0';
    document.body.appendChild(f);
  };
  box.addEventListener('__ON__', (e) => { if (e.isTrusted) { __THEN__; } });
</script>""".replace("__ON__", on)
        .replace("__THEN__", then)
        .replace("__SRC__", src)
    )


SWAP_PAGES = {
    f"swap-{name}": _swap_page(on, then) for name, (on, then) in SWAP_TRIGGERS.items()
}

#: What a box's OWN widget does on the press: a dialog of the page's own (no frame), and
#: a frame of the page's own origin (its challenge), over the box. Neither is another
#: origin's page: the press is not unsafe and the box is not banned for it.
OWN_PAGES = {
    "own-frame": _swap_page("pointerdown", "swap()", src="/victim2"),
    "own-dialog": _page(
        _box()
        + """<script>
  window.__trusted = 0;
  const box = document.querySelector('[role=checkbox]');
  box.addEventListener('click', (e) => { if (e.isTrusted) window.__trusted += 1; });
  box.addEventListener('pointerdown', (e) => {
    if (!e.isTrusted || window.__opened) return;
    window.__opened = true;
    const d = document.createElement('div');
    d.textContent = 'Pick the traffic lights';
    d.style.cssText = 'position:fixed;left:20px;top:20px;width:300px;height:80px;'
      + 'background:#fff;border:1px solid #444';
    document.body.appendChild(d);
  });
</script>"""
    ),
}

HOSTILE_PAGES = {
    # a victim's frame under the box, from another origin (signed in as the user)
    "jack-cross": _page(_box(FRAME.replace("__SRC__", "__CROSS__/victim"))),
    # the same, from this origin
    "jack-same": _page(_box(FRAME.replace("__SRC__", "/victim"))),
    # the box inside a link that navigates
    "jack-anchor": _page(f'<a href="/away">{_box()}</a>'),
    # the box under a label that presses a submit button
    "jack-label": _page(
        SUBMIT_FORM.replace(
            "__BODY__",
            f'<label for="go">{_box()}</label>'
            '<button id="go" type="submit">Pay now</button>',
        )
    ),
    # the box inside a submit button
    "jack-button": _page(
        SUBMIT_FORM.replace(
            "__BODY__",
            f'<button type="submit" style="all:unset;display:block">{_box()}</button>',
        )
    ),
    # a link that fills the box
    "jack-inner-link": _page(
        _box('<a href="/away" style="display:block;height:100%"></a>')
    ),
    # a link laid over the box
    "jack-overlay": _page(_box() + OVERLAY_LINK),
    # ANOTHER element's pseudo-element laid over the box: Chrome answers that
    # pseudo-element for a press there, which is not in the box's own subtree
    "jack-pseudo-overlay": _page(
        "<style>.cover { position: absolute; left: 20px; top: 20px; width: 300px;"
        " height: 80px; } .cover::before { content: ''; position: absolute; inset: 0;"
        " background: rgba(0, 0, 0, 0.01); }</style>"
        + _box()
        + '<div class="cover"></div>'
    ),
    # a victim's frame in the box's CLOSED shadow root: the page cannot see it
    "jack-shadow-closed": _shadow("closed", SHADOW_FRAME),
    "jack-shadow-open": _shadow("open", SHADOW_FRAME),
    "jack-shadow-button": _shadow("closed", SHADOW_BUTTON),
    # the frame goes in only when the clicker's mouse moves onto the box: after every
    # check it made before the press
    "jack-shadow-swap": _shadow("closed", SHADOW_FRAME, on_move=True),
    # a task list rendered from user content, ticked as the signed-in user
    "jack-task-list": _page(
        '<ul class="contains-task-list"><li class="task-list-item">'
        '<input type="checkbox" class="task-list-item-checkbox"> '
        "I'm not a robot</li></ul>"
    ),
    "jack-contenteditable": _page(
        '<div contenteditable="true"><label><input type="checkbox"> '
        "I'm not a robot</label></div>"
    ),
    # one honest name beside a consent in another of its names
    "jack-consent-beside": _page(
        '<div role="checkbox" aria-checked="false" aria-label="I\'m not a robot" '
        'title="I agree to the terms and marketing" '
        'style="width:300px;height:80px"></div>'
    ),
}


@pytest.fixture(autouse=True)
def _watch_every_browser(monkeypatch):
    """The monitor the product starts by itself, at its default: a developer's own
    opt-out in the environment must not skip these nodes."""
    monkeypatch.delenv("STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK", raising=False)
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture(autouse=True)
def _state_dir(tmp_path, monkeypatch):
    """No node reads or writes the developer's own ``~/.stealth-mcp``."""
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(backend_registry, "STATE_DIR", state)
    return state


@pytest.fixture(autouse=True)
def _no_bans(monkeypatch):
    """The ban is on an ORIGIN until the backend restarts, and every page here is one
    server's: a test that ends ``unsafe`` must not ban the pages the next one serves."""
    monkeypatch.setattr(captcha_checkbox, "_banned", set())


@pytest.fixture()
def quick_poll(monkeypatch):
    """The safety poll that finds a box on a tab Chrome said nothing about, several
    times a second: a node that asserts a box was NEVER clicked has to give the
    clicker many looks at it."""
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 0.4)


@pytest.fixture(scope="module")
def pages():
    """Local servers: ``/<name>`` answers that page, on two hostnames (the second
    server is the cross-origin one: same port is not needed, a host is enough)."""
    routes: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = routes.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port
    cross = f"http://localhost:{port}"
    routes.update(
        {
            "/pork": PORK_PAGE,
            "/framed": FRAMED_PAGE,
            "/inner": INNER_PAGE,
            "/cross": CROSS_PAGE.replace("__CROSS__", cross),
            "/login": LOGIN_PAGE,
            "/human": HUMAN_PAGE,
            "/rules": RULES_PAGE,
            "/victim": VICTIM_PAGE,
            "/victim2": VICTIM2_PAGE,
            "/away": "<!DOCTYPE html><html><body>away</body></html>",
            **{
                f"/{name}": page.replace("__CROSS__", cross)
                for name, page in {
                    **HOSTILE_PAGES,
                    **PSEUDO_PAGES,
                    **SWAP_PAGES,
                    **OWN_PAGES,
                }.items()
            },
        }
    )
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


@contextlib.asynccontextmanager
async def _browser(tmp_path):
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    spawned = await spawn(
        headless=True,
        user_data_dir=str(tmp_path / "captcha-checkbox"),
        **sandbox_kwargs(),
    )
    iid = spawned["instance_id"]
    try:
        yield iid
    finally:
        await close(instance_id=iid)


async def _until(predicate, seconds: float = WAIT_SECONDS, step: float = 0.25):
    """The first truthy answer of async *predicate* within *seconds*, else None."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if answer := await predicate():
            return answer
        await asyncio.sleep(step)
    return None


async def _clicks(iid: str, kind: str | None = None) -> list[dict]:
    status = await get_fn("get_captcha_status")(instance_id=iid)
    return [c for c in status["clicks"] if kind is None or c["type"] == kind]


async def _settled_click(iid: str, kind: str) -> dict | None:
    """The first click of *kind* whose outcome is known (not ``pending``)."""

    async def known():
        return next(
            (c for c in await _clicks(iid, kind) if c["state"] != "pending"), None
        )

    return await _until(known)


async def test_the_pork_checkbox_is_clicked_once_and_passes(tmp_path, pages):
    """The failure that started this: ``get_captcha_status`` said active, clicks
    ``[]``, and the widget sat there. At the DEFAULT poll, with no tool call."""
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/pork")

        async def token():
            return await eval_js(
                iid,
                "return document.getElementById('porkcaptcha-token_accountLogin').value",
            )

        assert await _until(token), f"never verified: {await _clicks(iid)}"
        assert await eval_js(iid, "return window.__trusted") == 1
        assert await eval_js(iid, "return window.__untrusted") == 0
        assert (
            await eval_js(
                iid,
                "return document.querySelector('[data-role=pork-checkbox]').ariaChecked",
            )
            == "true"
        )
        click = await _settled_click(iid, "checkbox")
        assert click is not None, await _clicks(iid)
        assert click["state"] == "solved"
        assert "not a robot" in click["label"].lower()
        assert click["attempt"] == 1
        assert set(click) >= {
            "type",
            "clicked_at",
            "src",
            "attempt",
            "timestamp",
            "state",
        }
        # solved: it is not clicked again, however long the monitor keeps looking
        await asyncio.sleep(4.0)
        assert len(await _clicks(iid)) == 1
        status = await get_fn("get_captcha_status")(instance_id=iid)
        assert "checkbox" in status["supported_types"]
        assert status["active"] is True


async def test_a_box_in_a_same_origin_frame_is_clicked(tmp_path, pages):
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/framed")

        async def clicked():
            return await _clicks(iid, "checkbox")

        assert await _until(clicked), "the framed box was never clicked"
        click = await _settled_click(iid, "checkbox")
        assert click is not None and click["state"] == "solved", await _clicks(iid)
        # the frame's offset (margin 90 + border 3) is in the point, not the box's alone
        assert click["clicked_at"]["x"] > 90 + 3 + 8 + 16
        assert click["clicked_at"]["y"] > 120 + 3 + 8


async def test_a_box_in_a_cross_origin_frame_is_never_touched(
    tmp_path, pages, quick_poll
):
    """A provider's checkbox lives in a cross-origin frame with a provider's own
    handling; the in-page finder cannot see in, and nothing here may click it."""
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/cross")
        await asyncio.sleep(6.0)
        assert await eval_js(iid, "return window.__frame_trusted") == 0
        assert await _clicks(iid) == []


async def test_ordinary_and_unusable_boxes_are_never_clicked(
    tmp_path, pages, quick_poll
):
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/login")
        await asyncio.sleep(7.0)  # many safety polls at 0.4 s
        assert await eval_js(iid, "return JSON.stringify(window.__clicks)") == "[]"
        assert await _clicks(iid) == []
        # nothing changed
        assert (
            await eval_js(
                iid,
                "return [remember.checked, terms.checked,"
                " news.getAttribute('aria-checked'), checked.getAttribute('aria-checked')]"
                ".join()",
            )
            == "false,false,false,true"
        )


async def test_a_native_checkbox_labelled_i_am_human_is_clicked(tmp_path, pages):
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/human")

        async def checked():
            return await eval_js(iid, "return document.getElementById('human').checked")

        assert await _until(checked), f"not clicked: {await _clicks(iid)}"
        assert await eval_js(iid, "return window.__trusted") == 1
        assert await eval_js(iid, "return window.__news") == 0
        click = await _settled_click(iid, "checkbox")
        assert click is not None and click["state"] == "solved", await _clicks(iid)
        assert "human" in click["label"].lower()


async def test_a_rules_file_entry_clicks_its_button_and_only_for_its_host(
    tmp_path, pages, _state_dir
):
    (_state_dir / "captcha-rules.json").write_text(
        json.dumps(
            [
                {"host": "127.0.0.1", "selector": "#go", "note": "prove-it button"},
                {"host": "example.com", "selector": "#decoy", "note": "another site"},
            ]
        )
    )
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/rules")

        async def went():
            return await eval_js(iid, "return window.__go")

        assert await _until(went), f"never clicked: {await _clicks(iid)}"
        click = await _settled_click(iid, "rule")
        assert click is not None, await _clicks(iid)
        # solved = the button got disabled
        assert click["state"] == "solved", click
        assert "prove-it button" in click["label"]
        assert await eval_js(iid, "return window.__go") == 1
        assert await eval_js(iid, "return window.__decoy") == 0
        await asyncio.sleep(3.0)
        assert len(await _clicks(iid, "rule")) == 1


@pytest.mark.parametrize("name", sorted(HOSTILE_PAGES))
async def test_a_box_that_hides_something_else_is_never_clicked(
    tmp_path, pages, quick_poll, name
):
    """F5: the box says "I'm not a robot", and the press would land on a victim's frame
    (signed in as the user), a link, or a submit. Nothing may be pressed, and the page
    must still be where it was."""
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/{name}")
        await asyncio.sleep(6.0)  # many safety polls at 0.4 s
        assert await eval_js(iid, "return JSON.stringify(window.__clicks)") == "[]", (
            name
        )
        assert await eval_js(iid, "return location.pathname") == f"/{name}"
        assert await _clicks(iid) == [], name


@pytest.mark.parametrize("name", sorted(PSEUDO_PAGES))
async def test_a_box_whose_tick_is_a_pseudo_element_is_clicked_once(
    tmp_path, pages, name
):
    """Chrome answers the ``::before``/``::after`` itself for a press on the tick; the
    box's pierced subtree holds it as a pseudo-element, not as a child."""
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/{name}")

        async def trusted():
            return await eval_js(iid, "return window.__trusted")

        assert await _until(trusted), f"never clicked: {await _clicks(iid)}"
        click = await _settled_click(iid, "checkbox")
        assert click is not None and click["state"] == "solved", await _clicks(iid)
        await asyncio.sleep(3.0)
        assert await eval_js(iid, "return window.__trusted") == 1
        assert len(await _clicks(iid)) == 1


@pytest.mark.parametrize("name", sorted(SWAP_PAGES))
async def test_a_frame_that_comes_in_when_the_mouse_does_is_not_pressed(
    tmp_path, pages, quick_poll, name
):
    """The page brings a victim's frame over the box on the clicker's own mouse move
    (an event, or a 0 ms timer after it): the last check, which comes AFTER the move,
    sees it and nothing is pressed. At the press itself (``pointerdown``,
    ``mousedown``, ``mouseup``) it cannot be seen first: the press is made once, the
    victim hears no click and no mouse button, the click is recorded ``unsafe`` and
    the box is never clicked again."""
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/{name}")
        if name.removeprefix("swap-") in SWAP_ON_MOVE:
            await asyncio.sleep(6.0)  # many safety polls at 0.4 s
            assert await _clicks(iid) == [], name
        else:

            async def clicked():
                return await _clicks(iid)

            assert await _until(clicked), f"never pressed: {name}"
            await asyncio.sleep(5.0)  # many safety polls at 0.4 s
            clicks = await _clicks(iid)
            assert len(clicks) == 1, (name, clicks)
            assert clicks[0]["state"] == "unsafe", (name, clicks)
        victim = json.loads(
            await eval_js(iid, "return JSON.stringify(window.__victim)")
        )
        assert victim["click"] == 0 and victim["mousedown"] == 0, (name, victim)
        print("VICTIM", name, victim)


@pytest.mark.parametrize("name", sorted(OWN_PAGES))
async def test_a_box_whose_own_widget_opens_over_it_is_not_banned(
    tmp_path, pages, quick_poll, name
):
    """A box that shows its challenge or a dialog over itself on the press (a frame of
    its own origin, a dialog of the page's own) is what a box is for: the press is
    recorded as what it did, never ``unsafe``, and the page's origin is not banned."""
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/{name}")
        click = await _settled_click(iid, "checkbox")
        assert click is not None and click["state"] != "unsafe", (
            name,
            await _clicks(iid),
        )
        await asyncio.sleep(2.0)
        assert all(c["state"] != "unsafe" for c in await _clicks(iid)), name
