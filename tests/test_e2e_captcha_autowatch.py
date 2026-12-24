"""T-26615 E2E - every browser is watched for a captcha with no tool call, a widget
that shows up late is still clicked, and an idle tab costs next to nothing (real
Chrome).

The defect: the monitor was started only by ``enable_captcha_auto_click``, so after
``spawn_browser`` + ``navigate`` to a Turnstile page nothing was clicked. These nodes
never call it. The widgets are the providers' own test widgets, as in
``tests/test_captcha_integration.py`` (``classify`` needs the provider's https host,
so a page of our own cannot stand in for one); the page here inserts the widget AFTER
the page has been quiet for a while, which is what a real site does on a route
change, a timed prompt or a form step.

The safety poll is set so far off (``captcha_clicker.IDLE_POLL``) that it cannot
find the widget: what finds it is what Chrome says (``Page.frameNavigated`` on the
tab, or the tab's discovery by the loop), which is the claim. The click budget is
generous (a loaded CI runner, not the 1 s of the load-time nodes).

These nodes need the open internet and a browser, so they are ``integration``; a
provider that cannot be reached skips its node. The idle-cost node needs neither.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import http.server
import threading

import pytest

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import captcha_clicker
from stealth_chrome_devtools_mcp.settings import get_settings
from test_captcha_integration import (
    READY_PROBE,
    WIDGETS,
    _browser,
    _epoch_ms,
    _wait_for_click,
    _wait_for_token,
)

pytestmark = integration_pytestmark()

#: How long the page stays blank before it inserts the widget: well past one
#: ``COLD_TICK`` and the first scan, and past what a poll would have been.
QUIET_SECONDS = 4.0
#: From the checkbox becoming clickable to the click that counted. A loaded runner
#: is slower than the 1 s the load-time nodes hold; this is the order of what the
#: tab's own events cost, not the tolerance of a missed one.
LATE_CLICK_BUDGET_S = 2.5
#: A safety poll that never comes inside a node.
NO_POLL = 3600.0

LATE_PAGE = """<!DOCTYPE html>
<html>
<head>
  <script>const FRAME_MATCH = {match};</script>
  {probe}
</head>
<body>
  <div id="result"></div>
  <script>
    function onSuccess(token) {{
      window.__passed = Date.now();
      document.getElementById('result').textContent = 'CAPTCHA_PASSED';
    }}
    setTimeout(() => {{
      const box = document.createElement('div');
      box.className = '{container}';
      box.setAttribute('data-sitekey', '{key}');
      box.setAttribute('data-callback', 'onSuccess');
      box.setAttribute('data-before-interactive-callback', 'markReady');
      document.body.appendChild(box);
      const script = document.createElement('script');
      script.src = '{script}';
      script.async = true;
      document.body.appendChild(script);
    }}, {delay_ms});
  </script>
</body>
</html>
"""


def _late_page(kind: str, delay_s: float) -> bytes:
    script, container, key, match, _field = WIDGETS[kind]
    return LATE_PAGE.format(
        match=match,
        probe=READY_PROBE,
        container=container,
        key=key,
        script=script,
        delay_ms=int(delay_s * 1000),
    ).encode()


@pytest.fixture(autouse=True)
def _watch_every_browser(monkeypatch):
    """These nodes are about the watcher the product starts by itself, at its
    default: a developer's own opt-out in the environment must not skip it."""
    monkeypatch.delenv("STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK", raising=False)
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", NO_POLL)
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture(scope="module")
def pages():
    """A local server answering ``/<kind>`` with that widget's LATE page."""
    routes = {f"/{kind}": _late_page(kind, QUIET_SECONDS) for kind in WIDGETS}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = routes.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


async def _clicked_in_budget(iid: str, kind: str) -> float:
    """Wait for the widget's click and its token; answer ms from ready to click."""
    field = WIDGETS[kind][4]
    clicks = await _wait_for_click(iid, kind)
    assert clicks, f"{kind}: nothing clicked a widget inserted late"
    assert await _wait_for_token(iid, field), f"{kind}: the click passed nothing"
    ready = await eval_js(iid, "return window.__ready;")
    assert ready, f"{kind}: the page never marked its checkbox ready"
    click_ms = max(0.0, _epoch_ms(clicks[-1]) - float(ready))
    assert click_ms <= LATE_CLICK_BUDGET_S * 1000, (
        f"{kind}: the click came {click_ms:.0f} ms after the checkbox was ready, "
        f"over the {LATE_CLICK_BUDGET_S:g} s budget: {clicks}"
    )
    return click_ms


@pytest.mark.parametrize("kind", ["turnstile", "hcaptcha"])
async def test_a_widget_inserted_late_is_clicked_with_no_enable_call(
    tmp_path, pages, kind, record_property
):
    async with _browser(tmp_path, kind) as iid:
        assert (await get_fn("get_captcha_status")(instance_id=iid))["active"]
        await get_fn("navigate")(instance_id=iid, url=f"{pages}/{kind}")
        click_ms = await _clicked_in_budget(iid, kind)
        record_property(f"captcha_late_{kind}_click_ms", round(click_ms))


