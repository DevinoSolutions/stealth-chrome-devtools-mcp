"""T-24648: a re-resolve must not land on an element that was already on the page.

Resolution takes the FIRST match. When the page REMOVES the element a tool
resolved and the selector names several, the next match becomes the first, and
the re-run of ``element_resolution.retry_detached`` -- shared by ``click_element``
(T-10034), ``select_option``, ``upload_file`` and ``get_element_state``
(T-23749) -- used to act on it and answer ok. What tells that from the successor
of a re-render is that the next match is in the document snapshot the first
attempt resolved from, and a successor the page created afterwards is not.

Hermetic: the departure is Chrome's own reply (``fakes.left_the_document``) and
the snapshot is a tree of nodes holding the ``backend_node_id`` of every element
on the page when the first attempt resolved. What a REAL Chrome does through all
four tools is ``tests/test_e2e_reresolve_identity.py``. Every test is bounded: a
hang fails in seconds.
"""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace

import pytest
from nodriver import cdp

from fakes import (
    FakeClickTarget,
    FakeFileInput,
    FakeSelect,
    FakeTab,
    left_the_document,
)
from stealth_chrome_devtools_mcp.embedded.dom_handler import DOMHandler
from stealth_chrome_devtools_mcp.embedded.element_resolution import (
    resolve_by_text,
    resolve_element,
    retry_detached,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("instant_element_wait"),
]

SELECTOR = "button"
BOUND_S = 10.0
REFUSAL = "already on the page"


async def _bounded(awaitable):
    """No global pytest timeout exists: a hang must FAIL within seconds."""
    return await asyncio.wait_for(awaitable, BOUND_S)


_IDS = itertools.count(100)


def _number(*elements) -> None:
    """Give each element a ``backend_node_id`` of its own (once).

    The doubles all answer 1, which is no identity.
    """
    for element in elements:
        if not hasattr(element, "numbered"):
            element.backend_node_id = cdp.dom.BackendNodeId(next(_IDS))
            element.numbered = True


def _page_holding(*elements, root_id=None, url=None) -> SimpleNamespace:
    """The document snapshot of a page that holds exactly these elements.

    ``root_id`` and ``url`` are the document node's ``backend_node_id`` and
    ``document_url``, which is what says WHICH document a snapshot is of.
    """
    _number(*elements)
    return SimpleNamespace(
        backend_node_id=root_id,
        document_url=url,
        children=[
            SimpleNamespace(
                backend_node_id=element.backend_node_id, children=[], shadow_roots=None
            )
            for element in elements
        ],
        shadow_roots=None,
    )


def _resolved_from(snapshot, *elements) -> None:
    """Mark ``elements`` as resolved from ``snapshot`` (what nodriver does)."""
    for element in elements:
        element.tree = snapshot


class _Rerendering:
    """A page whose resolutions answer a queue of elements; the last one stays."""

    def __init__(self, *elements) -> None:
        self._elements = list(elements)
        self.resolutions = 0

    async def query_selector(self, selector, *args, **kwargs):
        self.resolutions += 1
        if len(self._elements) > 1:
            return self._elements.pop(0)
        return self._elements[0]


class _GoneSelect(FakeSelect):
    """A ``<select>`` the page removed: every call addressing it raises the departure."""

    async def apply(self, js_function, *args, **kwargs):
        raise left_the_document()


class _GoneFileInput(FakeFileInput):
    async def send_file(self, *paths):
        raise left_the_document()


@pytest.fixture
def a_file(tmp_path):
    path = tmp_path / "avatar.png"
    path.write_bytes(b"x" * 12)
    return str(path)


def _presses(target: FakeClickTarget) -> list:
    return [land for land in target.landings if land[0] == "mousePressed"]


class _ReplacingTab(FakeTab):
    """``FakeTab`` whose each resolution answers the next element of the queue."""

    def __init__(self, *targets: FakeClickTarget) -> None:
        super().__init__(select_result=targets[0])
        self._queue = list(targets)

    async def query_selector(self, selector, *args, **kwargs):
        if self._queue:
            self._select_result = self._queue.pop(0)
        return await super().query_selector(selector, *args, **kwargs)


# ---------------------------------------------------------------------------
# click_element
# ---------------------------------------------------------------------------


async def test_click_refuses_the_next_match_of_a_removed_element():
    """RED before the fix: the next button was clicked and the call said ok."""
    gone = FakeClickTarget(detached=True)
    next_match = FakeClickTarget()
    _resolved_from(_page_holding(gone, next_match), gone, next_match)
    tab = _ReplacingTab(gone, next_match)

    with pytest.raises(ToolError, match=REFUSAL):
        await _bounded(DOMHandler.click_element(tab, SELECTOR))

    assert _presses(gone) == [] and _presses(next_match) == []
    assert "click" not in next_match.calls, "not even the synthetic click"


