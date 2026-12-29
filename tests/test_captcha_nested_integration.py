"""A captcha widget inside another frame is clicked, and the click takes (real Chrome, real network).

The defect: Instagram's sign-in page holds ONE iframe, a wrapper (``/common/
referer_frame.php``, the page's own site), and Google's reCAPTCHA Enterprise
"I'm not a robot" frame is nested INSIDE it. The clicker only looked at the top
document's own child frames, so ``get_captcha_status`` said ``active: true,
clicks: []`` and nothing was ever clicked.

These nodes build the three shapes a wrapper can have, with the providers' own test
widgets and keys (``tests/test_captcha_integration.py``), served from two origins of
this machine (``127.0.0.1`` and ``localhost`` are different sites, so a frame of the
other is a process of its own):

* ``same_site``: the wrapper is the page's own site, the widget's frame a process of
  its own below it (Instagram's shape);
* ``other_site``: the wrapper is another site, a process of its own;
* ``two_deep``: the page holds a wrapper of the other site, which holds one of the
  page's site, which holds the widget.

Every node asserts that the click TOOK: the provider's callback runs in the
innermost document and tells each frame above it by ``postMessage``, so the page
learns it from the top. A click sent and dropped (or sent at the wrong place) is
not a pass. The nodes with a wrapper scrolled so the widget is clipped, the page
scrolled so the wrapper is off screen, an element of the page over the wrapper, and
a puzzle showing, assert that NOTHING is clicked until that is over, and that the
click then comes.

Real Chrome and the open internet, so ``integration``: a provider that cannot be
reached skips its node.
"""

from __future__ import annotations

import asyncio
import http.server
import threading
import time
import urllib.parse

import pytest

from e2e_helpers import eval_js, get_fn, integration_pytestmark, warmup_once
from stealth_chrome_devtools_mcp.embedded import captcha_clicker
from stealth_chrome_devtools_mcp.settings import get_settings
from test_captcha_integration import WIDGETS, _browser

pytestmark = integration_pytestmark()

#: How long a node gives the monitor to find the widget, click it and see it pass.
WAIT_SECONDS = 25.0
#: How long "nothing is clicked" is held while the widget is out of reach.
QUIET_SECONDS = 7.0

SHAPES = ["same_site", "other_site", "two_deep"]

TOP = """<!DOCTYPE html><html><body style="margin:0">
<div style="height:__TOPSPACER__px">the page</div>
<iframe id="w" src="__SRC__" style="margin-left:40px;border:5px solid #999;padding:7px;width:520px;height:__HEIGHT__px"></iframe>
__COVER__
<script>
  window.__passed = 0;
  window.__wrapperClicked = 0;
  window.__moved = 0;
  // A page that moves its wrapper (a banner pushing it down, a scroll, a script):
  // ``moveWrapper(px)`` is what a test calls to do it at the moment it chooses.
  function moveWrapper(px) {
    document.getElementById('w').style.marginTop = px + 'px';
    window.__moved = Date.now();
  }
  addEventListener('message', (e) => {
    if (e.data === 'captcha-passed') window.__passed = Date.now();
    if (e.data === 'wrapper-clicked') window.__wrapperClicked = Date.now();
  });
</script></body></html>"""

#: Page, wrapper of the other site, wrapper of the page's: each relays what the
#: frame below it says and hands a scroll request down.
MID = """<!DOCTYPE html><html><body style="margin:0;padding:25px 0 0 15px">
<div>middle wrapper</div>
<iframe src="__SRC__" style="border:3px solid #c00;width:480px;height:__HEIGHT__px"></iframe>
<script>
  addEventListener('message', (e) => {
    if (e.data === 'captcha-passed') parent.postMessage(e.data, '*');
    else if (e.data && typeof e.data === 'object') frames[0].postMessage(e.data, '*');
  });
</script></body></html>"""

#: The widget, put in after ``__DELAY__`` ms, below ``__SPACER__`` px of nothing.
WRAPPER = """<!DOCTYPE html><html><body style="margin:0;padding:12px 0 0 24px">
<div>wrapper</div>
__TRAP__
<div style="height:__SPACER__px"></div>
<script>
  function onSuccess(token) { if (token) parent.postMessage('captcha-passed', '*'); }
  addEventListener('message', (e) => {
    if (e.data && e.data.scroll !== undefined) window.scrollTo(0, e.data.scroll);
    if (e.data && e.data.hide) {
      for (const f of document.querySelectorAll('iframe.puzzle')) f.remove();
    }
  });
  if (__PUZZLE__) {
    // A puzzle frame, as reCAPTCHA shows one after a click: a frame of the
    // provider's own challenge URL, on screen. It is a real frame of Google's, so
    // the scan names it by its URL like the real one.
    const puzzle = document.createElement('iframe');
    puzzle.className = 'puzzle';
    puzzle.src = '__PUZZLE_SRC__';
    puzzle.style.cssText = 'position:absolute;left:300px;top:10px;width:300px;height:140px';
    document.body.appendChild(puzzle);
  }
  setTimeout(() => {
    const box = document.createElement('div');
    box.className = '__CONTAINER__';
    box.setAttribute('data-sitekey', '__KEY__');
    box.setAttribute('data-callback', 'onSuccess');
    document.body.appendChild(box);
    const script = document.createElement('script');
    script.src = '__SCRIPT__';
    script.async = true;
    document.body.appendChild(script);
  }, __DELAY__);
</script></body></html>"""