async def test_a_tab_opened_later_with_a_widget_is_clicked(
    tmp_path, pages, record_property
):
    """A tab the monitor has not met (a popup, a link in a new tab) is found by the
    loop's own look at the tab list, with no event, and then watched."""
    kind = "hcaptcha"
    async with _browser(tmp_path, kind) as iid:
        await get_fn("navigate")(instance_id=iid, url="about:blank")
        await asyncio.sleep(2.0)  # the first tab is scanned, then quiet
        opened = await get_fn("new_tab")(instance_id=iid, url=f"{pages}/{kind}")
        # The page tools read the instance's active tab: make it the new one.
        assert await get_fn("switch_tab")(instance_id=iid, tab_id=opened["tab_id"])
        click_ms = await _clicked_in_budget(iid, kind)
        record_property(f"captcha_new_tab_{kind}_click_ms", round(click_ms))


#: What an idle tab may be sent in a window of ``IDLE_WINDOW_S`` at the real
#: constants. Before T-26615 it was a ``Page.getFrameTree`` and a
#: ``Target.getTargets`` every 0.25 s: 462 sends a minute, 77 in this window.
IDLE_WINDOW_S = 10.0
IDLE_SEND_BUDGET = 20


@contextlib.asynccontextmanager
async def _counting_sends(monkeypatch):
    """Count the CDP the watcher sends, by method (the command is a generator
    that is consumed by the send, so it is re-yielded)."""
    counts: collections.Counter[str] = collections.Counter()
    real = captcha_clicker._send

    async def tee(tab, command, session_id=None):
        first = next(command)
        counts[first["method"]] += 1

        def again():
            result = yield first
            try:
                command.send(result)
            except StopIteration as done:
                return done.value

        return await real(tab, again(), session_id)

    monkeypatch.setattr(captcha_clicker, "_send", tee)
    yield counts


async def test_an_idle_tab_costs_next_to_nothing(tmp_path, monkeypatch):
    """No safety poll is switched off here: the real constants, so the cost is the
    one a user pays (``IDLE_POLL`` is 3 s: ~3 polls in the window)."""
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 3.0)
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    async with _counting_sends(monkeypatch) as counts:
        spawned = await spawn(
            headless=True, user_data_dir=str(tmp_path / "idle"), **sandbox_kwargs()
        )
        iid = spawned["instance_id"]
        try:
            await get_fn("navigate")(instance_id=iid, url="about:blank")
            await asyncio.sleep(1.5)  # the first scan and its arming
            counts.clear()
            await asyncio.sleep(IDLE_WINDOW_S)
            total = sum(counts.values())
            assert total <= IDLE_SEND_BUDGET, (
                f"{total} CDP sends from an idle watcher in {IDLE_WINDOW_S:g} s "
                f"(before T-26615: ~77): {dict(counts)}"
            )
            # Nothing that wakes a page or changes its throttling: the frame list and
            # the page look for a box IN the page (one read, in the package's own
            # isolated world; nothing is attached, enabled or emulated).
            assert set(counts) <= {
                "Page.getFrameTree",
                "Target.getTargets",
                "Runtime.evaluate",
            }, counts
        finally:
            await close(instance_id=iid)


#: Cloudflare's documented test key for an INVISIBLE widget (always passes).
INVISIBLE_PAGE = b"""<!DOCTYPE html><html><body>
<div class="cf-turnstile" data-sitekey="1x00000000000000000000BB"></div>
<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async></script>
</body></html>"""
#: Measured on headless Chrome 158: this key's iframe is measurable, on screen and
#: holds a token at once, so it is solved: cold, one poll of 8 sends every 3 s (24 in
#: ``IDLE_WINDOW_S``), against ~235 for a tab kept hot. NOT one of the review's M1
#: shapes (the old code was as cheap here); the display:none / zero-size shape needs
#: a configuration these test keys do not produce, and is pinned in
#: ``tests/test_captcha_idle_watch.py``. A guard for the real page, not a RED node.
PARKED_SEND_BUDGET = 60


async def test_a_page_holding_an_invisible_turnstile_stays_cheap(
    tmp_path, monkeypatch, record_property
):
    """An invisible Turnstile, for the life of the page, costs one poll per 3 s."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(INVISIBLE_PAGE)

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 3.0)
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    try:
        async with _counting_sends(monkeypatch) as counts:
            spawned = await spawn(
                headless=True, user_data_dir=str(tmp_path / "inv"), **sandbox_kwargs()
            )
            iid = spawned["instance_id"]
            try:
                await get_fn("navigate")(
                    instance_id=iid, url=f"http://127.0.0.1:{server.server_port}/"
                )
                await asyncio.sleep(captcha_clicker.PARK_AFTER + 3.0)
                counts.clear()
                await asyncio.sleep(IDLE_WINDOW_S)
                total = sum(counts.values())
                record_property("captcha_invisible_sends_per_10s", total)
                record_property("captcha_invisible_by_method", str(dict(counts)))
                assert total <= PARKED_SEND_BUDGET, (
                    f"{total} CDP sends in {IDLE_WINDOW_S:g} s from a tab holding an "
                    f"invisible widget: {dict(counts)}"
                )
            finally:
                await close(instance_id=iid)
    finally:
        server.shutdown()
        server.server_close()