async def test_click_lands_on_a_successor_the_page_created_after_the_resolution():
    """What the re-resolve is for: a node the first snapshot does not hold."""
    gone = FakeClickTarget(detached=True)
    other = FakeClickTarget()
    successor = FakeClickTarget()
    _resolved_from(_page_holding(gone, other), gone)
    _resolved_from(_page_holding(successor, other), successor)
    tab = _ReplacingTab(gone, successor)

    result = await _bounded(DOMHandler.click_element(tab, SELECTOR))

    assert len(_presses(successor)) == 1 and _presses(gone) == []
    assert result["dispatch"] == "coordinate"


async def test_click_lands_on_the_very_element_that_came_back():
    """A node the page took out and put back is the same element, though it is
    in the snapshot: its own id is not "another element that was there"."""
    gone = FakeClickTarget(detached=True)
    back = FakeClickTarget()
    snapshot = _page_holding(gone)
    back.backend_node_id = gone.backend_node_id
    _resolved_from(snapshot, gone, back)
    tab = _ReplacingTab(gone, back)

    await _bounded(DOMHandler.click_element(tab, SELECTOR))

    assert len(_presses(back)) == 1


async def test_click_cannot_tell_an_element_that_carries_no_snapshot():
    """No snapshot, no question to ask: the re-resolve lands as it always did."""
    gone = FakeClickTarget(detached=True)
    fresh = FakeClickTarget()
    assert not hasattr(gone, "tree") and not hasattr(fresh, "tree")
    _number(gone, fresh)
    tab = _ReplacingTab(gone, fresh)

    await _bounded(DOMHandler.click_element(tab, SELECTOR))

    assert len(_presses(fresh)) == 1


# ---------------------------------------------------------------------------
# select_option / upload_file / get_element_state: the same refusal
# ---------------------------------------------------------------------------


async def test_select_option_refuses_the_next_match_of_a_removed_select():
    """RED before the fix: the next select was written and answered ``changed``."""
    gone, next_match = _GoneSelect(), FakeSelect()
    _resolved_from(_page_holding(gone, next_match), gone, next_match)
    tab = _Rerendering(gone, next_match)

    with pytest.raises(ToolError, match=REFUSAL):
        await _bounded(DOMHandler.select_option(tab, "select", value="three"))

    assert next_match.events == [], "nothing reached the next select"


async def test_select_option_writes_to_a_successor_the_page_created():
    gone, successor = _GoneSelect(), FakeSelect()
    _resolved_from(_page_holding(gone), gone, successor)
    tab = _Rerendering(gone, successor)

    record = await _bounded(DOMHandler.select_option(tab, "select", value="three"))

    assert record["changed"] is True and tab.resolutions == 2


async def test_upload_file_refuses_the_next_match_of_a_removed_input(a_file):
    """RED before the fix: the files went to the next input, ``attached: 1``."""
    gone, next_match = _GoneFileInput(), FakeFileInput()
    _resolved_from(_page_holding(gone, next_match), gone, next_match)
    tab = _Rerendering(gone, next_match)

    with pytest.raises(ToolError, match=REFUSAL):
        await _bounded(DOMHandler.upload_file(tab, "input[type=file]", [a_file]))

    assert next_match.sent == []


async def test_upload_file_attaches_to_a_successor_the_page_created(a_file):
    gone, successor = _GoneFileInput(), FakeFileInput()
    _resolved_from(_page_holding(gone), gone, successor)
    tab = _Rerendering(gone, successor)

    record = await _bounded(DOMHandler.upload_file(tab, "input[type=file]", [a_file]))

    assert record["attached"] == 1 and len(successor.sent) == 1


async def test_get_element_state_refuses_the_next_match_of_a_removed_element():
    """RED before the fix: the state of the next element came back as the state
    of the selector."""
    gone = FakeClickTarget(tag="li", element_id="old", detached=True)
    next_match = FakeClickTarget(tag="li", element_id="next")
    _resolved_from(_page_holding(gone, next_match), gone, next_match)
    tab = _Rerendering(gone, next_match)

    with pytest.raises(ToolError, match=REFUSAL):
        await _bounded(DOMHandler.get_element_state(tab, "li"))


async def test_get_element_state_reads_a_successor_the_page_created():
    gone = FakeClickTarget(tag="li", element_id="old", detached=True)
    successor = FakeClickTarget(tag="li", element_id="new")
    _resolved_from(_page_holding(gone), gone, successor)
    tab = _Rerendering(gone, successor)

    state = await _bounded(DOMHandler.get_element_state(tab, "li"))

    assert state["attributes"] == {"id": "new"}


