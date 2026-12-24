"""``type_text`` and ``click_element`` reach a field inside a frame, in a REAL Chrome.

A sign-in form often lives in an iframe (App Store Connect's ``idmsa.apple.com``,
Newegg's ``secure.newegg.com``), and a selector resolved in the top document finds
nothing there. The contract these pin, for the three kinds of frame Chrome has:

* ``same-origin``: the frame is on the page's own origin;
* ``same-site``: another origin (``b.x.localhost`` in ``a.x.localhost``) that Chrome
  serves from the page's own process, so its DOM is in the page's tree;
* ``cross-site``: another site (``b.localhost`` in ``a.localhost``) that Chrome serves
  from ANOTHER process (an out-of-process iframe, which is its own CDP target).

What the calls promise, and every test reads the SERVER's record of the form POST, not
only the tool's answer:

* a selector the top document holds is resolved there, exactly as before (``True``);
* a selector it does not hold is searched in the frames, nested ones too, and the answer
  carries ``frame_url`` (scheme, host and path: never the query, which can hold a token);
* two frames that both match are a refusal that names both, and the optional ``frame``
  argument (a part of the frame's URL) picks one;
* a ``frame`` that matches no frame is a refusal that lists the frames there are.

One server answers every host name (Chrome resolves ``*.localhost`` itself), so what
differs between the cases is only which origin and which process the frame has.
"""

from __future__ import annotations

import http.server
import json
import os
import threading
import urllib.parse

import pytest
from nodriver import cdp

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    navigate_and_settle,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime

pytestmark = integration_pytestmark()

#: ``(id, top host, frame host)``: the three kinds of frame.
SAME_ORIGIN = ("same-origin", "a.x.localhost", "a.x.localhost")
SAME_SITE = ("same-site", "a.x.localhost", "b.x.localhost")
CROSS_SITE = ("cross-site", "a.localhost", "b.localhost")
KINDS = pytest.mark.parametrize(
    ("top_host", "frame_host", "kind"),
    [(t, f, i) for i, t, f in (SAME_ORIGIN, SAME_SITE, CROSS_SITE)],
    ids=[SAME_ORIGIN[0], SAME_SITE[0], CROSS_SITE[0]],
)

#: The top page: one input of its own and the frames it is told to hold, each added
#: ``{delay}`` ms after the load (a sign-in widget draws its frame late).
TOP = """<html><body><h1>partner</h1>
<input id=top_only name=top_only>
<script>
const frames = {frames};
frames.forEach((url, i) => setTimeout(() => {{
  const f = document.createElement('iframe');
  f.src = url; f.id = 'fr' + i; f.width = 420; f.height = 260;
  document.body.appendChild(f);
}}, {delay}));
</script></body></html>"""

#: The frame's form. The button posts it to the frame's own origin.
FORM = """<html><body><form id=f method=post action="/collect?fid={fid}">
<input id=user name=user type=text autocomplete=username>
<input id=pw name=pw type=password autocomplete=current-password>
<button id=go>go</button></form></body></html>"""


class Site:
    def __init__(self):
        self.posts: list[dict[str, str]] = []
        self.server = None

    @property
    def port(self) -> int:
        return self.server.server_port

    def url(self, path: str, host: str, **query: str) -> str:
        suffix = f"?{urllib.parse.urlencode(query)}" if query else ""
        return f"http://{host}:{self.port}{path}{suffix}"

    def top(self, host: str, frames: list[str], delay: int = 0) -> str:
        return self.url("/top", host, frames=json.dumps(frames), delay=str(delay))


@pytest.fixture
def site():
    state = Site()

    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, body: str):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
            if parts.path == "/top":
                self._send(
                    TOP.format(
                        frames=query.get("frames", "[]"), delay=query.get("delay", "0")
                    )
                )
            elif parts.path == "/form":
                self._send(FORM.format(fid=query.get("fid", "")))
            else:
                self._send("<html><body>ok</body></html>")

        def do_POST(self):
            parts = urllib.parse.urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            fields = dict(
                urllib.parse.parse_qsl(
                    self.rfile.read(length).decode(), keep_blank_values=True
                )
            )
            fid = urllib.parse.parse_qs(parts.query).get("fid", [""])[0]
            state.posts.append(
                {
                    "host": (self.headers.get("Host") or "").split(":")[0],
                    "fid": fid,
                    **fields,
                }
            )
            self._send("<html><body>received</body></html>")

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


