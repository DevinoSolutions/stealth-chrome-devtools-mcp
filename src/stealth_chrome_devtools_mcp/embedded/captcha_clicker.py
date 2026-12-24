"""Automatic captcha checkbox clicker.

Detects Cloudflare Turnstile, Google reCAPTCHA v2, and hCaptcha checkbox frames
on the page, and clicks their checkboxes via ``Input.dispatchMouseEvent`` -- a
trusted coordinate click, the same as a human. Does NOT solve challenges (image
puzzles, sliders): the click initiates the check, and the captcha provider
decides whether to pass or escalate based on fingerprint and reputation. A plain
"I'm not a robot" box IN the page, or an element the user's rules file names, is
a hit of its own kind found by ``captcha_checkbox`` and clicked by this same loop.

**How a widget is found.** Through the browser, not the page. A provider widget
is a cross-origin iframe, so Chrome lists it as an ``iframe`` target with its
parent frame (``Target.getTargets``; an in-process frame comes from
``Page.getFrameTree`` instead). Its real URL says which provider it is, and
``DOM.getFrameOwner`` + ``DOM.getBoxModel`` say where its ``<iframe>`` element
sits in the viewport. That works where a page script cannot: real Turnstile
puts its iframe in a CLOSED shadow root, which ``querySelectorAll`` never sees
(2.1.60 detected only through the page and so never clicked a real Turnstile).
Neither call resets the session's node ids, unlike ``DOM.getDocument`` (F-884).

Only widgets whose iframe is a direct child of the tab's top document are
clicked: a box model of an element inside another frame is in that frame's
coordinates, so a click computed from it would land somewhere else.

**How fast.** A scan is a handful of CDP calls of 1-30 ms in all (measured), so
the default interval is ``DEFAULT_INTERVAL`` (0.25 s), and a widget that is not
due yet does not wait for the next scan: the loop sleeps only until the earliest
one is due. ``tests/test_captcha_integration.py`` measures, against each
provider's real widget, how long after the checkbox became clickable the click
that counted came, and fails above its ``CLICK_BUDGET_S``.

**Always on, and cheap while nothing is there.** A browser is watched from the
moment it is usable, with no tool call (``captcha_autostart``; the
``no_captcha_auto_click`` setting opts out), so a widget that shows up 30 s in, on a
route change or in a popup is clicked like one there at load (a tab a person opens
by hand is seen once a tool refreshes the tab list). Scanning every tab every 0.25 s
cost 462 CDP sends per idle tab per minute (measured): ``captcha_watch`` leaves a
tab with no widget alone, Chrome's events say when to look, and a poll
(``IDLE_POLL``) finds what an event missed. A tab with a widget that can be clicked
is scanned every sweep; one whose widgets cannot be yet (off screen, no box,
covered, or moved by the page) is parked: a light look every ``PARK_POLL``.

**When it clicks.** Nothing outside a widget's frame says when its checkbox starts
taking clicks (an iframe target's title stays its URL, and a cross-origin frame's
``load`` is not the parent's event). Measured (Windows, Chrome 157, the test keys):
the monitor first sees a reCAPTCHA frame up to 274 ms before its ``load``; ONE
click 47-194 ms after ``load``, or 158 ms before it, passed every time, one 341 ms
before it did not. So a reCAPTCHA frame is first clicked once it is
``FIRST_CLICK_AGE`` old; hCaptcha drops a click that is too early as well (18 ms
before ``load`` gave no token, 19 ms after it passed), so its first click waits for
a 0.15 s-old frame; Turnstile takes the first click at once.

reCAPTCHA checks with Google for 1.9-4.1 s (measured) before its token arrives, so a
widget is clicked AGAIN only when still unsolved ``RETRY_AFTER`` seconds after the
last click, and at most ``MAX_ATTEMPTS`` times. Turnstile retries sooner: a real
one can show "Verifying..." before its checkbox, and a click during that does
nothing.

**Whether a click took.** A first click can still be dropped (the 2.1.61 publish
gate, macOS/ARM64: an hCaptcha click 70 ms after its frame's ``load`` gave no
token). So for reCAPTCHA and hCaptcha the monitor reads the checkbox element
(``CHECKBOX_STATE_JS``, in the package's isolated world of the widget's frame,
``page_natives.frame_world``, through the frame's own flattened session when it is
out of process): a click that took marks it busy within 0.1 s (measured), and
nothing is clicked while it is busy or not there yet (for at most
``ABSENT_GRACE``); one still idle ``DROPPED_AFTER`` after the FIRST click, never
having gone busy, is retried then, once. A read is advisory: one that fails or
takes longer than ``STATE_WAIT`` leaves the timers in charge. Nothing is clicked on
a tab while a reCAPTCHA or hCaptcha puzzle is showing.

**Where it clicks.** A trusted click lands on whatever is on top at that
point, so before the press ``DOM.getNodeForLocation`` must answer the widget's
own ``<iframe>`` (or, for an in-process frame, a node inside it). It takes
DOCUMENT coordinates, the viewport point plus the scroll (measured: at the
viewport point of a scrolled page it found nothing). A widget under a sticky
header, a cookie banner or a modal is left alone until it is clear. The
checkbox offset scales with a CSS ``transform: scale()`` on the widget, read
off its box's quad against its layout width.

Tabs are scanned concurrently, each in a task of its own, and a sweep waits for the
scans it started at most ONE INTERVAL (``SWEEP_WAIT`` caps it): a tab whose renderer
is stuck is not scanned again until its last scan ends, and holds up no other tab by
more than that. The wait counts as the sweep's sleep, so ``interval`` is the time
from one sweep's start to the next (T-24024: waiting ``SWEEP_WAIT`` and then
sleeping an interval put a widget 1.25 s from its first sight).
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, TypeVar, cast
from urllib.parse import parse_qs, urlsplit

from nodriver import Browser, Tab, cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    captcha_checkbox,
    captcha_watch,
    page_natives,
    tab_open,
)
from stealth_chrome_devtools_mcp.embedded.captcha_geometry import (
    CaptchaHit,
    ScanResult,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator, Sequence

    from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager

    #: Lists the browser's targets for a scan of one tab (``_provider_frames``).
    TargetLister = Callable[[Tab], Awaitable[Sequence[cdp.target.TargetInfo]]]

#: The tool section the three captcha tools register under, and the one name
#: ``--disable-captcha`` puts in ``DISABLED_SECTIONS``: a disabled section also
#: starts no watcher (``captcha_autostart``).
SECTION = "captcha"

SUPPORTED_TYPES = ("turnstile", "recaptcha-v2", "hcaptcha", *captcha_checkbox.TYPES)

#: A provider frame that is a puzzle shown AFTER a checkbox click, not a checkbox.
CHALLENGE = "challenge"

#: Pixels of random jitter either way, so the click is not the same point twice.
JITTER_PX = 3

#: Bound on every CDP send, so a broken tab cannot hang the scan loop.
SEND_TIMEOUT = 5.0

#: The most one sweep waits for its tabs' scans, whatever the interval (a sweep
#: waits at most one interval, so this only bites above 1 s); a scan still
#: running then finishes in the background, and its tab is scanned again by the
#: first sweep that starts after it has ended.
SWEEP_WAIT = 1.0

#: How old a widget's frame must be before its FIRST click (module docstring).
FIRST_CLICK_AGE: dict[str, float] = {
    "turnstile": 0.0,
    "recaptcha-v2": 0.3,
    "hcaptcha": 0.15,
    **captcha_checkbox.FIRST_CLICK_AGE,
}

#: A widget still unsolved this long after a click is clicked again...
RETRY_AFTER: dict[str, float] = {
    "turnstile": 1.5,
    "recaptcha-v2": 6.0,
    "hcaptcha": 6.0,
    **captcha_checkbox.RETRY_AFTER,
}
#: ...but never more than this many times in all.
MAX_ATTEMPTS = 5

#: A widget whose checkbox is still idle this long after a click, never having
#: gone busy, dropped that click (a busy mark came 95-97 ms after one that
#: took), so it is clicked again now instead of after ``RETRY_AFTER``.
DROPPED_AFTER = 0.5

_RNG = random.SystemRandom()

_T = TypeVar("_T")

MIN_INTERVAL = 0.1
MAX_INTERVAL = 30.0
DEFAULT_INTERVAL = 0.25

#: How often a tab nobody has seen a provider frame on is scanned anyway, in case
#: Chrome's event for one never came (``captcha_watch``): the most a missed event
#: costs. An interval above it (``enable_captcha_auto_click``) wins.
IDLE_POLL = 3.0
#: While every tab is quiet, how often the loop wakes to look for a tab it has not
#: met (a local list, no CDP), so a tab opened later is found within this long.
COLD_TICK = 0.5
#: How often a tab whose widgets cannot be clicked YET (off screen, no box model,
#: covered, held) is looked at once the newest has waited ``PARK_AFTER``: scrolling
#: raises no CDP event, so only a poll sees a widget come into view. Until then the
#: tab stays hot: Turnstile's iframe is seen before its checkbox is on screen.
PARK_POLL = 1.0
PARK_AFTER = 3.0
#: Clicks in a row the page moved from under the cursor before the widget is held
#: for ``PARK_POLL`` (a page that never stops scrolling).
MAX_MOVES = 3

_RECAPTCHA_HOSTS = frozenset(
    {"www.google.com", "google.com", "www.recaptcha.net", "recaptcha.net"}
)
_RECAPTCHA_PATHS = {
    "/recaptcha/api2/anchor": "recaptcha-v2",
    "/recaptcha/enterprise/anchor": "recaptcha-v2",
    "/recaptcha/api2/bframe": CHALLENGE,
    "/recaptcha/enterprise/bframe": CHALLENGE,
}
_HCAPTCHA_FRAMES = {"checkbox": "hcaptcha", "challenge": CHALLENGE}

#: The object group every remote object a scan creates goes into, released at
#: the end of each scan so the page's heap does not grow with the monitor.
_OBJECT_GROUP = "stealth-captcha-scan"

#: Called ON the widget's ``<iframe>`` element: does its widget hold a response
#: token yet? Climbs out of shadow roots (Turnstile's is closed, but the element
#: handed in by ``DOM.resolveNode`` is already inside it) and then up a few
#: ancestors to the first one holding a response field, which every provider
#: renders next to its iframe.
SOLVED_JS = r"""
function () {
  let node = this;
  for (let root = node.getRootNode(); root && root.host; root = node.getRootNode()) {
    node = root.host;
  }
  const selector = 'input[name*="response"], textarea[name*="response"]';
  for (let scope = node.parentElement, depth = 0; scope && depth < 5;
       scope = scope.parentElement, depth += 1) {
    const fields = scope.querySelectorAll(selector);
    if (fields.length) {
      return Array.from(fields).some((f) => (f.value || '').length > 0);
    }
  }
  return false;
}
"""


#: The checkbox element inside each provider's checkbox frame. Turnstile has
#: none to read: its checkbox is in a closed shadow root of its own frame.
CHECKBOX_SELECTORS: dict[str, str] = {
    "recaptcha-v2": "#recaptcha-anchor",
    "hcaptcha": "#checkbox",
}

#: Run in an isolated world of the checkbox frame. A click that took marks its
#: checkbox busy until the token or a puzzle comes (measured on the real demos:
#: hCaptcha ``aria-busy`` 97 ms after the click until 2.0 s, reCAPTCHA
#: ``aria-disabled`` 95 ms after it until 1.2 s); one that was dropped leaves
#: it idle.
CHECKBOX_STATE_JS = """(() => {
  const box = document.querySelector('SELECTOR');
  if (!box) return 'absent';
  if (box.getAttribute('aria-checked') === 'true') return 'checked';
  if (box.getAttribute('aria-busy') === 'true'
      || box.getAttribute('aria-disabled') === 'true') return 'busy';
  return 'idle';
})()"""
CHECKBOX_STATES = frozenset({"absent", "checked", "busy", "idle"})

#: The most a checkbox read may take: it comes before the click, so a frame that
#: is slow to answer must not hold the click up. Past it, the timers decide.
STATE_WAIT = 0.5

#: How long a missing checkbox element holds a widget's first click back. Past
#: it the timers decide, so a provider that renamed its checkbox is still clicked.
ABSENT_GRACE = 3.0


def classify(url: str) -> str | None:
    """What a frame loaded from ``url`` is: a ``SUPPORTED_TYPES`` checkbox,
    ``CHALLENGE`` (a puzzle on screen after a click), or ``None``.

    Decided by the frame's REAL URL, which the page cannot fake: an attacker's
    iframe in a ``<div class="cf-turnstile">`` is ``None`` here.
    """
    parts = urlsplit(url)
    if parts.scheme != "https":
        return None
    host = (parts.hostname or "").lower()
    if host == "challenges.cloudflare.com":
        return "turnstile" if "/turnstile/" in parts.path else None
    if host in _RECAPTCHA_HOSTS:
        kind = _RECAPTCHA_PATHS.get(parts.path)
        if kind == "recaptcha-v2" and parse_qs(parts.query).get("size") == [
            "invisible"
        ]:
            return None  # the badge of an invisible reCAPTCHA has no checkbox
        return kind
    if host == "hcaptcha.com" or host.endswith(".hcaptcha.com"):
        (frame, *_) = parse_qs(parts.fragment).get("frame", [""])
        return _HCAPTCHA_FRAMES.get(frame)
    return None


async def _send(
    tab: Tab,
    command: Generator[dict[str, object], dict[str, object], _T],
    session_id: str | None = None,
) -> _T:
    """``command`` on ``tab``, or on the flattened session ``session_id`` of one
    of its out-of-process frames (sent over ``tab``'s own connection)."""
    async with asyncio.timeout(SEND_TIMEOUT):
        if session_id is None:
            return await tab.send(command)
        return await tab.send(command, sessionId=session_id)


async def checkbox_state(
    tab: Tab, kind: str, session: str | None, context: cdp.runtime.ExecutionContextId
) -> str | None:
    """``CHECKBOX_STATE_JS``'s answer for a ``kind`` widget's frame, or None
    when the frame did not give one."""
    answer, thrown = await _send(
        tab,
        cdp.runtime.evaluate(
            CHECKBOX_STATE_JS.replace("SELECTOR", CHECKBOX_SELECTORS[kind]),
            context_id=context,
            return_by_value=True,
            silent=True,
        ),
        session,
    )
    if thrown is not None or answer.value not in CHECKBOX_STATES:
        return None
    return cast("str", answer.value)


async def _read_state(tab: Tab, hit: CaptchaHit, widget: _Widget) -> str | None:
    """Read ``hit``'s checkbox in the package's isolated world of its frame.

    An in-process frame (same site as the page) is a frame of ``tab``; an
    out-of-process one is a target of its own, attached to ONCE (flattened, over
    ``tab``'s connection) and its session kept on the widget the moment it
    exists. An attach that fails or is cut short marks the widget unreadable, so
    a slow frame is not attached to again on every sweep. No domain is enabled
    in that session: nodriver hands a child session's events to the tab's own
    handlers, so enabling one would mix the frame's events into the page's.
    """
    frame = cdp.page.FrameId(hit.frame_id)
    if widget.session is None:
        try:
            context = await page_natives.frame_world(tab, frame)
            return await checkbox_state(tab, hit.type, None, context)
        except ProtocolException:
            pass  # not a frame of this target: an out-of-process one
        try:
            session = await tab.send(
                cdp.target.attach_to_target(
                    cdp.target.TargetID(hit.frame_id), flatten=True
                )
            )
        except BaseException:
            widget.readable = False
            raise
        widget.session = str(session)
    context = await page_natives.frame_world(tab, frame, widget.session)
    return await checkbox_state(tab, hit.type, widget.session, context)


async def _no_targets(_tab: Tab) -> Sequence[cdp.target.TargetInfo]:
    """The answer of a scan that has no out-of-process frame to look for: none."""
    return ()


async def _own_targets(tab: Tab) -> Sequence[cdp.target.TargetInfo]:
    """Every target of the browser, asked for through ``tab``."""
    return await _send(tab, cdp.target.get_targets())


async def _provider_frames(
    tab: Tab, targets: TargetLister = _own_targets
) -> tuple[list[tuple[str, str, str]], bool]:
    """``(kind, frame_id, url)`` of every provider frame that is a direct child
    of ``tab``'s top document, and whether any of them is out of process.

    *targets* lists the browser's targets (browser-wide, and the only place an
    out-of-process frame shows): a sweep hands every tab ONE shared answer, and a
    scan that knows of no such frame hands none.
    """
    tree = await _send(tab, cdp.page.get_frame_tree())
    main = str(tree.frame.id_)
    urls: dict[str, str] = {}
    for child in tree.child_frames or []:
        urls[str(child.frame.id_)] = child.frame.url + (child.frame.url_fragment or "")
    out_of_process: set[str] = set()
    for info in await targets(tab):
        if info.type_ == "iframe" and str(info.parent_frame_id) == main:
            urls[str(info.target_id)] = info.url
            out_of_process.add(str(info.target_id))
    frames = [
        (kind, frame_id, url)
        for frame_id, url in urls.items()
        if (kind := classify(url)) is not None
    ]
    return frames, any(frame_id in out_of_process for _, frame_id, _ in frames)


async def _solved(tab: Tab, backend_node_id: cdp.dom.BackendNodeId) -> bool:
    remote = await _send(
        tab,
        cdp.dom.resolve_node(
            backend_node_id=backend_node_id, object_group=_OBJECT_GROUP
        ),
    )
    if remote.object_id is None:
        return False
    answer, thrown = await _send(
        tab,
        cdp.runtime.call_function_on(
            SOLVED_JS,
            object_id=remote.object_id,
            return_by_value=True,
            silent=True,
        ),
    )
    return thrown is None and answer.value is True


async def scan(
    tab: Tab,
    targets: TargetLister = _own_targets,
    known: captcha_watch.Known | None = None,
) -> ScanResult:
    """``_scan_frames``' provider hits plus the boxes IN the page
    (``captcha_checkbox``: an addition, so one it cannot read costs the providers
    nothing)."""
    result = await _scan_frames(tab, targets, known)
    try:
        result.hits.extend(await captcha_checkbox.find(tab, _send))
    except Exception as err:  # whatever fails it must not cost a provider its click
        if isinstance(err, ProtocolException) and err.code == _SESSION_GONE:
            raise
        debug_logger.log_debug("captcha_clicker", "scan", f"no page read: {err!r}")
    return result


async def _scan_frames(
    tab: Tab,
    targets: TargetLister,
    known: captcha_watch.Known | None,
) -> ScanResult:
    """Every provider frame on ``tab``: its checkboxes and whether a puzzle shows.
    *targets* is ``_provider_frames``'s. Given *known* (a parked tab's frames) it
    only measures them: no frame tree, no target list, no ``SOLVED_JS`` in the page."""
    if known is None:
        frames, out_of_process = await _provider_frames(tab, targets)
    else:
        frames, out_of_process = list(known.frames), known.out_of_process
    result = ScanResult(out_of_process=out_of_process, frames=frames)
    if not frames:
        return result
    metrics = await _send(tab, cdp.page.get_layout_metrics())
    viewport = metrics[4]  # cssVisualViewport: CSS px, as the box model is
    try:
        for kind, frame_id, url in frames:
            try:
                backend_node_id, _ = await _send(
                    tab, cdp.dom.get_frame_owner(cdp.page.FrameId(frame_id))
                )
                box = await _send(
                    tab, cdp.dom.get_box_model(backend_node_id=backend_node_id)
                )
            except ProtocolException:
                # Detached since the listing, or not laid out yet (Chrome:
                # "Could not compute box model"): this frame only, this scan only.
                if kind != CHALLENGE:
                    result.unmeasured.append(frame_id)
                continue
            xs, ys = box.content[0::2], box.content[1::2]
            width, height = max(xs) - min(xs), max(ys) - min(ys)
            hit = CaptchaHit(
                type=kind,
                frame_id=frame_id,
                iframe_x=min(xs),
                iframe_y=min(ys),
                iframe_width=width,
                iframe_height=height,
                src=url,
                already_checked=False,
                viewport_width=viewport.client_width,
                viewport_height=viewport.client_height,
                owner_node_id=int(backend_node_id),
                scroll_x=viewport.page_x,
                scroll_y=viewport.page_y,
                scale=width / box.width if box.width > 0 and width > 0 else 1.0,
            )
            if kind == CHALLENGE:
                result.challenge_showing = result.challenge_showing or hit.visible()
                continue
            # Asked whatever ``on_screen`` says: a solved widget scrolled out of
            # view that read as unsolved would keep its tab hot for good.
            if known is None and await _solved(tab, backend_node_id):
                hit = replace(hit, already_checked=True)
            result.hits.append(hit)
    finally:
        if known is None:
            await _send(tab, cdp.runtime.release_object_group(_OBJECT_GROUP))
    return result


async def _lands_on(
    tab: Tab, hit: CaptchaHit, cx: float, cy: float, scroll: tuple[float, float]
) -> bool:
    """Whether a click at viewport point ``(cx, cy)`` reaches ``hit``'s widget: the
    ``DOM.getNodeForLocation`` answer (DOCUMENT coordinates, so the page's *scroll*
    is added) is its own ``<iframe>``, or a node inside it; for a box in the page,
    what the page itself answers at that point (``captcha_checkbox.lands_on``)."""
    if hit.type in captcha_checkbox.TYPES:
        return await captcha_checkbox.lands_on(tab, hit, (cx, cy), scroll, _send)
    try:
        node, frame_id, _ = await _send(
            tab,
            cdp.dom.get_node_for_location(
                x=round(cx + scroll[0]), y=round(cy + scroll[1])
            ),
        )
    except ProtocolException:
        return False  # "No node found at given location"
    return int(node) == hit.owner_node_id or str(frame_id) == hit.frame_id


async def aim(tab: Tab, hit: CaptchaHit) -> tuple[float, float] | None:
    """Where to click ``hit``'s checkbox (with jitter), or None when something
    else is on top there and a click would land on it instead."""
    base_x, base_y = hit.checkbox_point()
    cx = round(base_x + _RNG.uniform(-JITTER_PX, JITTER_PX), 1)
    cy = round(base_y + _RNG.uniform(-JITTER_PX, JITTER_PX), 1)
    if await _lands_on(tab, hit, cx, cy, (hit.scroll_x, hit.scroll_y)):
        return cx, cy
    return None


class PageMoved(Exception):  # noqa: N818  PERMANENT(not an error: the page changed under the cursor, so nothing was pressed)
    """The page scrolled or shifted between ``aim`` and the press."""


async def press(tab: Tab, cx: float, cy: float, hit: CaptchaHit | None = None) -> None:
    """A trusted mouse move, press and release at ``(cx, cy)``. The release is
    sent even when the press fails or is cancelled, so the tab is never left
    with its left button held down. Given the *hit* it aimed at, the hit test
    runs again once the mouse has moved (the 50 ms before the press is time for a
    scroll or a layout shift) and ``PageMoved`` is raised, nothing pressed, when
    the point no longer reaches it."""
    await _send(
        tab,
        cdp.input_.dispatch_mouse_event(
            "mouseMoved",
            x=cx,
            y=cy,
            button=cdp.input_.MouseButton("none"),
            buttons=0,
            click_count=0,
        ),
    )
    await asyncio.sleep(0.05)
    if hit is not None:
        now = (await _send(tab, cdp.page.get_layout_metrics()))[4]  # as scan() reads
        if not await _lands_on(tab, hit, cx, cy, (now.page_x, now.page_y)):
            raise PageMoved
    try:
        await _send(
            tab,
            cdp.input_.dispatch_mouse_event(
                "mousePressed",
                x=cx,
                y=cy,
                button=cdp.input_.MouseButton("left"),
                buttons=1,
                click_count=1,
            ),
        )
        await asyncio.sleep(0.02)
    finally:
        await _send(
            tab,
            cdp.input_.dispatch_mouse_event(
                "mouseReleased",
                x=cx,
                y=cy,
                button=cdp.input_.MouseButton("left"),
                buttons=0,
                click_count=1,
            ),
        )


def _entry(hit: CaptchaHit, cx: float, cy: float) -> dict[str, object]:
    return {
        "type": hit.type,
        "clicked_at": {"x": cx, "y": cy},
        "src": hit.src,
        **captcha_checkbox.describe(hit),
    }


def _tab_key(tab: Tab) -> str:
    target = getattr(tab, "target", None)
    return str(getattr(target, "target_id", None) or id(tab))


_MAX_CLICK_LOG = 100

#: Chrome's answer to a command for a target that no longer exists ("Session
#: with given id not found"), measured on a tab nodriver kept after its close.
_SESSION_GONE = -32001


@dataclass
class _Widget:
    """What the monitor knows of one widget (one frame of one tab)."""

    first_seen: float  # time.monotonic()
    clicks: int = 0
    last_click: float = 0.0  # time.monotonic() of the latest
    #: Whether the checkbox was seen busy (or checked) since the last click.
    took: bool = False
    #: The flattened session its out-of-process frame was attached to, once.
    session: str | None = None
    #: False once attaching to its frame failed: read no more, the timers decide.
    readable: bool = True
    #: Clicks in a row the page moved from under (``PageMoved``); until when it is
    #: left alone after ``MAX_MOVES`` of them (``time.monotonic()``).
    moved: int = 0
    hold_until: float = 0.0
    #: The click record of its latest click, whose ``state`` later scans settle.
    entry: dict[str, object] | None = None

    def due_at(self, kind: str, state: str | None = None) -> float | None:
        """When (``time.monotonic()``) this widget may next be clicked; None
        while its checkbox is busy or absent, and once it has had
        ``MAX_ATTEMPTS``. ``state`` None (unreadable) leaves the timers alone."""
        if state in ("busy", "checked"):
            self.took = True
        if state in ("busy", "checked", "absent"):
            return None
        if self.clicks == 0:
            return self.first_seen + FIRST_CLICK_AGE[kind]
        if self.clicks >= MAX_ATTEMPTS:
            return None
        if state == "idle" and not self.took and self.clicks == 1:
            # Once: a busy mark later than DROPPED_AFTER (a slow machine) or a
            # provider that stopped setting one must not become 5 quick clicks.
            return self.last_click + DROPPED_AFTER
        return self.last_click + RETRY_AFTER[kind]


class CaptchaMonitor:
    """Per-instance background scan loop that clicks the captchas it finds."""

    def __init__(self, interval: float = DEFAULT_INTERVAL) -> None:
        self._default_interval = interval
        self._monitors: dict[str, asyncio.Task[None]] = {}
        self._intervals: dict[str, float] = {}
        self._click_log: dict[str, list[dict[str, object]]] = {}
        #: Per instance, per ``(tab key, frame id)``.
        self._widgets: dict[str, dict[tuple[str, str], _Widget]] = {}
        #: Per instance: the earliest ``due_at`` among widgets the last sweep
        #: left unclicked, so the loop wakes for it instead of a whole interval.
        self._next_due: dict[str, float] = {}
        #: Per instance: set when a scan that ended after its sweep moved on notes
        #: an earlier ``due_at``, so the loop's sleep is shortened for it.
        self._wake: dict[str, asyncio.Event] = {}
        #: Per instance, per tab key: the scan of that tab still running.
        self._scans: dict[str, dict[str, asyncio.Task[set[str] | None]]] = {}
        #: Per instance: which tabs are hot or cold, and the listeners that say so.
        self._watches: dict[str, captcha_watch.InstanceWatch] = {}

    def start(
        self,
        instance_id: str,
        browser_manager: BrowserManager,
        interval: float | None = None,
    ) -> None:
        """Begin (or restart, with a new interval) scanning ``instance_id``."""
        self.stop(instance_id)
        self._intervals[instance_id] = (
            self._default_interval if interval is None else interval
        )
        self._monitors[instance_id] = asyncio.create_task(
            self._loop(instance_id, browser_manager)
        )

    def stop(self, instance_id: str) -> bool:
        """Stop scanning ``instance_id``; the click history stays readable."""
        task = self._monitors.pop(instance_id, None)
        self._intervals.pop(instance_id, None)
        # An Event belongs to the first loop that waits on it: a start() under a
        # new loop (a test, a restarted backend loop) gets a new one.
        self._wake.pop(instance_id, None)
        if (watch := self._watches.pop(instance_id, None)) is not None:
            watch.close()
        for running in self._scans.pop(instance_id, {}).values():
            running.cancel()
        if task is None:
            return False
        task.cancel()
        return True

    def status(self, instance_id: str) -> dict[str, object]:
        return {
            "active": instance_id in self._monitors,
            "clicks": list(self._click_log.get(instance_id, [])),
            "interval": self._intervals.get(instance_id),
        }

    def cleanup(self, instance_id: str) -> None:
        """Stop and forget everything about ``instance_id``."""
        self.stop(instance_id)
        self._widgets.pop(instance_id, None)
        self._next_due.pop(instance_id, None)
        self._wake.pop(instance_id, None)
        self._click_log.pop(instance_id, None)

    @staticmethod
    async def _state(tab: Tab, hit: CaptchaHit, widget: _Widget) -> str | None:
        """The checkbox state of ``hit``'s widget, or None (the timers decide):
        no readable checkbox (Turnstile), no attempt left, an absent one past
        ``ABSENT_GRACE``, or a frame that did not answer within ``STATE_WAIT``."""
        if (
            hit.type not in CHECKBOX_SELECTORS
            or not widget.readable
            or widget.clicks >= MAX_ATTEMPTS
        ):
            return None
        try:
            async with asyncio.timeout(STATE_WAIT):
                state = await _read_state(tab, hit, widget)
        except Exception as err:  # noqa: BLE001  PERMANENT(the state is advisory: any failed read leaves the timers in charge)
            if isinstance(err, ProtocolException) and err.code == _SESSION_GONE:
                widget.session = None  # its frame's target went: attach anew
            debug_logger.log_debug(
                "captcha_clicker", "state", f"unread: {type(err).__name__}"
            )
            return None
        if state == "absent" and time.monotonic() - widget.first_seen > ABSENT_GRACE:
            return None
        return state

    async def _scan_tab(
        self,
        instance_id: str,
        tab: Tab,
        targets: TargetLister = _own_targets,
        known: captcha_watch.Known | None = None,
    ) -> set[str] | None:
        """Click what ``tab`` shows. Answers the frame ids of the widgets it
        saw, or None when the tab could not be read or clicked (or was only
        looked at: *known*, ``scan``'s, forgets nothing). *targets* is ``scan``'s."""
        tab_key = _tab_key(tab)
        widgets = self._widgets.setdefault(instance_id, {})
        watch = self._watch(instance_id)
        try:
            # Armed BEFORE the scan: a frame that arrives between the two is
            # either in the scan or an event, never neither.
            await watch.arm_tab(tab_key, tab, _send)
            result = await scan(tab, targets, known)
            if known is not None:
                if result.clickable():  # in view: a full scan says whether it is solved
                    result = await scan(tab, targets)
                else:
                    self._settle(instance_id, tab_key, result, set())
                    return None
            now = time.monotonic()
            seen = set(result.unmeasured)
            for hit in result.hits:
                seen.add(hit.frame_id)
                widgets.setdefault((tab_key, hit.frame_id), _Widget(first_seen=now))
            captcha_checkbox.judge(
                {f: w for (k, f), w in widgets.items() if k == tab_key},
                {hit.frame_id: hit for hit in result.hits},
                now,
                RETRY_AFTER,
            )
            # a puzzle: the click worked, and a second one could land on it
            blocked = (
                set()
                if result.challenge_showing
                else await self._click_ready(instance_id, tab, tab_key, result)
            )
            self._settle(instance_id, tab_key, result, blocked)
        except ProtocolException as err:
            if err.code == _SESSION_GONE:
                # nodriver still lists a tab whose target is closed: it holds
                # no widget, which is an answer, not a failure.
                return set()
            debug_logger.log_debug(
                "captcha_clicker", "scan_tab", f"tab skipped: {err.code}"
            )
            watch.tab(tab_key).retry_later(self._park(instance_id))
            return None
        except Exception as err:  # noqa: BLE001  PERMANENT(a tab mid-navigation or already closed must not end the monitor)
            debug_logger.log_debug(
                "captcha_clicker", "scan_tab", f"tab skipped: {type(err).__name__}"
            )
            watch.tab(tab_key).retry_later(self._park(instance_id))
            return None
        return seen

    async def _click_ready(
        self, instance_id: str, tab: Tab, tab_key: str, result: ScanResult
    ) -> set[str]:
        """Click what *result* shows that is on screen and due. Answers the frames it
        could not: covered by something, or held (``MAX_MOVES``)."""
        blocked: set[str] = set()
        for hit in result.clickable():
            widget = self._widgets[instance_id][(tab_key, hit.frame_id)]
            if widget.hold_until > time.monotonic():
                blocked.add(hit.frame_id)
                continue
            due = widget.due_at(hit.type, await self._state(tab, hit, widget))
            if due is None:
                continue
            if due > time.monotonic():
                self._note_due(instance_id, due)
                continue
            point = await aim(tab, hit)
            if point is not None:
                await self._click(instance_id, tab, hit, widget, point)
            if point is None or widget.hold_until > time.monotonic():
                blocked.add(hit.frame_id)
        return blocked

    async def _click(
        self,
        instance_id: str,
        tab: Tab,
        hit: CaptchaHit,
        widget: _Widget,
        point: tuple[float, float],
    ) -> None:
        """Press at *point* and record it. Counted BEFORE the press: one that fails
        halfway used an attempt. One the page moved from under (``PageMoved``:
        nothing was pressed) is no attempt, and is looked at again next sweep."""
        before = (widget.clicks, widget.last_click, widget.took)
        widget.clicks += 1
        widget.last_click = time.monotonic()
        widget.took = False
        try:
            await press(tab, *point, hit)
        except PageMoved:
            widget.clicks, widget.last_click, widget.took = before
            widget.moved += 1
            if widget.moved >= MAX_MOVES:
                widget.hold_until = time.monotonic() + PARK_POLL
            return
        widget.moved = 0
        if widget.readable and hit.type in CHECKBOX_SELECTORS:
            # Wake for the dropped-click check whatever the interval.
            self._note_due(instance_id, widget.last_click + DROPPED_AFTER)
        entry = _entry(hit, *point)
        entry["attempt"] = widget.clicks
        entry["timestamp"] = datetime.now(UTC).isoformat()
        widget.entry = entry
        log = self._click_log.setdefault(instance_id, [])
        log.append(entry)
        del log[: max(0, len(log) - _MAX_CLICK_LOG)]
        debug_logger.log_info(
            "captcha_clicker",
            "click",
            f"clicked {hit.type} captcha (attempt {widget.clicks})",
        )

    def _park(self, instance_id: str) -> float:
        """How long a parked (or just failed) tab waits for its next look."""
        return max(PARK_POLL, self._intervals.get(instance_id, MIN_INTERVAL))

    def _settle(
        self, instance_id: str, tab_key: str, result: ScanResult, blocked: set[str]
    ) -> None:
        """Hot, parked (looked at again in ``_park``, once the newest widget has
        waited ``PARK_AFTER``) or cold, by what the scan left: see ``after_scan``."""
        self._watch(instance_id).tab(tab_key).after_scan(
            result,
            exhausted={
                frame
                for (key, frame), widget in self._widgets[instance_id].items()
                if key == tab_key and widget.clicks >= MAX_ATTEMPTS
            },
            blocked=blocked,
            park=self._park(instance_id),
            grace=PARK_AFTER,
        )

    def _watch(self, instance_id: str) -> captcha_watch.InstanceWatch:
        """The hot/cold book of ``instance_id``, with the loop's wake-up wired in."""
        watch = self._watches.get(instance_id)
        if watch is None:

            def wake() -> None:
                if (event := self._wake.get(instance_id)) is not None:
                    event.set()

            watch = self._watches[instance_id] = captcha_watch.InstanceWatch(
                is_provider=lambda url: classify(url) is not None, wake=wake
            )
        return watch

    async def _scan_tabs(self, instance_id: str, browser: Browser) -> None:
        running = self._scans.setdefault(instance_id, {})
        tabs = {
            _tab_key(tab): tab
            # the tools' own view: the vault's sealed login tab is not listed
            for tab in cast("list[Tab]", tab_open.visible_tabs(browser))
            if hasattr(tab, "send")
        }
        for gone in set(running) - set(tabs):
            running.pop(gone).cancel()
        watch = self._watch(instance_id)
        watch.arm_browser(browser)
        met = set(watch.tabs)  # tabs seen before this sweep: the rest are new
        watch.forget(tabs)
        interval = self._intervals.get(instance_id, MIN_INTERVAL)
        # Due within half a sweep counts as due: sweeps come one interval apart, so
        # a poll set for exactly one interval on (a long interval) would be missed
        # by a clock tick and slip a whole sweep (Windows py3.11's is 15.6 ms).
        polling = time.monotonic() + interval / 2 >= watch.next_poll
        if polling:
            watch.next_poll = time.monotonic() + max(IDLE_POLL, interval)
        answered: dict[str, set[str]] = {}
        # Scans that ended since the last sweep come off the books BEFORE new ones
        # start, or their tabs would be skipped for one more sweep.
        captcha_watch.harvest(running, answered)
        shared = captcha_watch.SweepTargets(_own_targets)
        started = []
        for key, tab in tabs.items():
            if key in running:
                continue  # its last scan has not ended yet
            tab_watch = watch.tab(key)
            if not (polling or key not in met or tab_watch.wanted()):
                continue  # cold: Chrome has said nothing, the poll is not due
            lister = shared.get if polling or tab_watch.wants_listing() else _no_targets
            known = tab_watch.look(full=polling or key not in met)
            tab_watch.hint = tab_watch.listing = False
            tab_watch.recheck_at = 0.0
            running[key] = asyncio.create_task(
                self._scan_tab(instance_id, tab, lister, known)
            )
            started.append(running[key])
        if started:
            # One interval, not SWEEP_WAIT: a scan that has not answered by then
            # must not hold the sweep, and so every healthy tab, any longer.
            wait = min(SWEEP_WAIT, self._intervals.get(instance_id, MIN_INTERVAL))
            await asyncio.wait(started, timeout=wait)
        captcha_watch.harvest(running, answered)
        captcha_watch.forget_gone(
            self._widgets.setdefault(instance_id, {}), tabs, answered, running
        )

    async def _loop(self, instance_id: str, browser_manager: BrowserManager) -> None:
        while True:
            began = time.monotonic()
            try:
                # A look, not a probe: whether the browser is dead is for the paths
                # that own that (a failed pid read must not discard a live one).
                data = await browser_manager.get_instance(instance_id, probe=False)
                if not data:
                    self._monitors.pop(instance_id, None)
                    self.cleanup(instance_id)
                    return
                self._next_due.pop(instance_id, None)
                if data.get("browser"):
                    await self._scan_tabs(instance_id, data["browser"])
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001  PERMANENT(a bad scan must not end the monitor)
                debug_logger.log_debug(
                    "captcha_clicker", "loop", f"scan failed: {type(err).__name__}"
                )
            await self._sleep(instance_id, began)

    def _note_due(self, instance_id: str, due: float) -> None:
        """Remember that a widget is due at *due* (``time.monotonic()``) and wake
        the loop to take it into account: this runs in a scan that may have ended
        after its sweep, when the loop has already chosen how long to sleep."""
        self._next_due[instance_id] = min(due, self._next_due.get(instance_id, due))
        if (wake := self._wake.get(instance_id)) is not None:
            wake.set()

    async def _sleep(self, instance_id: str, began: float) -> None:
        wake = self._wake.setdefault(instance_id, asyncio.Event())
        while (pause := self._pause(instance_id, began)) > 0:
            wake.clear()
            try:
                async with asyncio.timeout(pause):
                    await wake.wait()
            except TimeoutError:
                return
        await asyncio.sleep(0)

    def _pause(self, instance_id: str, began: float) -> float:
        """Until the next sweep, which began at *began* (``time.monotonic()``): what
        is left of the interval, or less when a widget is due sooner. The time a
        sweep spent waiting on a slow scan is part of its interval. While no tab is
        hot, hinted or without events the sweep is only a look for a new tab
        (``COLD_TICK``, a local list), and the safety poll is what it waits for."""
        interval = self._intervals.get(instance_id, MIN_INTERVAL)
        watch = self._watches.get(instance_id)
        if watch is not None and not watch.busy():
            soonest = min(watch.next_poll, watch.next_recheck())
            interval = max(interval, min(COLD_TICK, soonest - began))
        interval = max(0.0, interval - (time.monotonic() - began))
        due = self._next_due.get(instance_id)
        if due is None:
            return interval
        return min(interval, max(0.0, due - time.monotonic()))


monitor = CaptchaMonitor()
