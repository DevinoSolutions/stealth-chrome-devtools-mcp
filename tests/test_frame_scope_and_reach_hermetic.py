"""The parts of frame reach that need no browser: what an answer may say of a frame's
URL, which document of a pierced tree is a frame's, and who sees a frame scope.

The browser-level behaviour (typing and clicking in same-origin, same-site and
out-of-process frames) is pinned in ``tests/test_e2e_frame_reach.py``.
"""

from __future__ import annotations

import asyncio

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import frame_reach, frame_scope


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
