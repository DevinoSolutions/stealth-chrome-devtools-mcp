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

* a selector the top document holds is resolved there, exactly as before (``True``), and
  a page that is still drawing its own field is not beaten by a frame that has one;
* a selector it does not hold, once the page has loaded and a moment has passed, is
  searched in the frames of the page's own ORIGIN, nested ones too, and the answer
  carries ``frame_url`` (scheme, host and path: never the query, which can hold a token);
* a selector only a frame of ANOTHER origin holds is a refusal that names that frame, and
  the optional ``frame`` argument (a part of the frame's URL) acts in it;
* two frames that both match are a refusal that names both, and ``frame`` picks one;
* a ``frame`` that matches no frame is a refusal that lists the frames there are.

One server answers every host name (Chrome resolves ``*.localhost`` itself), so what
differs between the cases is only which origin and which process the frame has.
"""

from __future__ import annotations

import html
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
from stealth_chrome_devtools_mcp.embedded import element_resolution
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime

pytestmark = integration_pytestmark()

#: ``(id, top host, frame host)``: the three kinds of frame.
SAME_ORIGIN = ("same-origin", "a.x.localhost", "a.x.localhost")
SAME_SITE = ("same-site", "a.x.localhost", "b.x.localhost")
CROSS_SITE = ("cross-site", "a.localhost", "b.localhost")


def named(kind: str, part: str) -> str | None:
    """The ``frame`` argument a call needs to act in a frame of this ``kind``: none for
    a frame of the page's own origin (found by itself), ``part`` of its URL otherwise."""
    return None if kind == "same-origin" else part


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

#: A page whose OWN sign-in field is drawn ``{delay}`` ms after it loads, beside a frame
#: that already holds a field of the same selector (a third party's widget, say).
LATE_OWN = """<html><body><h1>partner</h1>
<iframe src="{frame}" width=420 height=260></iframe>
<form id=own method=post action="/collect?fid=page"></form>
<script>
setTimeout(() => {{
  document.getElementById('own').innerHTML =
    '<input id=pw name=pw type=password><button id=go>go</button>';
}}, {delay});
</script></body></html>"""

#: The frame's form. The button posts it to the frame's own origin.
FORM = """<html><body><form id=f method=post action="/collect?fid={fid}">
<input id=user name=user type=text autocomplete=username>
<input id=pw name=pw type=password autocomplete=current-password>
<button id=go>go</button></form></body></html>"""


#: A frame with one of each control the element tools act on.
TOOLS = """<html><body><form id=f method=post action="/collect?fid={fid}">
<input id=pw name=pw type=text>
<select id=sel name=sel><option value=a>A</option><option value=b>B</option></select>
<input id=up name=up type=file>
<div id=box>marker-box</div>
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
            elif parts.path == "/late-own":
                self._send(
                    LATE_OWN.format(
                        frame=query["frame"], delay=query.get("delay", "700")
                    )
                )
            elif parts.path.startswith("/form"):
                self._send(FORM.format(fid=query.get("fid", "")))
            elif parts.path == "/tools":
                self._send(TOOLS.format(fid=query.get("fid", "")))
            elif parts.path == "/sandbox-src":
                # a sandboxed frame whose URL is on the page's own origin
                self._send(
                    '<html><body><iframe sandbox src="/form?fid=sbsrc" width=420 '
                    "height=260></iframe></body></html>"
                )
            elif parts.path == "/srcdoc":
                inner = html.escape(FORM.format(fid="srcdoc"), quote=True)
                sandbox = " sandbox" if query.get("sandbox") else ""
                self._send(
                    f'<html><body><iframe{sandbox} srcdoc="{inner}" width=420 '
                    "height=260></iframe></body></html>"
                )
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
async def _warmup(monkeypatch):
    await warmup_once()
    # A call that names no frame waits out its whole timeout before its frames are asked
    # (that is the rule); a shorter default keeps these tests quick and means the same.
    monkeypatch.setattr(element_resolution, "_DEFAULT_WAIT_SECONDS", 4.0)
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
        picked = named(kind, frame_host)
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-pw-1", frame=picked
        )
        assert typed == {"typed": True, "frame_url": site.url("/form", frame_host)}

        clicked = await get_fn("click_element")(
            instance_id=iid, selector="#go", frame=picked
        )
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
        picked = named(kind, frame_host)
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-late", frame=picked
        )
        assert typed["frame_url"] == site.url("/form", frame_host)
        await get_fn("click_element")(instance_id=iid, selector="#go", frame=picked)
        assert [p["pw"] for p in await _posted(site)] == ["marker-late"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@KINDS
async def test_two_frames_that_both_match_are_refused_and_the_frame_argument_picks_one(
    site, tmp_empty_root, top_host, frame_host, kind
):
    one = site.url("/form/one", frame_host, fid="one")
    two = site.url("/form/two", frame_host, fid="two")
    iid = await _open(tmp_empty_root, site.top(top_host, [one, two]))
    try:
        # the page's own origin: ambiguous; another origin: not acted in unless named
        pattern = "more than one frame" if kind == "same-origin" else "another origin"
        with pytest.raises(Exception, match=pattern) as caught:
            await get_fn("type_text")(
                instance_id=iid, selector="#pw", text="marker-two", frame=None
            )
        message = str(caught.value)
        assert message.count(site.url("/form", frame_host)) == 2, message  # both listed
        assert "frame=" in message
        assert "marker-two" not in message

        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-two", frame="/form/two"
        )
        assert typed["frame_url"] == site.url("/form/two", frame_host)
        await get_fn("click_element")(
            instance_id=iid, selector="#go", frame="/form/two"
        )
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
        picked = named(kind, "/form")
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-deep", frame=picked
        )
        assert typed["frame_url"] == site.url("/form", frame_host)
        await get_fn("click_element")(instance_id=iid, selector="#go", frame=picked)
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
            instance_id=iid, selector="#pw", text="marker-far", frame="c.localhost"
        )
        assert typed["frame_url"] == site.url("/form", "c.localhost")
        await get_fn("click_element")(
            instance_id=iid, selector="#go", frame="c.localhost"
        )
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
        picked = named(kind, frame_host)
        typed = await get_fn("type_text")(
            instance_id=iid,
            selector="//input[@id='pw']",
            text="marker-xpath",
            frame=picked,
        )
        assert typed["frame_url"] == site.url("/form", frame_host)
        await get_fn("click_element")(
            instance_id=iid, selector="//button[@id='go']", frame=picked
        )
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


#: Frames of ONE process, three documents deep: ``(id, middle host, form host)``.
NESTED = pytest.mark.parametrize(
    ("middle_host", "form_host", "kind"),
    [
        ("a.x.localhost", "a.x.localhost", "same-origin"),
        ("b.x.localhost", "c.x.localhost", "same-site"),
    ],
    ids=["same-origin", "same-site"],
)


@NESTED
async def test_an_xpath_in_one_frame_does_not_resolve_in_a_frame_nested_in_it(
    site, tmp_empty_root, middle_host, form_host, kind
):
    """``frame=`` names the MIDDLE page, which holds no ``#pw``: its nested form's field
    is another document. ``DOM.performSearch`` answers for the whole tree, so the field
    was resolved in the nested frame while the answer (and any host check) said the
    middle page."""
    form = site.url("/form", form_host, fid="nested")
    middle = site.top(middle_host, [form])
    iid = await _open(tmp_empty_root, site.top("a.x.localhost", [middle]))
    try:
        with pytest.raises(Exception, match="Element not found") as caught:
            await get_fn("type_text")(
                instance_id=iid,
                selector="//input[@id='pw']",
                text="marker-nested",
                frame="/top",
            )
        assert "marker-nested" not in str(caught.value)
        assert site.posts == []
    finally:
        await get_fn("close_instance")(instance_id=iid)


@NESTED
async def test_an_xpath_for_a_field_in_a_nested_frame_is_not_ambiguous(
    site, tmp_empty_root, middle_host, form_host, kind
):
    """The field is in ONE document (the nested form's) and is reported as that frame's,
    not refused as a match in two (with no ``frame=`` for a frame of the page's origin)."""
    form = site.url("/form", form_host, fid="nested")
    middle = site.top(middle_host, [form])
    iid = await _open(tmp_empty_root, site.top("a.x.localhost", [middle]))
    try:
        picked = named(kind, "/form")
        typed = await get_fn("type_text")(
            instance_id=iid,
            selector="//input[@id='pw']",
            text="marker-nested",
            frame=picked,
        )
        assert typed == {"typed": True, "frame_url": site.url("/form", form_host)}
        await get_fn("click_element")(
            instance_id=iid, selector="//button[@id='go']", frame=picked
        )
        assert [p["pw"] for p in await _posted(site)] == ["marker-nested"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize(
    ("top_host", "frame_host"),
    [("a.x.localhost", "a.x.localhost"), ("a.localhost", "b.localhost")],
    ids=["same-origin", "cross-site"],
)
async def test_a_field_the_page_draws_late_is_not_beaten_by_a_frame_that_has_one(
    site, tmp_empty_root, top_host, frame_host
):
    """The review's scenario: the page's own field is not there yet, a frame already
    has one that matches. The frame must not be acted in while the page is still
    drawing: the page's document keeps its whole wait (3 s here, beyond any grace a
    frame could be given), and the frames are searched once it is over."""
    framed = site.url("/form", frame_host, fid="frame")
    iid = await _open(
        tmp_empty_root, site.url("/late-own", top_host, frame=framed, delay="3000")
    )
    try:
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-page"
        )
        assert typed is True  # the page's own document, not a frame
        await get_fn("click_element")(instance_id=iid, selector="#go")
        assert [(p["fid"], p["pw"]) for p in await _posted(site)] == [
            ("page", "marker-page")
        ]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize(
    ("top_host", "frame_host"),
    [("a.x.localhost", "b.x.localhost"), ("a.localhost", "b.localhost")],
    ids=["same-site", "cross-site"],
)
async def test_a_field_only_a_frame_of_another_origin_has_is_refused_until_the_frame_is_named(
    site, tmp_empty_root, top_host, frame_host
):
    """The page did not ask for that frame: a third party's widget is not typed into or
    clicked by a call that named none, whatever it reports."""
    framed = site.url("/form", frame_host, fid="theirs")
    iid = await _open(tmp_empty_root, site.top(top_host, [framed]))
    try:
        for call in (
            get_fn("type_text")(
                instance_id=iid, selector="#pw", text="marker-no", clear_first=False
            ),
            get_fn("click_element")(instance_id=iid, selector="#go"),
        ):
            with pytest.raises(Exception, match="another origin") as caught:
                await call
            assert site.url("/form", frame_host) in str(caught.value)
            assert "frame=" in str(caught.value)
        assert site.posts == []

        typed = await get_fn("type_text")(
            instance_id=iid,
            selector="#pw",
            text="marker-yes",
            clear_first=False,
            frame=frame_host,
        )
        assert typed["frame_url"] == site.url("/form", frame_host)
        await get_fn("click_element")(instance_id=iid, selector="#go", frame=frame_host)
        # nothing was typed by the refused calls: the field held only the named one
        assert [p["pw"] for p in await _posted(site)] == ["marker-yes"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("blank", ["", "   "])
async def test_a_blank_frame_is_no_frame_and_the_pages_own_field_is_used(
    site, tmp_empty_root, blank
):
    """``frame=""`` is a substring of every URL: it used to name every frame, skip the
    page's own document and the origin rule, and type into a third party's field."""
    framed = site.url("/form", "b.localhost", fid="theirs")
    iid = await _open(tmp_empty_root, site.top("a.localhost", [framed]))
    try:
        for call in (
            get_fn("type_text")(
                instance_id=iid, selector="#top_only", text="marker-own", frame=blank
            ),
        ):
            assert await call is True  # the page's own field, no frame_url
        assert await eval_js(iid, "document.getElementById('top_only').value") == (
            "marker-own"
        )
        with pytest.raises(Exception, match="another origin"):
            await get_fn("type_text")(
                instance_id=iid, selector="#pw", text="marker-no", frame=blank
            )
        with pytest.raises(Exception, match="another origin"):
            await get_fn("click_element")(instance_id=iid, selector="#go", frame=blank)
        assert site.posts == []
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_sandboxed_srcdoc_frame_is_not_the_pages_own_origin(
    site, tmp_empty_root
):
    """A webmail or preview shows untrusted HTML in a sandboxed ``srcdoc`` frame. Its URL
    (``about:srcdoc``) says nothing about its origin; Chrome reports it opaque, so a call
    that named no frame does not act in it."""
    iid = await _open(tmp_empty_root, site.url("/srcdoc", "a.x.localhost", sandbox="1"))
    try:
        for call in (
            get_fn("type_text")(
                instance_id=iid, selector="#pw", text="marker-sb", clear_first=False
            ),
            get_fn("click_element")(instance_id=iid, selector="#go"),
        ):
            with pytest.raises(Exception, match="another origin"):
                await call
        assert site.posts == []
        # named, it is acted in
        typed = await get_fn("type_text")(
            instance_id=iid,
            selector="#pw",
            text="marker-sb",
            clear_first=False,
            frame="about:srcdoc",
        )
        assert typed["frame_url"] == "about:srcdoc"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_an_unsandboxed_srcdoc_frame_is_the_pages_own_origin(
    site, tmp_empty_root
):
    iid = await _open(tmp_empty_root, site.url("/srcdoc", "a.x.localhost"))
    try:
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-srcdoc"
        )
        assert typed["frame_url"] == "about:srcdoc"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_frame_names_a_host_and_never_a_substring_of_the_query(
    site, tmp_empty_root
):
    framed = site.url("/form", "b.localhost", fid="theirs", next="http://a.localhost/")
    iid = await _open(tmp_empty_root, site.top("c.localhost", [framed]))
    try:
        with pytest.raises(Exception, match="no frame of this page has"):
            await get_fn("type_text")(
                instance_id=iid, selector="#pw", text="x", frame="a.localhost"
            )
        typed = await get_fn("type_text")(
            instance_id=iid, selector="#pw", text="marker-host", frame="localhost"
        )
        assert typed["frame_url"] == site.url("/form", "b.localhost")
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ------------------------------------------------ the caller's timeout and the frames


@pytest.mark.parametrize(
    ("top_host", "frame_host", "kind"),
    [(t, f, i) for i, t, f in (SAME_ORIGIN, CROSS_SITE)],
    ids=[SAME_ORIGIN[0], CROSS_SITE[0]],
)
async def test_a_wait_longer_than_the_whole_call_limit_still_reaches_the_frames(
    site, tmp_empty_root, monkeypatch, top_host, frame_host, kind
):
    """The page keeps the whole wait, and the frames are asked after it. A whole-call
    limit that the wait alone uses up (the default 30 s against a ``timeout`` of 35 s)
    gave the caller a timeout instead of the frame's match or the refusal that says
    ``frame=``. The limit is 3 s here and the wait 5 s: the same arithmetic, quickly."""
    monkeypatch.setattr(runtime, "CDP_OPERATION_TIMEOUT", 3)
    form = site.url("/form", frame_host, fid="slow")
    iid = await _open(tmp_empty_root, site.top(top_host, [form]))
    try:
        call = get_fn("click_element")(instance_id=iid, selector="#go", timeout=5000)
        if kind == "same-origin":
            clicked = await call
            assert clicked["frame_url"] == site.url("/form", frame_host)
        else:
            with pytest.raises(Exception, match="another origin") as caught:
                await call
            assert "timed out" not in str(caught.value)
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_sandboxed_frame_whose_url_is_the_pages_own_origin_is_another_origin(
    site, tmp_empty_root
):
    """``<iframe sandbox src="/form">``: the URL is on the page's origin, the document's
    origin is opaque. A call that named no frame must not act in it."""
    iid = await _open(tmp_empty_root, site.url("/sandbox-src", "a.x.localhost"))
    try:
        for call in (
            get_fn("type_text")(
                instance_id=iid, selector="#pw", text="marker-sbsrc", clear_first=False
            ),
            get_fn("click_element")(instance_id=iid, selector="#go"),
        ):
            with pytest.raises(Exception, match="another origin"):
                await call
        assert site.posts == []
        typed = await get_fn("type_text")(
            instance_id=iid,
            selector="#pw",
            text="marker-sbsrc",
            clear_first=False,
            frame="/form",
        )
        assert typed["frame_url"] == site.url("/form", "a.x.localhost")
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ------------------------------------------- every tool that takes a selector, in a frame


@KINDS
async def test_every_element_tool_reaches_a_frame_by_the_same_rule(
    site, tmp_empty_root, tmp_path_factory, monkeypatch, top_host, frame_host, kind
):
    """``wait_for_element``, ``query_elements``, ``paste_text``, ``select_option``,
    ``upload_file`` and ``get_element_state`` take the ``frame`` the typing and clicking
    tools take, through the same helper: the page keeps the whole wait; a frame of the
    page's origin is then used (and the answer carries ``frame_url``); a frame of
    another origin is refused by name and ``frame=`` reaches it. The reading tools
    follow the same rule as the acting ones."""
    monkeypatch.setattr(element_resolution, "_DEFAULT_WAIT_SECONDS", 1.5)
    form = site.url("/tools", frame_host, fid="tools")
    iid = await _open(tmp_empty_root, site.top(top_host, [form]))
    # NOT ``tmp_path``: ``tmp_empty_root`` makes that the browser-session root.
    upload = tmp_path_factory.mktemp("uploads") / "marker-upload.txt"
    upload.write_text("x")
    url = site.url("/tools", frame_host)
    picked = named(kind, frame_host)
    try:
        calls = {
            "wait_for_element": {"selector": "#box", "timeout": 1500},
            "query_elements": {"selector": "#box"},
            "paste_text": {"selector": "#pw", "text": "marker-paste"},
            "select_option": {"selector": "#sel", "value": "b"},
            "upload_file": {
                "selector": "#up",
                "file_paths": str(upload),
                "timeout": 1500,
            },
            "get_element_state": {"selector": "#box"},
        }
        if kind != "same-origin":
            for name, args in calls.items():
                with pytest.raises(Exception, match="another origin") as caught:
                    await get_fn(name)(instance_id=iid, **args)
                assert url in str(caught.value), name
                # the refusal says what to pass
                assert f'frame="{frame_host}"' in str(caught.value), name
            assert site.posts == []

        answers = {
            name: await get_fn(name)(instance_id=iid, frame=picked, **args)
            for name, args in calls.items()
        }

        assert answers["wait_for_element"] == {"found": True, "frame_url": url}
        assert [(e["text"], e["frame_url"]) for e in answers["query_elements"]] == [
            ("marker-box", url)
        ]
        assert answers["paste_text"] == {"pasted": True, "frame_url": url}
        assert answers["select_option"]["frame_url"] == url
        assert answers["select_option"]["changed"] is True
        assert answers["upload_file"]["frame_url"] == url
        assert answers["upload_file"]["attached"] == 1
        assert answers["get_element_state"]["frame_url"] == url
        assert answers["get_element_state"]["text_all"] == "marker-box"

        await get_fn("click_element")(instance_id=iid, selector="#go", frame=picked)
        (post,) = await _posted(site)
        assert (post["fid"], post["pw"], post["sel"]) == ("tools", "marker-paste", "b")
        assert post["up"] == "marker-upload.txt"
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize(
    ("tool", "args", "check"),
    [
        ("select_option", {"selector": "#sel", "value": "b"}, "changed"),
        ("get_element_state", {"selector": "#box"}, "text_all"),
        ("upload_file", {"selector": "#up", "timeout": 3000}, "attached"),
    ],
)
@KINDS
async def test_an_element_the_frame_replaces_before_the_act_is_found_again_in_that_frame(
    site,
    tmp_empty_root,
    tmp_path_factory,
    monkeypatch,
    top_host,
    frame_host,
    kind,
    tool,
    args,
    check,
):
    """``select_option``, ``upload_file`` and ``get_element_state`` re-run when the element
    was replaced between the find and the act. The re-run looked below the frame's own
    tab, which an out-of-process frame has and which holds no frame, and said "no frame of
    this page has '...' in its URL" (2026-12-25). The frame's element is replaced once,
    right after it is found; the call must act on its successor in the same frame."""
    from stealth_chrome_devtools_mcp.embedded import frame_reach

    monkeypatch.setattr(element_resolution, "_DEFAULT_WAIT_SECONDS", 3.0)
    original = frame_reach.Locator.__call__
    found: list[object] = []

    async def replacing(self, budget, resolve, noun):
        at = await original(self, budget, resolve, noun)
        found.append(at.url)
        if len(found) == 1:  # once: the page re-renders it before the act
            await at.element.apply("(e) => e.replaceWith(e.cloneNode(true))")
        return at

    monkeypatch.setattr(frame_reach.Locator, "__call__", replacing)
    form = site.url("/tools", frame_host, fid="tools")
    iid = await _open(tmp_empty_root, site.top(top_host, [form]))
    upload = tmp_path_factory.mktemp("uploads") / "marker-upload.txt"
    upload.write_text("x")
    url = site.url("/tools", frame_host)
    if tool == "upload_file":
        args = {**args, "file_paths": str(upload)}
    try:
        if kind == "cross-site":
            assert await _remote_frames(iid) == 1, "the frame is not out of process"
        answer = await get_fn(tool)(
            instance_id=iid, frame=named(kind, frame_host), **args
        )
        assert answer["frame_url"] == url
        assert answer[check]
        assert found == [url, url], "the element was found again, in the same frame"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_page_with_no_frames_answers_every_element_tool_as_before(
    site, tmp_empty_root, tmp_path_factory, monkeypatch
):
    monkeypatch.setattr(element_resolution, "_DEFAULT_WAIT_SECONDS", 1.5)
    iid = await _open(tmp_empty_root, site.url("/tools", "a.x.localhost", fid="own"))
    # NOT ``tmp_path``: ``tmp_empty_root`` makes that the browser-session root.
    upload = tmp_path_factory.mktemp("uploads") / "marker-upload.txt"
    upload.write_text("x")
    try:
        assert await get_fn("wait_for_element")(
            instance_id=iid, selector="#box", timeout=1500
        )
        assert (
            await get_fn("wait_for_element")(
                instance_id=iid, selector="#nothing", timeout=800
            )
            is False
        )
        rows = await get_fn("query_elements")(instance_id=iid, selector="#box")
        assert [(r["text"], "frame_url" in r) for r in rows] == [("marker-box", False)]
        assert (
            await get_fn("query_elements")(instance_id=iid, selector="#nothing") == []
        )
        assert (
            await get_fn("paste_text")(
                instance_id=iid, selector="#pw", text="marker-own"
            )
            is True
        )
        selected = await get_fn("select_option")(
            instance_id=iid, selector="#sel", value="b"
        )
        assert "frame_url" not in selected
        attached = await get_fn("upload_file")(
            instance_id=iid, selector="#up", file_paths=str(upload), timeout=1500
        )
        assert "frame_url" not in attached
        state = await get_fn("get_element_state")(instance_id=iid, selector="#box")
        assert "frame_url" not in state
        with pytest.raises(Exception, match="Select element not found"):
            await get_fn("select_option")(
                instance_id=iid, selector="#nothing", value="b"
            )
    finally:
        await get_fn("close_instance")(instance_id=iid)