# ---------------------------------------------------------------------------
# click_element(text_match=...): the text path asks the same question
# ---------------------------------------------------------------------------


class _TextTab:
    """A page answering ``find_element_by_text`` from a queue; the last one stays."""

    def __init__(self, *elements) -> None:
        self._elements = list(elements)

    async def find_element_by_text(self, text, best_match=True):
        if len(self._elements) > 1:
            return self._elements.pop(0)
        return self._elements[0]


async def _resolve_by_text_twice(tab, first_departs: bool):
    runs = []

    async def attempt(budget):
        found = await resolve_by_text(tab, "Save", timeout=budget)
        runs.append(found)
        if len(runs) == 1 and first_departs:
            raise left_the_document()
        return found

    return await _bounded(retry_detached("by text", attempt, 1.0)), runs


async def test_the_text_path_refuses_the_next_match_of_a_removed_element():
    """RED before the fix: ``click_element(text_match=...)`` re-resolved to the next
    element holding that text and clicked it."""
    gone, next_match = FakeClickTarget(), FakeClickTarget()
    _resolved_from(_page_holding(gone, next_match), gone, next_match)

    with pytest.raises(ToolError, match=REFUSAL):
        await _resolve_by_text_twice(_TextTab(gone, next_match), True)


async def test_the_text_path_lands_on_a_successor_the_page_created():
    gone, successor = FakeClickTarget(), FakeClickTarget()
    _resolved_from(_page_holding(gone), gone, successor)

    answer, runs = await _resolve_by_text_twice(_TextTab(gone, successor), True)

    assert answer is successor and runs == [gone, successor]


# ---------------------------------------------------------------------------
# one document only: node ids count per renderer process
# ---------------------------------------------------------------------------


async def test_an_id_the_old_document_holds_is_no_match_after_a_cross_process_navigation():
    """Backend node ids restart in a new renderer process, so a node of the page the
    tab navigated to can carry an id the OLD snapshot holds. The documents differ
    (another origin), so the old snapshot is not searched and the click lands."""
    gone = FakeClickTarget(detached=True)
    other = FakeClickTarget()
    landed = FakeClickTarget()
    _number(gone, other, landed)
    landed.backend_node_id = other.backend_node_id  # the collision
    _resolved_from(
        _page_holding(gone, other, root_id=1, url="http://127.0.0.1:1/a"), gone
    )
    _resolved_from(_page_holding(landed, root_id=1, url="http://localhost:1/a"), landed)
    tab = _ReplacingTab(gone, landed)

    await _bounded(DOMHandler.click_element(tab, SELECTOR))

    assert len(_presses(landed)) == 1


async def test_a_route_change_of_one_document_is_still_that_document():
    """``pushState`` changes the path, not the origin: the old snapshot is searched."""
    gone, next_match = FakeClickTarget(detached=True), FakeClickTarget()
    _number(gone, next_match)
    _resolved_from(
        _page_holding(gone, next_match, root_id=1, url="http://x.test/list"), gone
    )
    _resolved_from(
        _page_holding(next_match, root_id=1, url="http://x.test/other"), next_match
    )
    tab = _ReplacingTab(gone, next_match)

    with pytest.raises(ToolError, match=REFUSAL):
        await _bounded(DOMHandler.click_element(tab, SELECTOR))

    assert _presses(next_match) == []


# ---------------------------------------------------------------------------
# the one mechanism: scope of the check
# ---------------------------------------------------------------------------


async def test_the_check_belongs_to_a_run_of_retry_detached_and_ends_with_it():
    """Outside a run nothing is checked, and a second run starts with nothing
    remembered: an element resolved by an earlier call is not "the attempt before"."""
    first, second = FakeClickTarget(), FakeClickTarget()
    _resolved_from(_page_holding(first, second), first, second)
    tab = _Rerendering(first, second)

    assert await _bounded(resolve_element(tab, SELECTOR)) is first
    assert await _bounded(resolve_element(tab, SELECTOR)) is second

    async def attempt(budget):
        return await resolve_element(tab, SELECTOR, timeout=budget)

    assert await _bounded(retry_detached("resolve", attempt, 1.0)) is second


async def test_a_run_can_opt_out_of_the_check():
    """``type_text`` gates its successor itself and asks for no second gate."""
    gone, other = FakeClickTarget(), FakeClickTarget()
    _resolved_from(_page_holding(gone, other), gone, other)
    tab = _Rerendering(gone, other)
    runs = []

    async def attempt(budget):
        found = await resolve_element(tab, SELECTOR, timeout=budget)
        runs.append(found)
        if len(runs) == 1:
            raise left_the_document()
        return found

    answer = await _bounded(
        retry_detached("opted out", attempt, 1.0, same_element=False)
    )

    assert answer is other and runs == [gone, other]