#: A control of the wrapper's own page where a press lands once the wrapper has been
#: moved 100 px down from under it: the checkbox's place less 100 px, in the wrapper.
TRAP = (
    '<button id="trap" style="position:absolute;left:0;top:120px;width:300px;'
    "height:80px\" onclick=\"parent.postMessage('wrapper-clicked', '*')\">"
    "not a captcha</button>"
)

COVER = (
    '<div id="cover" style="position:fixed;left:0;top:0;width:100%;height:100%;'
    'z-index:99;background:rgba(255,255,255,0.01)"></div>'
)

#: reCAPTCHA's puzzle frame (a challenge frame is told by its URL alone).
PUZZLE_SRC = "https://www.google.com/recaptcha/api2/bframe?hl=en&k="


def _render(template: str, **values: object) -> bytes:
    for name, value in values.items():
        template = template.replace(f"__{name.upper()}__", str(value))
    return template.encode()


def _serve():
    """One server answering for both origins. Returns (server, same, other)."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
            host = f"http://127.0.0.1:{self.server.server_port}"
            other = f"http://localhost:{self.server.server_port}"
            kind = query.get("kind", "recaptcha-v2")
            script, container, key, _match, _field = WIDGETS[kind]
            wrapper_args = {
                "spacer": query.get("spacer", 0),
                "delay": query.get("late", 0),
                "container": container,
                "key": query.get("key", key),
                "script": script,
                "puzzle": "true" if "puzzle" in query else "false",
                "trap": TRAP if "trap" in query else "",
                "puzzle_src": PUZZLE_SRC + query.get("key", key),
            }
            height = query.get("h", 240)
            passed_on = "".join(
                f"&{name}={query[name]}"
                for name in ("spacer", "late", "key", "puzzle", "trap")
                if name in query
            )
            wrapper_path = f"/wrap?kind={kind}{passed_on}"
            if parts.path == "/wrap":
                body = _render(WRAPPER, **wrapper_args)
            elif parts.path == "/mid":
                body = _render(MID, src=f"{host}{wrapper_path}", height=height)
            elif parts.path == "/top":
                shape = query["shape"]
                src = {
                    "same_site": f"{host}{wrapper_path}",
                    "other_site": f"{other}{wrapper_path}",
                    "two_deep": f"{other}/mid?h={height}&kind={kind}{passed_on}",
                }[shape]
                body = _render(
                    TOP,
                    src=src,
                    height=450 if shape == "two_deep" else height,
                    topspacer=query.get("topspacer", 20),
                    cover=COVER if "cover" in query else "",
                )
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(scope="module")
def site():
    server = _serve()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _watch_every_browser(monkeypatch):
    monkeypatch.delenv("STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK", raising=False)
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


def _url(site: str, shape: str, kind: str, **options: object) -> str:
    query = {"shape": shape, "kind": kind, **options}
    return f"{site}/top?{urllib.parse.urlencode(query)}"


async def _clicks(iid: str, kind: str) -> list[dict]:
    status = await get_fn("get_captcha_status")(instance_id=iid)
    return [c for c in status["clicks"] if c["type"] == kind]


async def _wait_until(predicate, seconds: float = WAIT_SECONDS) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(0.25)
    return False


async def _passed(iid: str) -> bool:
    return bool(await eval_js(iid, "return window.__passed || 0;"))


async def _took(iid: str, kind: str) -> list[dict]:
    """Wait for a click of *kind* and for the provider to pass it, from the top page."""

    async def clicked():
        return bool(await _clicks(iid, kind))

    assert await _wait_until(clicked), f"{kind}: nothing was clicked"
    assert await _wait_until(lambda: _passed(iid)), (
        f"{kind}: clicked, but the widget never passed: "
        f"{await get_fn('get_captcha_status')(instance_id=iid)}"
    )
    return await _clicks(iid, kind)


async def _scroll_wrapper(iid: str, y: int) -> None:
    await eval_js(
        iid,
        f"document.getElementById('w').contentWindow.postMessage({{scroll: {y}}}, '*');"
        " return true;",
    )


@pytest.mark.parametrize("kind", list(WIDGETS))
@pytest.mark.parametrize("shape", SHAPES)
async def test_a_widget_inside_a_wrapper_is_clicked_and_passes(
    tmp_path, site, shape, kind
):
    async with _browser(tmp_path, kind) as iid:
        await get_fn("navigate")(instance_id=iid, url=_url(site, shape, kind))
        clicks = await _took(iid, kind)
        # In the PAGE's coordinates, not the wrapper's: inside the wrapper's own box.
        box = await eval_js(
            iid,
            "const r = document.getElementById('w').getBoundingClientRect();"
            " return [r.x, r.y, r.width, r.height];",
        )
        x, y = clicks[0]["clicked_at"]["x"], clicks[0]["clicked_at"]["y"]
        assert box[0] < x < box[0] + box[2] and box[1] < y < box[1] + box[3], (
            clicks[0],
            box,
        )


@pytest.mark.parametrize("shape", SHAPES)
async def test_a_widget_the_wrapper_clips_is_clicked_once_it_shows(
    tmp_path, site, shape
):
    """700 px down a wrapper that shows 200: its box is inside the page's viewport and
    nothing a mouse can reach, until the wrapper scrolls to it."""
    kind = "recaptcha-v2"
    async with _browser(tmp_path, kind) as iid:
        await get_fn("navigate")(
            instance_id=iid, url=_url(site, shape, kind, spacer=700, h=240)
        )
        await asyncio.sleep(QUIET_SECONDS)
        assert await _clicks(iid, kind) == []
        await _scroll_wrapper(iid, 640)
        await _took(iid, kind)


@pytest.mark.parametrize("shape", SHAPES)
async def test_a_wrapper_the_page_has_scrolled_off_screen_is_clicked_once_it_shows(
    tmp_path, site, shape
):
    kind = "recaptcha-v2"
    async with _browser(tmp_path, kind) as iid:
        await get_fn("navigate")(
            instance_id=iid, url=_url(site, shape, kind, topspacer=2600)
        )
        await asyncio.sleep(QUIET_SECONDS)
        assert await _clicks(iid, kind) == []
        await eval_js(iid, "window.scrollTo(0, 2500); return true;")
        await _took(iid, kind)


@pytest.mark.parametrize("shape", SHAPES)
async def test_an_element_of_the_page_over_the_wrapper_is_never_pressed(
    tmp_path, site, shape
):
    """The press goes to whatever is on top: a modal over the wrapper gets it, not
    the widget."""
    kind = "recaptcha-v2"
    async with _browser(tmp_path, kind) as iid:
        await get_fn("navigate")(instance_id=iid, url=_url(site, shape, kind, cover=1))
        await asyncio.sleep(QUIET_SECONDS)
        assert await _clicks(iid, kind) == []
        assert not await _passed(iid)
        await eval_js(iid, "document.getElementById('cover').remove(); return true;")
        await _took(iid, kind)


@pytest.mark.parametrize("shape", SHAPES)
async def test_a_puzzle_showing_inside_the_wrapper_stops_the_click(
    tmp_path, site, shape
):
    """A puzzle frame on screen below the wrapper (the real one is shown only after a
    click, and the test keys never show one): a click then could land on it, so
    nothing is clicked while it shows, and the widget is clicked once it is gone."""
    kind = "recaptcha-v2"
    async with _browser(tmp_path, kind) as iid:
        await get_fn("navigate")(instance_id=iid, url=_url(site, shape, kind, puzzle=1))
        await asyncio.sleep(QUIET_SECONDS)
        assert await _clicks(iid, kind) == []
        assert not await _passed(iid)
        await eval_js(
            iid,
            "document.getElementById('w').contentWindow.postMessage({hide: true}, '*');"
            " return true;",
        )
        await _took(iid, kind)


@pytest.mark.parametrize("shape", ["same_site", "other_site"])
async def test_a_widget_a_wrapper_shows_late_is_found_by_chromes_events(
    tmp_path, site, shape, monkeypatch
):
    """With no safety poll that could find it: the tab is quiet, then the wrapper
    puts its widget in. What wakes the scan is Chrome's own word about a new frame
    below the wrapper (a frame whose parent is no tab's top document)."""
    kind = "recaptcha-v2"
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 3600.0)
    async with _browser(tmp_path, kind) as iid:
        await get_fn("navigate")(
            instance_id=iid, url=_url(site, shape, kind, late=4000)
        )
        await _took(iid, kind)


