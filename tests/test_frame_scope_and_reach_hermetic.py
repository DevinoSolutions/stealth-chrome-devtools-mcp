"""The parts of frame reach that need no browser: what an answer may say of a frame's
URL, which document of a pierced tree is a frame's, and who sees a frame scope.

The browser-level behaviour (typing and clicking in same-origin, same-site and
out-of-process frames) is pinned in ``tests/test_e2e_frame_reach.py``.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import (
    element_resolution,
    frame_reach,
    frame_scope,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError


def _node(node_id: int, **fields) -> cdp.dom.Node:
    return cdp.dom.Node(
        node_id=cdp.dom.NodeId(node_id),
        backend_node_id=cdp.dom.BackendNodeId(node_id),
        node_type=1,
        node_name=fields.pop("node_name", "DIV"),
        local_name="div",
        node_value="",
        **fields,
    )


def test_a_frame_url_is_said_without_its_query_fragment_or_userinfo():
    assert (
        frame_reach.shown("https://user:pw@idmsa.apple.com:8443/auth?token=abc#x")
        == "https://idmsa.apple.com:8443/auth"
    )
    assert frame_reach.shown("about:blank?x=1") == "about:blank"
    assert len(frame_reach.shown("https://a.example/" + "p" * 500)) == 200


def test_a_frame_is_the_document_its_owner_holds_at_any_depth():
    inner_doc = _node(30, node_name="#document", frame_id=cdp.page.FrameId("inner"))
    inner_owner = _node(
        20,
        node_name="IFRAME",
        frame_id=cdp.page.FrameId("inner"),
        content_document=inner_doc,
    )
    outer_doc = _node(
        12,
        node_name="#document",
        frame_id=cdp.page.FrameId("outer"),
        children=[inner_owner],
    )
    outer_owner = _node(
        10,
        node_name="IFRAME",
        frame_id=cdp.page.FrameId("outer"),
        content_document=outer_doc,
    )
    root = _node(1, node_name="#document", children=[outer_owner])

    assert frame_scope._document(root, "outer") is outer_doc
    assert frame_scope._document(root, "inner") is inner_doc
    assert frame_scope._document(root, "elsewhere") is None
    # the walk enters frames, which nodriver's own ``filter_recurse`` does not
    assert {n.node_id for n in frame_scope._walk(root)} == {1, 10, 12, 20, 30}


async def test_a_frame_scope_belongs_to_the_call_that_set_it_and_to_its_tab():
    class Tab:
        pass

    one, other = Tab(), Tab()
    seen: dict[str, str | None] = {}

    async def elsewhere() -> None:
        # a task started before the scope was set: its context never held it
        await started.wait()
        seen["other task"] = frame_scope.current(one)

    started = asyncio.Event()
    watcher = asyncio.create_task(elsewhere())
    with frame_scope.within(one, "frame-a"):
        seen["inside"] = frame_scope.current(one)
        seen["other tab"] = frame_scope.current(other)
        with frame_scope.within(one, "frame-b"):
            seen["nested"] = frame_scope.current(one)
        seen["after nested"] = frame_scope.current(one)
        started.set()
        await watcher
    seen["after"] = frame_scope.current(one)

    assert seen == {
        "inside": "frame-a",
        "other tab": None,
        "nested": "frame-b",
        "after nested": "frame-a",
        "other task": None,
        "after": None,
    }


def test_no_frame_leaves_the_scope_as_it_was():
    class Tab:
        pass

    tab = Tab()
    with frame_scope.within(tab, "frame-a"), frame_scope.within(tab, None):
        assert frame_scope.current(tab) == "frame-a"


# ----------------------------------------------- which frames are of the page's origin


def _frame(
    frame_id: str,
    url: str,
    origin: str,
    parent: str | None = None,
    *kids,
) -> object:
    """A frame tree node. ``origin`` is Chrome's own ``securityOrigin`` for the frame
    (``://`` for an opaque one, as measured in Chrome 15x)."""
    frame = cdp.page.Frame(
        id_=cdp.page.FrameId(frame_id),
        loader_id=cdp.network.LoaderId(f"loader-{frame_id}"),
        url=url,
        domain_and_registry="",
        security_origin=origin,
        mime_type="text/html",
        secure_context_type=cdp.page.SecureContextType.SECURE,
        cross_origin_isolated_context_type=(
            cdp.page.CrossOriginIsolatedContextType.NOT_ISOLATED
        ),
        gated_api_features=[],
        parent_id=None if parent is None else cdp.page.FrameId(parent),
    )
    return cdp.page.FrameTree(frame=frame, child_frames=list(kids) or None)


async def test_a_frame_is_of_the_pages_origin_only_with_every_frame_above_it():
    a, evil = "https://a.example", "https://evil.example"
    tree = _frame(
        "top",
        "https://a.example/page",
        a,
        None,
        _frame("same", "https://a.example/own", a, "top"),
        _frame("blank", "about:blank", a, "top"),  # holds what its creator wrote
        _frame("sibling", "https://b.a.example/x", "https://b.a.example", "top"),
        _frame(
            "theirs",
            "https://evil.example/widget",
            evil,
            "top",
            # the page's own origin again, but inside a third party's frame
            _frame("inside", "https://a.example/inner", a, "theirs"),
        ),
    )

    class Tab:
        browser = None

        async def send(self, command):
            return tree

    found = {f.frame_id: f.same_origin for f in await frame_reach._frames(Tab())}

    assert found == {
        "same": True,
        "blank": True,
        "sibling": False,
        "theirs": False,
        "inside": False,
    }


@pytest.mark.parametrize("opaque", ["://", "null", ""])
async def test_a_frame_with_an_opaque_origin_is_never_the_pages_own(opaque):
    """A sandboxed ``srcdoc`` is how webmail and previews show untrusted HTML. Its URL
    (``about:srcdoc``) says nothing; Chrome's security origin says it is opaque."""
    a = "https://a.example"
    tree = _frame(
        "top",
        "https://a.example/page",
        a,
        None,
        _frame("sandboxed", "about:srcdoc", opaque, "top"),
        _frame("plain", "about:srcdoc", a, "top"),
    )

    class Tab:
        browser = None

        async def send(self, command):
            return tree

    found = {f.frame_id: f.same_origin for f in await frame_reach._frames(Tab())}

    assert found == {"sandboxed": False, "plain": True}


async def test_a_page_with_an_opaque_origin_has_no_frame_of_its_own_origin():
    tree = _frame(
        "top",
        "about:blank",
        "://",
        None,
        _frame("x", "about:srcdoc", "://", "top"),
    )

    class Tab:
        browser = None

        async def send(self, command):
            return tree

    found = {f.frame_id: f.same_origin for f in await frame_reach._frames(Tab())}

    assert found == {"x": False}


def test_a_walk_can_stay_in_its_own_document():
    inner_doc = _node(30, node_name="#document", frame_id=cdp.page.FrameId("inner"))
    inner_owner = _node(
        20,
        node_name="IFRAME",
        frame_id=cdp.page.FrameId("inner"),
        content_document=inner_doc,
    )
    outer_doc = _node(
        12,
        node_name="#document",
        frame_id=cdp.page.FrameId("outer"),
        children=[inner_owner],
    )

    own = {n.node_id for n in frame_scope._walk(outer_doc, frames=False)}

    # the frame's owner element is in this document, the frame's document is not
    assert own == {12, 20}


# --------------------------------------------- when a call that names no frame asks one


class _Page:
    """A tab whose own document holds nothing the selector names."""

    browser = None


@pytest.fixture
def quick(monkeypatch):
    """A short poll, and ``_frames`` / ``_match`` that say when they were asked."""
    monkeypatch.setattr(element_resolution, "_POLL_SECONDS", 0.02)
    asked: list[float] = []

    def frames(tab, *, own: bool, url="https://evil.example/widget"):
        async def listing(_tab):
            asked.append(time.monotonic())
            return [frame_reach._Frame(tab, "f1", url, "f1", own)]

        async def match(frame, selector, resolve):
            return "the-element"

        monkeypatch.setattr(frame_reach, "_frames", listing)
        monkeypatch.setattr(frame_reach, "_match", match)

    return asked, frames


async def _nothing(tab, selector, timeout=0):
    return None


async def test_the_page_keeps_the_whole_wait_before_any_frame_is_asked(quick):
    """A frame that matches from the first moment (a third party's widget) cannot beat
    a page element that appears later within the caller's own timeout."""
    asked, frames = quick
    page = _Page()
    frames(page, own=True, url="https://a.example/own")
    started = time.monotonic()
    calls = 0

    async def draws_late(tab, selector, timeout=0):
        nonlocal calls
        calls += 1
        return "the-page-element" if time.monotonic() - started > 0.3 else None

    reached = await frame_reach.find(page, "#pw", None, 1.0, draws_late)

    assert reached.element == "the-page-element"
    assert reached.url is None
    assert asked == []  # no frame was asked at all
    assert calls > 3


async def test_a_frame_of_the_pages_origin_is_asked_once_when_the_wait_is_over(quick):
    asked, frames = quick
    page = _Page()
    frames(page, own=True, url="https://a.example/own")
    started = time.monotonic()

    reached = await frame_reach.find(page, "#pw", None, 0.3, _nothing)

    assert reached.element == "the-element"
    assert reached.url == "https://a.example/own"
    assert len(asked) == 1
    assert asked[0] - started >= 0.3


async def test_a_frame_of_another_origin_is_refused_by_name_only_when_the_wait_is_over(
    quick,
):
    asked, frames = quick
    page = _Page()
    frames(page, own=False)
    started = time.monotonic()

    with pytest.raises(ToolError, match="another origin") as caught:
        await frame_reach.find(page, "#pw", None, 0.3, _nothing)

    assert time.monotonic() - started >= 0.3  # not at once: the page may still draw it
    assert "https://evil.example/widget" in str(caught.value)
    assert "frame=" in str(caught.value)


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
async def test_a_blank_frame_is_no_frame_at_all(quick, blank):
    """Models send an empty string for an optional argument. It must not be a substring
    that matches every frame, which skipped the page and the origin rule."""
    asked, frames = quick
    page = _Page()
    frames(page, own=False)

    async def own(tab, selector, timeout=0):
        return "the-page-element"

    reached = await frame_reach.find(page, "#pw", blank, 1.0, own)

    assert reached.element == "the-page-element"
    assert asked == []
    with pytest.raises(ToolError, match="another origin"):
        await frame_reach.find(page, "#pw", blank, 0.1, _nothing)


async def test_a_frame_that_is_named_is_asked_at_once_whatever_its_origin(quick):
    asked, frames = quick
    page = _Page()
    frames(page, own=False)
    started = time.monotonic()

    reached = await frame_reach.find(page, "#pw", "evil.example", 2.0, _nothing)

    assert reached.url == "https://evil.example/widget"
    assert asked[0] - started < 0.2


async def test_the_pages_own_field_wins_whenever_it_is_found(quick):
    asked, frames = quick
    page = _Page()
    frames(page, own=False)

    async def own(tab, selector, timeout=0):
        return "the-page-element"

    reached = await frame_reach.find(page, "#pw", None, 2.0, own)

    assert reached.element == "the-page-element"
    assert reached.url is None
    assert asked == []


# ------------------------------------------------------- what ``frame=`` may match


def _at(url: str) -> object:
    return frame_reach._Frame(None, "f", url, None, False)


@pytest.mark.parametrize(
    ("url", "wanted", "matches"),
    [
        # a host: that host or a subdomain of it, never a substring
        ("https://github.com/login", "github.com", True),
        ("https://login.github.com/session", "github.com", True),
        ("https://LOGIN.GitHub.com/x", "github.COM", True),
        ("https://notgithub.com/x", "github.com", False),
        ("https://github.com.evil.test/x", "github.com", False),
        ("https://ads.example/x?next=https://github.com", "github.com", False),
        ("https://ads.example/x#github.com", "github.com", False),
        ("https://ads.example/github.com/x", "github.com", False),
        ("https://b.localhost:4430/form", "b.localhost:4430", True),
        ("https://b.localhost:4430/form", "b.localhost", True),
        ("https://b.localhost:4430/form", "localhost:9", False),
        # a path: a piece of the frame's path, the query and fragment never matched
        ("https://idmsa.apple.com/appleauth/auth/signin?x=1", "/appleauth", True),
        ("https://idmsa.apple.com/appleauth/auth", "/auth/signin", False),
        ("https://ads.example/x?u=/appleauth", "/appleauth", False),
        ("https://ads.example/x#/appleauth", "/appleauth", False),
        # host and path together: the host rule, then the path
        ("https://idmsa.apple.com/appleauth/x", "apple.com/appleauth", True),
        ("https://ads.example/apple.com/appleauth", "apple.com/appleauth", False),
        ("https://ads.example/appleauth", "apple.com/appleauth", False),
        # a frame with no host (about:blank) is matched by no host
        ("about:blank", "github.com", False),
    ],
)
def test_frame_matches_a_host_or_a_path_and_never_the_query(url, wanted, matches):
    assert frame_reach._named(_at(url), wanted) is matches


def test_no_wanted_frame_matches_every_frame():
    assert frame_reach._named(_at("https://a.example/x"), None)


@pytest.mark.parametrize(
    ("given", "expected"),
    [(None, None), ("", None), ("  ", None), (" b.localhost ", "b.localhost")],
)
def test_given_reads_a_blank_frame_as_none_given(given, expected):
    assert frame_reach.given(given) == expected


# ----------------------------------- what a call that is refused tells the caller to pass


async def test_the_refusal_names_the_frame_and_the_exact_frame_value_to_pass(quick):
    asked, frames = quick
    page = _Page()
    frames(page, own=False, url="https://evil.example:8443/widget?token=secret")

    with pytest.raises(ToolError, match="another origin") as caught:
        await frame_reach.find(page, "#pw", None, 0.1, _nothing)

    message = str(caught.value)
    assert 'frame="evil.example"' in message
    assert "https://evil.example:8443/widget" in message
    assert "secret" not in message  # a query can hold a token


async def test_the_frame_value_is_narrowed_until_it_names_only_that_frame(
    quick, monkeypatch
):
    """Two third-party frames on one host: the host alone would be refused as
    ambiguous, so the value the refusal suggests includes the path."""
    page = _Page()
    one = frame_reach._Frame(page, "f1", "https://evil.example/pay", "f1", False)
    two = frame_reach._Frame(page, "f2", "https://evil.example/ads", "f2", False)
    other = frame_reach._Frame(page, "f3", "https://other.example/x", "f3", False)
    srcdoc = frame_reach._Frame(page, "f4", "about:srcdoc", "f4", False)

    async def listing(_tab):
        return [one, two, other, srcdoc]

    async def match(frame, selector, resolve):
        return None if frame.frame_id == "f2" else "the-element"

    monkeypatch.setattr(frame_reach, "_frames", listing)
    monkeypatch.setattr(frame_reach, "_match", match)

    with pytest.raises(ToolError, match="another origin") as caught:
        await frame_reach.find(page, "#pw", None, 0.05, _nothing)

    message = str(caught.value)
    assert 'frame="evil.example/pay"' in message
    assert 'frame="other.example"' in message
    assert 'frame="about:srcdoc"' in message
    assert "evil.example/ads" not in message  # it did not match the selector
    # and every value names its own frame, and no other one
    for wanted, who in (
        ("evil.example/pay", "f1"),
        ("other.example", "f3"),
        ("about:srcdoc", "f4"),
    ):
        assert [
            f.frame_id
            for f in (one, two, other, srcdoc)
            if frame_reach._named(f, wanted)
        ] == [who]


async def test_locate_answers_none_when_nothing_is_there_and_find_raises(
    quick, monkeypatch
):
    asked, frames = quick
    page = _Page()
    frames(page, own=True, url="https://a.example/own")

    async def match(frame, selector, resolve):
        return None

    monkeypatch.setattr(frame_reach, "_match", match)

    assert await frame_reach.locate(page, "#pw", None, 0.05, _nothing) is None
    with pytest.raises(ToolError, match=r"^Select element not found: #pw$"):
        await frame_reach.find(page, "#pw", None, 0.05, _nothing, noun="Select element")


async def test_a_retry_looks_from_the_page_not_from_below_the_frame_it_found_the_element_in(
    monkeypatch,
):
    """``Locator`` is called again for each re-run of an act (the element re-rendered
    between the find and the act). An out-of-process frame has a tab of its own, and the
    first find leaves ``tab`` there for the reads the caller makes: the second find must
    still start from the PAGE, whose frames it lists, not from that frame's tab, which
    has no frame named ``evil.example`` below it (2026-12-25)."""
    page, frame_tab = _Page(), _Page()
    asked: list[object] = []

    async def listing(tab):
        asked.append(tab)
        if tab is not page:
            return []  # nothing below the frame
        url = "https://evil.example/widget"
        return [frame_reach._Frame(frame_tab, "f1", url, None, False)]

    async def match(frame, selector, resolve):
        return "the-element"

    monkeypatch.setattr(frame_reach, "_frames", listing)
    monkeypatch.setattr(frame_reach, "_match", match)
    monkeypatch.setattr(frame_reach.element_lineage, "keep", lambda *_: None)
    where = frame_reach.Locator(page, "#sel", "evil.example")

    first = await where(0.05, _nothing, "Select element")
    again = await where(0.05, _nothing, "Select element")

    assert (first.element, again.element) == ("the-element", "the-element")
    assert where.tab is frame_tab  # the reads of the caller go to the frame's tab
    assert where.url == "https://evil.example/widget"
    assert asked and all(tab is page for tab in asked)


async def test_an_element_the_caller_does_not_accept_is_not_a_match(quick):
    """``wait_for_element`` waits for an element that is visible, or holds a text: the
    element a frame has but not in that state is not the one waited for, in the page
    or in a frame."""
    asked, frames = quick
    page = _Page()
    frames(page, own=True, url="https://a.example/own")
    seen: list[str | None] = []

    async def accept(at):
        seen.append(at.url)
        return (
            at.url is not None
        )  # the page's element is not in the state; the frame's is

    async def own(tab, selector, timeout=0):
        return "the-page-element"

    reached = await frame_reach.locate(page, "#pw", None, 0.2, own, accept=accept)

    assert reached.element == "the-element"
    assert reached.url == "https://a.example/own"
    assert seen[0] is None and seen[-1] == "https://a.example/own"


# ------------------------------------- the whole-call limit follows the caller's wait


@pytest.fixture
def limits(monkeypatch):
    """Every tool of the section, with its tab and its whole-call limit captured."""
    from stealth_chrome_devtools_mcp.embedded import tool_runtime as rt
    from stealth_chrome_devtools_mcp.embedded.tool_sections import element_interaction

    seen: list[float] = []

    async def tab_of(manager, instance_id):
        return object()

    async def capture(coro, timeout=0, instance_id=""):
        coro.close()
        seen.append(timeout if timeout > 0 else rt.CDP_OPERATION_TIMEOUT)
        return []

    monkeypatch.setattr(element_interaction, "_require_tab", tab_of)
    monkeypatch.setattr(rt, "_with_cdp_timeout", capture)
    return element_interaction, seen


async def test_a_wait_never_uses_up_the_whole_call_limit_it_runs_in(limits, tmp_path):
    """``click_element(timeout=40000)`` waited 40 s inside the default 30 s limit and
    answered a timeout, never the frame pass that follows the wait. The limit is the
    wait plus time for the frames, whatever the wait is, for every tool that has one."""
    section, seen = limits
    source = tmp_path / "s.txt"
    source.write_text("x")
    wait, reserve = 60.0, 10.0

    for name, make in (
        ("click_element", lambda: section.click_element("i", "#a", timeout=60_000)),
        ("wait_for_element", lambda: section.wait_for_element("i", "#a", 60_000)),
        (
            "upload_file",
            lambda: section.upload_file("i", "#a", str(source), timeout=60_000),
        ),
    ):
        seen.clear()
        await make()
        assert seen[-1] >= wait + reserve, name

    default = element_resolution._DEFAULT_WAIT_SECONDS
    for name, make in (
        ("type_text", lambda: section.type_text("i", "#a", "x")),
        ("type_secret", lambda: section.type_secret("i", "#a", str(source))),
        ("paste_text", lambda: section.paste_text("i", "#a", "x")),
        ("select_option", lambda: section.select_option("i", "#a", value="b")),
        ("get_element_state", lambda: section.get_element_state("i", "#a")),
        ("query_elements", lambda: section.query_elements("i", "#a")),
    ):
        seen.clear()
        await make()
        assert seen[-1] >= default + reserve, name