async def _open(tmp_empty_root, url: str) -> str:
    # ``STEALTH_E2E_HEADED=1`` runs the same tests with a visible window.
    headless = not os.environ.get("STEALTH_E2E_HEADED")
    iid = (await get_fn("spawn_browser")(headless=headless, **sandbox_kwargs()))[
        "instance_id"
    ]
    await navigate_and_settle(iid, url)
    return iid


async def _remote_frames(iid: str) -> int:
    """How many iframe targets (frames another process serves) the browser has."""
    data = await runtime.browser_manager.get_instance(iid)
    tab = data["browser"].tabs[0]
    return sum(
        1 for info in await tab.send(cdp.target.get_targets()) if info.type_ == "iframe"
    )


async def _posted(site: Site, count: int = 1) -> list[dict[str, str]]:
    import asyncio

    for _ in range(100):
        if len(site.posts) >= count:
            break
        await asyncio.sleep(0.05)
    return site.posts


@KINDS
async def test_a_field_in_a_frame_is_typed_into_and_its_form_is_clicked(
    site, tmp_empty_root, top_host, frame_host, kind
):
    form = site.url("/form", frame_host, fid="one")
    iid = await _open(tmp_empty_root, site.top(top_host, [form]))
    try:
        if kind == "cross-site":
            assert await _remote_frames(iid) == 1, "the frame is not out of process"
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-pw-1"
        )
        assert typed == {"typed": True, "frame_url": site.url("/form", frame_host)}

        clicked = await get_fn("click_element")(instance_id=iid, selector="#go")
        assert clicked["frame_url"] == site.url("/form", frame_host)

        posts = await _posted(site)
        assert posts == [
            {"host": frame_host, "fid": "one", "user": "", "pw": "marker-pw-1"}
        ]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@KINDS
async def test_a_field_the_top_document_holds_is_resolved_there_as_before(
    site, tmp_empty_root, top_host, frame_host, kind
):
    iid = await _open(
        tmp_empty_root, site.top(top_host, [site.url("/form", frame_host, fid="one")])
    )
    try:
        import asyncio

        await asyncio.sleep(
            0.5
        )  # the frame has loaded; the page's own field still wins
        assert (
            await get_fn("type_text")(
                instance_id=iid, selector="#top_only", text="marker-top"
            )
            is True
        )
        assert await eval_js(iid, "document.getElementById('top_only').value") == (
            "marker-top"
        )
    finally:
        await get_fn("close_instance")(instance_id=iid)


@KINDS
async def test_a_frame_drawn_late_is_waited_for(
    site, tmp_empty_root, top_host, frame_host, kind
):
    form = site.url("/form", frame_host, fid="late")
    iid = await _open(tmp_empty_root, site.top(top_host, [form], delay=1500))
    try:
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-late"
        )
        assert typed["frame_url"] == site.url("/form", frame_host)
        await get_fn("click_element")(instance_id=iid, selector="#go")
        assert [p["pw"] for p in await _posted(site)] == ["marker-late"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@KINDS
async def test_two_frames_that_both_match_are_refused_and_the_frame_argument_picks_one(
    site, tmp_empty_root, top_host, frame_host, kind
):
    one = site.url("/form", frame_host, fid="one")
    two = site.url("/form", frame_host, fid="two")
    iid = await _open(tmp_empty_root, site.top(top_host, [one, two]))
    try:
        with pytest.raises(Exception, match="more than one frame") as caught:
            await get_fn("type_text")(
                instance_id=iid, selector="#pw", text="marker-two", frame=None
            )
        message = str(caught.value)
        assert message.count(site.url("/form", frame_host)) == 2, message
        assert "frame=" in message
        assert "marker-two" not in message

        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-two", frame="fid=two"
        )
        assert typed["frame_url"] == site.url("/form", frame_host)
        await get_fn("click_element")(instance_id=iid, selector="#go", frame="fid=two")
        assert await _posted(site) == [
            {"host": frame_host, "fid": "two", "user": "", "pw": "marker-two"}
        ]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@KINDS