async def test_a_wrapper_that_moves_between_aim_and_press_is_never_pressed_through(
    tmp_path, site, monkeypatch
):
    """The wrapper moves 100 px down after the click point was worked out (a banner
    pushes it, the page scrolls it, a script moves it), so the point is a different
    place in the wrapper's own page, where a control of its own is. The point is
    still inside the wrapper, so the top page's hit test still answers its
    ``<iframe>``: no press may reach the wrapper's document, and the widget is
    clicked where it is now."""
    kind = "recaptcha-v2"
    real_aim = captcha_clicker.aim
    moved: list[str] = []
    instance: list[str] = []

    async def aim_then_move(tab, hit):
        point = await real_aim(tab, hit)
        if point is not None and not moved:
            moved.append("once")
            await eval_js(instance[0], "moveWrapper(100); return true;")
        return point

    monkeypatch.setattr(captcha_clicker, "aim", aim_then_move)
    async with _browser(tmp_path, kind) as iid:
        instance.append(iid)
        await get_fn("navigate")(
            instance_id=iid,
            url=_url(site, "other_site", kind, spacer=200, h=360, trap=1),
        )
        await _took(iid, kind)
        assert await eval_js(iid, "return window.__moved || 0;"), "the page never moved"
        assert not await eval_js(iid, "return window.__wrapperClicked || 0;")
