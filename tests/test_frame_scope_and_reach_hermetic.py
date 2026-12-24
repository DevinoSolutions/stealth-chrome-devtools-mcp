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


def _frame(frame_id: str, url: str, parent: str | None = None, *kids) -> object:
    frame = cdp.page.Frame(
        id_=cdp.page.FrameId(frame_id),
        loader_id=cdp.network.LoaderId(f"loader-{frame_id}"),
        url=url,
        domain_and_registry="",
        security_origin="",
        mime_type="text/html",
        secure_context_type=cdp.page.SecureContextType.SECURE,
        cross_origin_isolated_context_type=(
            cdp.page.CrossOriginIsolatedContextType.NOT_ISOLATED
        ),
        gated_api_features=[],
        parent_id=None if parent is None else cdp.page.FrameId(parent),
    )
    return cdp.page.FrameTree(frame=frame, child_frames=list(kids) or None)


def test_an_origin_is_scheme_host_and_port_with_the_default_port_written_or_not():
    page = frame_reach._origin("https://a.example/login?x=1")

    assert frame_reach._of_origin("https://a.example:443/other", page)
    assert frame_reach._of_origin("https://A.example/x", page)
    assert not frame_reach._of_origin("http://a.example/x", page)
    assert not frame_reach._of_origin("https://a.example:8443/x", page)
    assert not frame_reach._of_origin("https://b.a.example/x", page)  # a sibling site
    assert not frame_reach._of_origin("https://a.example.evil.test/x", page)
    assert not frame_reach._of_origin("data:text/html,x", page)


def test_a_frame_with_no_address_of_its_own_inherits_its_creators_origin():
    page = frame_reach._origin("https://a.example/")

    assert frame_reach._of_origin("about:blank", page)
    assert frame_reach._of_origin("about:srcdoc", page)


async def test_a_frame_is_of_the_pages_origin_only_with_every_frame_above_it():
    tree = _frame(
        "top",
        "https://a.example/page",
        None,
        _frame("same", "https://a.example/own", "top"),
        _frame(
            "theirs",
            "https://evil.example/widget",
            "top",
            # the page's own origin again, but inside a third party's frame
            _frame("inside", "https://a.example/inner", "theirs"),
        ),
    )

    class Tab:
        browser = None

        async def send(self, command):
            return tree

    found = {f.frame_id: f.same_origin for f in await frame_reach._frames(Tab())}

    assert found == {"same": True, "theirs": False, "inside": False}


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
    """A tab whose ``document.readyState`` is ``state`` and whose own document holds
    nothing the selector names."""

    def __init__(self, state: str) -> None:
        self.state = state

    async def evaluate(self, expression: str) -> str:
        return self.state


@pytest.fixture
def quick(monkeypatch):
    """A short poll and grace, and ``_frames`` / ``_match`` that say what was asked."""
    monkeypatch.setattr(element_resolution, "_POLL_SECONDS", 0.02)
    monkeypatch.setattr(frame_reach, "FRAME_GRACE_SECONDS", 0.1)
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


async def test_no_frame_is_asked_while_the_page_is_still_loading(quick):
    asked, frames = quick
    page = _Page("loading")
    frames(page, own=True)

    with pytest.raises(ToolError, match="Element not found"):
        await frame_reach.find(page, "#pw", None, 0.4, _nothing)

    assert asked == []


async def test_a_frame_of_the_pages_origin_is_asked_only_after_the_grace(quick):
    asked, frames = quick
    page = _Page("complete")
    frames(page, own=True, url="https://a.example/own")
    started = time.monotonic()

    reached = await frame_reach.find(page, "#pw", None, 2.0, _nothing)

    assert reached.element == "the-element"
    assert reached.url == "https://a.example/own"
    assert asked[0] - started >= frame_reach.FRAME_GRACE_SECONDS


async def test_a_frame_of_another_origin_is_refused_by_name_when_none_was_asked_for(
    quick,
):
    asked, frames = quick
    page = _Page("complete")
    frames(page, own=False)

    with pytest.raises(ToolError, match="another origin") as caught:
        await frame_reach.find(page, "#pw", None, 2.0, _nothing)

    assert "https://evil.example/widget" in str(caught.value)
    assert "frame=" in str(caught.value)


async def test_a_frame_that_is_named_is_asked_at_once_whatever_its_origin(quick):
    asked, frames = quick
    page = _Page("loading")  # not even loaded: a named frame is not made to wait
    frames(page, own=False)
    started = time.monotonic()

    reached = await frame_reach.find(page, "#pw", "evil", 2.0, _nothing)

    assert reached.url == "https://evil.example/widget"
    assert asked[0] - started < frame_reach.FRAME_GRACE_SECONDS


async def test_the_pages_own_field_wins_whenever_it_is_found(quick):
    asked, frames = quick
    page = _Page("complete")
    frames(page, own=False)

    async def own(tab, selector, timeout=0):
        return "the-page-element"

    reached = await frame_reach.find(page, "#pw", None, 2.0, own)

    assert reached.element == "the-page-element"
    assert reached.url is None
    assert asked == []