async def test_a_frame_argument_that_matches_no_frame_lists_the_frames(
    site, tmp_empty_root, top_host, frame_host, kind
):
    form = site.url("/form", frame_host, fid="one")
    iid = await _open(tmp_empty_root, site.top(top_host, [form]))
    try:
        with pytest.raises(Exception, match="no frame") as caught:
            await get_fn("type_text")(
                instance_id=iid, selector="#pw", text="x", frame="nowhere-at-all"
            )
        assert site.url("/form", frame_host) in str(caught.value)
    finally:
        await get_fn("close_instance")(instance_id=iid)


@KINDS
async def test_a_field_one_frame_deeper_is_reached(
    site, tmp_empty_root, top_host, frame_host, kind
):
    """top -> a middle page (its own origin) -> the form (the frame's origin)."""
    form = site.url("/form", frame_host, fid="deep")
    middle = site.top(frame_host, [form])
    iid = await _open(tmp_empty_root, site.top(top_host, [middle]))
    try:
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-deep"
        )
        assert typed["frame_url"] == site.url("/form", frame_host)
        await get_fn("click_element")(instance_id=iid, selector="#go")
        assert [(p["fid"], p["pw"]) for p in await _posted(site)] == [
            ("deep", "marker-deep")
        ]
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_form_two_out_of_process_frames_down_is_reached(site, tmp_empty_root):
    """top (a.localhost) -> b.localhost -> c.localhost: two other-process frames."""
    form = site.url("/form", "c.localhost", fid="far")
    middle = site.top("b.localhost", [form])
    iid = await _open(tmp_empty_root, site.top("a.localhost", [middle]))
    try:
        import asyncio

        await asyncio.sleep(1.0)
        assert await _remote_frames(iid) == 2, "the frames are not both out of process"
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-far"
        )
        assert typed["frame_url"] == site.url("/form", "c.localhost")
        await get_fn("click_element")(instance_id=iid, selector="#go")
        assert await _posted(site) == [
            {"host": "c.localhost", "fid": "far", "user": "", "pw": "marker-far"}
        ]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@KINDS
async def test_an_xpath_reaches_into_a_frame_too(
    site, tmp_empty_root, top_host, frame_host, kind
):
    form = site.url("/form", frame_host, fid="xp")
    iid = await _open(tmp_empty_root, site.top(top_host, [form]))
    try:
        typed = await get_fn("type_text")(
            instance_id=iid, selector="//input[@id='pw']", text="marker-xpath"
        )
        assert typed["frame_url"] == site.url("/form", frame_host)
        await get_fn("click_element")(instance_id=iid, selector="//button[@id='go']")
        assert [p["pw"] for p in await _posted(site)] == ["marker-xpath"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_text_match_cannot_be_combined_with_frame(site, tmp_empty_root):
    iid = await _open(tmp_empty_root, site.top("a.x.localhost", []))
    try:
        with pytest.raises(Exception, match="text_match cannot be used with frame"):
            await get_fn("click_element")(
                instance_id=iid, selector="#x", text_match="go", frame="form"
            )
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_page_with_no_frames_answers_as_before(site, tmp_empty_root):
    iid = await _open(tmp_empty_root, site.top("a.x.localhost", []))
    try:
        assert (
            await get_fn("type_text")(
                instance_id=iid, selector="#top_only", text="marker-plain"
            )
            is True
        )
        with pytest.raises(Exception, match="Element not found"):
            await get_fn("type_text")(instance_id=iid, selector="#nothing", text="x")
    finally:
        await get_fn("close_instance")(instance_id=iid)
