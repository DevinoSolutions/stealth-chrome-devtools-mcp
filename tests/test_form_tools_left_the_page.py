"""T-23749: ``select_option``, ``upload_file`` and ``get_element_state`` when the
element they resolved is replaced before they are done with it.

``click_element`` re-resolves an element the page removed or re-rendered between
its resolution and its first input (T-10034, ``tests/test_element_left_the_page.py``).
These three resolved once and used the node they got: a framework re-render
between the two failed the call with Chrome's "No node with given id found", or
(``get_element_state``) with "left the page after it was resolved", for a control
that was still on the page under the same selector.

The contract pinned here is ``click_element``'s, tool by tool:

* **before anything is sent** -- the whole attempt is re-run against the element
  the page holds NOW (``element_resolution.retry_detached``), bounded, and what
  is written lands exactly once, on the successor;
* **after the write may have landed** -- never re-run. ``upload_file``'s read of
  the ``FileList`` happens after ``DOM.setFileInputFiles`` succeeded, and a page
  that uploads on ``change`` has already heard it, so a departure there is a
  ``ToolError`` that says the files were sent and were not sent again;
* **nothing matches any more** -- a ``ToolError`` that says so, never a raw CDP
  error.

Hermetic. The departure is Chrome's own reply built from nodriver's
``ProtocolException`` (``fakes.left_the_document``), raised by the call that
addresses the node, exactly where ``Element.apply`` / ``Element.send_file``
raise it; which of the page's replies a REAL select / file input gets is
``tests/test_e2e_form_tools_left_the_page.py``. Every test is bounded: a hang
fails in seconds.
"""

from __future__ import annotations

import asyncio

import pytest

from fakes import FakeClickTarget, FakeFileInput, FakeSelect, left_the_document
from stealth_chrome_devtools_mcp.embedded.dom_handler import DOMHandler
from stealth_chrome_devtools_mcp.embedded.element_box import ElementBoxError
from stealth_chrome_devtools_mcp.embedded.element_resolution import _MAX_RESOLVES
from stealth_chrome_devtools_mcp.embedded.page_natives import FrameGone, ReadError
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("instant_element_wait"),
]

SELECTOR = "#target"
BOUND_S = 10.0


async def _bounded(awaitable):
    """No global pytest timeout exists: a hang must FAIL within seconds."""
    return await asyncio.wait_for(awaitable, BOUND_S)


class _Rerendering:
    """A page that re-renders: each resolution answers the element it holds NOW.

    The queue is what the page held at each successive resolution; the last
    entry is what it holds from then on.
    """

    def __init__(self, *elements) -> None:
        self._elements = list(elements)
        self.resolutions = 0

    async def query_selector(self, selector, *args, **kwargs):
        self.resolutions += 1
        if len(self._elements) > 1:
            return self._elements.pop(0)
        return self._elements[0]

    async def query_selector_all(self, selector, *args, **kwargs):
        return [await self.query_selector(selector)]


# ---------------------------------------------------------------------------
# doubles: a select / file input whose node the page replaced
# ---------------------------------------------------------------------------


class _ReplacedSelect(FakeSelect):
    """A ``<select>`` the page has replaced: Chrome no longer holds the node.

    Every call that addresses the node (``Element.apply``, which is also what
    the connectivity read rides on) starts with ``DOM.resolveNode``; Chrome
    answers that with the departure, so the call raises BEFORE its script runs
    and the control is left exactly as it was. ``only_write`` is the page that
    replaces it AFTER the options were read: just the write is refused.
    """

    def __init__(self, *args, only_write: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.only_write = only_write

    async def apply(self, js_function, *args, **kwargs):
        if not self.only_write or "dispatchEvent" in js_function:
            self.apply_calls.append(js_function)
            raise left_the_document()
        return await super().apply(js_function, *args, **kwargs)


class _RemovedOnWrite(FakeSelect):
    """The page removes the select just after the write landed on it."""

    async def apply(self, js_function, *args, **kwargs):
        answer = await super().apply(js_function, *args, **kwargs)
        if "dispatchEvent" in js_function:
            self.disconnected = True
        return answer


class _ReplacedFileInput(FakeFileInput):
    """A file input the page replaces: ``DOM.setFileInputFiles`` addresses a node
    Chrome no longer holds (``send_gone``), or the READ of the list AFTER the
    files went in does (``read_gone``)."""

    def __init__(self, *args, send_gone: bool = False, read_gone: bool = False, **kw):
        super().__init__(*args, **kw)
        self.send_gone = send_gone
        self.read_gone = read_gone

    async def send_file(self, *paths):
        if self.send_gone:
            raise left_the_document()
        await super().send_file(*paths)

    async def apply(self, js_function, *args, **kwargs):
        if self.read_gone and self.sent:
            raise left_the_document()
        return await super().apply(js_function, *args, **kwargs)


class _RemovedOnSend(FakeFileInput):
    """The page removes the input just as the files land: the write is taken (by a
    node Chrome still resolves) and the read-back finds it out of the document."""

    async def send_file(self, *paths):
        await super().send_file(*paths)
        self.disconnected = True


@pytest.fixture
def a_file(tmp_path):
    path = tmp_path / "avatar.png"
    path.write_bytes(b"x" * 12)
    return str(path)


# ---------------------------------------------------------------------------
# select_option
# ---------------------------------------------------------------------------


async def test_select_option_re_resolves_a_select_replaced_before_it_was_read():
    """RED before the fix: ``Failed to select option: No node with given id
    found`` for a ``<select>`` the page had merely re-rendered."""
    gone = _ReplacedSelect()
    fresh = FakeSelect()
    tab = _Rerendering(gone, fresh)

    result = await _bounded(DOMHandler.select_option(tab, SELECTOR, value="three"))

    assert tab.resolutions == 2
    assert gone.events == [] and gone.selected_index == 0
    assert fresh.selected_index == 2
    assert fresh.events == ["input", "change"], "the pair fires once, on the successor"
    assert result["selected_index"] == 2 and result["changed"] is True


async def test_select_option_re_resolves_a_select_replaced_between_read_and_write():
    """The page re-renders AFTER the options were read and BEFORE the write: the
    write is refused at ``DOM.resolveNode``, so nothing was written and the
    whole attempt (a fresh read of the options too) is re-run."""
    gone = _ReplacedSelect(only_write=True)
    fresh = FakeSelect()
    tab = _Rerendering(gone, fresh)

    result = await _bounded(DOMHandler.select_option(tab, SELECTOR, text="Beta"))

    assert tab.resolutions == 2
    assert gone.events == [] and gone.selected_index == 0
    assert fresh.selected_index == 1
    assert fresh.events == ["input", "change"]
    assert result["selected_index"] == 1


async def test_select_option_writes_once_when_the_page_removes_the_select_after_the_write():
    """The page removes the select just AFTER the write landed on it -- which is
    what the page's own ``change`` handler does when it re-renders. The node was
    in the document when it was written, so the write was heard by the page and
    the answer is the write's own read-back. RED on c60982bb: the tool wrote
    again to the successor, firing every handler of the page a second time
    (measured in real Chrome: a re-sorted list changed three rows, an action
    select ran its action three times)."""
    removed = _RemovedOnWrite()
    fresh = FakeSelect()
    tab = _Rerendering(removed, fresh)

    result = await _bounded(DOMHandler.select_option(tab, SELECTOR, value="three"))

    assert tab.resolutions == 1, "nothing is resolved again after the write"
    assert removed.events == ["input", "change"]
    assert fresh.events == [] and fresh.selected_index == 0, "no second write"
    assert result["selected_index"] == 2 and result["changed"] is True


async def test_select_option_does_not_write_to_a_select_removed_after_it_was_read():
    """The page re-renders between the read of the options and the write. The
    write script asks whether the node is still in the document in the SAME task
    it writes in, so it answers the token and writes NOTHING: the removed node
    hears no ``change`` of its own (a removed node's listeners still fire for a
    ``dispatchEvent``), and the successor is written once. RED on c60982bb: the
    connectivity read was a separate call BEFORE the options were read, so this
    write landed on the dead node."""

    class _RemovedBeforeWrite(FakeSelect):
        async def apply(self, js_function, *args, **kwargs):
            if "dispatchEvent" in js_function:
                self.disconnected = True
            return await super().apply(js_function, *args, **kwargs)

    removed = _RemovedBeforeWrite()
    fresh = FakeSelect()
    tab = _Rerendering(removed, fresh)

    result = await _bounded(DOMHandler.select_option(tab, SELECTOR, value="three"))

    assert removed.events == [] and removed.selected_index == 0
    assert fresh.selected_index == 2 and fresh.events == ["input", "change"]
    assert tab.resolutions == 2 and result["selected_index"] == 2


@pytest.mark.parametrize("answer", [None, "not json", 7], ids=["none", "text", "int"])
async def test_select_option_does_not_run_again_for_a_write_it_could_not_read(answer):
    """Only the page's own "left the document" token is a departure. A write whose
    answer is not the promised record says nothing about the node: it may have
    landed, so it is a ``ToolError`` and the write is not sent again."""
    unreadable = FakeSelect(write_answer=answer)
    fresh = FakeSelect()
    tab = _Rerendering(unreadable, fresh)

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.select_option(tab, SELECTOR, value="three"))

    assert "could not read the selection" in str(caught.value), str(caught.value)
    assert tab.resolutions == 1 and fresh.events == []


async def test_select_option_does_not_write_to_a_select_the_page_removed():
    """Measured in real Chrome: a ``<select>`` the page removed but still
    references keeps taking the write, so the tool answered ``selected_index: 2,
    changed: true`` while the page's select still held option 0. RED before the
    fix: the selection and both events landed on the dead node."""
    removed = FakeSelect(disconnected=True)
    fresh = FakeSelect()
    tab = _Rerendering(removed, fresh)

    result = await _bounded(DOMHandler.select_option(tab, SELECTOR, value="three"))

    assert removed.selected_index == 0 and removed.events == []
    assert fresh.selected_index == 2 and fresh.events == ["input", "change"]
    assert tab.resolutions == 2 and result["selected_index"] == 2


async def test_select_option_gives_up_after_the_bound_and_says_what_was_not_done():
    tab = _Rerendering(*(_ReplacedSelect() for _ in range(_MAX_RESOLVES + 2)))

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.select_option(tab, SELECTOR, value="two"))

    message = str(caught.value)
    assert "left the page" in message and "before anything was selected" in message
    assert "No node with given id" not in message, message
    assert tab.resolutions == _MAX_RESOLVES


async def test_select_option_with_a_criterion_nothing_matches_is_not_re_run():
    """A ``ToolError`` of the tool's own is an answer, not a departure."""
    live = FakeSelect()
    tab = _Rerendering(live)

    with pytest.raises(ToolError, match="no option"):
        await _bounded(DOMHandler.select_option(tab, SELECTOR, value="nope"))

    assert tab.resolutions == 1 and live.events == []


# ---------------------------------------------------------------------------
# upload_file
# ---------------------------------------------------------------------------


async def test_upload_file_re_resolves_an_input_replaced_before_the_files_went_in(
    a_file,
):
    """RED before the fix: ``Failed to upload file: No node with given id found``
    for an ``<input type=file>`` the page had merely re-rendered."""
    gone = _ReplacedFileInput(send_gone=True)
    fresh = FakeFileInput()
    tab = _Rerendering(gone, fresh)

    result = await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert tab.resolutions == 2
    assert gone.files == []
    assert len(fresh.sent) == 1, "the files went to the successor exactly once"
    assert result["attached"] == 1 and result["requested"] == 1


async def test_upload_file_never_resends_after_the_files_went_in(a_file):
    """The files are in the input and the page may have uploaded them on its
    ``change``. A departure on the READ of the list afterwards is not a reason to
    attach them again, to a successor that would fire ``change`` a second time."""
    attached = _ReplacedFileInput(read_gone=True)
    fresh = FakeFileInput()
    tab = _Rerendering(attached, fresh)

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert len(attached.sent) == 1 and attached.files
    assert fresh.sent == [], "nothing is sent to the successor"
    assert tab.resolutions == 1
    assert "the send was not repeated" in str(caught.value), str(caught.value)
    assert "No node with given id" not in str(caught.value)


async def test_upload_file_answers_for_an_input_the_page_replaced_after_taking_the_files(
    a_file,
):
    """The page's own ``change`` handler replaces the input once the files landed
    (the usual component shape). The send reached a node that WAS in the
    document -- the probe on ``window`` heard Chrome's ``input`` -- so the page
    took the files once and the upload worked. RED on 3de44297: the read-back
    found the node gone and raised "the send was not repeated" for an upload that
    had succeeded."""
    removed = _RemovedOnSend()
    fresh = FakeFileInput()
    tab = _Rerendering(removed, fresh)

    result = await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert len(removed.sent) == 1 and fresh.sent == [], "sent once, never repeated"
    assert tab.resolutions == 1
    assert result["attached"] == 1 and result["replaced"] is True
    assert result["multiple"] is False and result["total_bytes"] is None
    assert (removed.armed_count, removed.read_count) == (1, 1), "probe disposed"


async def test_upload_file_refuses_to_report_files_sent_to_an_input_already_replaced(
    a_file,
):
    """The page replaced the input AFTER the connectivity read and BEFORE the
    files landed: Chrome took them on a node that is in no document, so the probe
    on ``window`` heard nothing. Listeners on that node may have heard them, so
    it is not repeated either, and the tool does not say they were attached."""

    class _RemovedAfterArm(FakeFileInput):
        async def apply(self, js_function, *args, **kwargs):
            answer = await super().apply(js_function, *args, **kwargs)
            if self.armed is not None:
                self.disconnected = True
            return answer

    removed = _RemovedAfterArm()
    fresh = FakeFileInput()
    tab = _Rerendering(removed, fresh)

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert len(removed.sent) == 1 and fresh.sent == []
    assert tab.resolutions == 1
    assert "the send was not repeated" in str(caught.value), str(caught.value)
    assert (removed.armed_count, removed.read_count) == (1, 1), "probe disposed"


async def test_upload_file_disposes_its_probe_when_the_send_is_refused(a_file):
    """``DOM.setFileInputFiles`` refused (the node is gone from Chrome's table):
    nothing was attached, the whole attempt is run on the successor, and the
    probe the first attempt armed is not left listening on ``window``."""
    gone = _ReplacedFileInput(send_gone=True)
    fresh = FakeFileInput()
    tab = _Rerendering(gone, fresh)

    await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert gone.armed is None and fresh.armed is None
    assert fresh.armed_count == fresh.read_count == 1


async def test_upload_file_does_not_attach_to_an_input_the_page_removed(a_file):
    """Measured in real Chrome: ``DOM.setFileInputFiles`` SUCCEEDS on an input the
    page removed but still references, the read-back counts the files on that
    dead node, and the tool reported ``attached: 1`` while the page's input held
    none. RED before the fix: the files were sent to it and the call succeeded."""
    removed = FakeFileInput(disconnected=True)
    fresh = FakeFileInput()
    tab = _Rerendering(removed, fresh)

    result = await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert removed.sent == [], "nothing is sent to a node that left the document"
    assert len(fresh.sent) == 1 and fresh.files == ["avatar.png"]
    assert tab.resolutions == 2 and result["attached"] == 1
    assert result["replaced"] is False and result["total_bytes"] == len("avatar.png")


async def test_upload_file_gives_up_after_the_bound_and_says_nothing_was_attached(
    a_file,
):
    tab = _Rerendering(
        *(_ReplacedFileInput(send_gone=True) for _ in range(_MAX_RESOLVES + 2))
    )

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    message = str(caught.value)
    assert "left the page" in message and "before anything was attached" in message

    assert "No node with given id" not in message, message
    assert tab.resolutions == _MAX_RESOLVES


# ---------------------------------------------------------------------------
# get_element_state
# ---------------------------------------------------------------------------


def _item(element_id: str, **kwargs) -> FakeClickTarget:
    return FakeClickTarget(tag="li", element_id=element_id, text=element_id, **kwargs)


@pytest.mark.parametrize(
    "departure", [{"detached": True}, {"disconnected": True}], ids=["gone", "removed"]
)
async def test_get_element_state_reads_the_element_the_page_holds_now(departure):
    """RED before the fix: ``Failed to get element state: 'selector' left the
    page after it was resolved`` for an element the page had re-rendered."""
    tab = _Rerendering(_item("old", **departure), _item("new"))

    state = await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert tab.resolutions == 2
    assert state["attributes"] == {"id": "new"}


async def test_get_element_state_re_resolves_when_the_box_read_finds_it_gone():
    """The page replaces the element between the refresh and the position read."""

    class _GoneAtPosition(FakeClickTarget):
        async def get_position(self):
            raise left_the_document()

    tab = _Rerendering(
        _GoneAtPosition(tag="li", element_id="old"), _item("new"), _item("newer")
    )

    state = await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert state["attributes"] == {"id": "new"}


async def test_get_element_state_that_never_settles_keeps_its_clear_error():
    tab = _Rerendering(_item("old", disconnected=True))

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert "left the page after it was resolved" in str(caught.value)
    assert tab.resolutions == _MAX_RESOLVES


async def test_get_element_state_re_resolves_when_the_page_replaced_it_before_the_box_read():
    """Measured under churn: the element was in its document at the refresh, the
    page replaced it, and the box read raised "The element has no layout box ...
    display:none, an <option> and a detached node all render nothing" for an
    element that had only been replaced. RED on 3de44297: that error, once, on
    the first resolution."""

    class _ReplacedAtBox(FakeClickTarget):
        async def get_position(self):
            self.disconnected = True
            raise ElementBoxError("no box")

    tab = _Rerendering(_ReplacedAtBox(tag="li", element_id="old"), _item("new"))

    state = await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert tab.resolutions == 2
    assert state["attributes"] == {"id": "new"}


async def test_get_element_state_of_an_element_that_renders_nothing_keeps_its_error():
    """The element is in its document and has no box (``display:none``): that is
    the answer, not a departure, and it is not read again."""

    class _NoBox(FakeClickTarget):
        async def get_position(self):
            raise ElementBoxError("no box")

    tab = _Rerendering(_NoBox(tag="li", element_id="hidden"), _item("other"))

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert "no layout box" in str(caught.value) or "no box" in str(caught.value)
    assert tab.resolutions == 1


async def test_get_element_state_reads_an_element_whose_layout_lags_its_insertion():
    """Measured under churn (13 of 900 reads): the element is connected and has a
    client rect, and the FIRST box read finds no quads; the same read a moment
    later works. RED on 3de44297: "The element has no layout box ... display:none"
    for an element that was on the page and visible."""

    class _LateLayout(FakeClickTarget):
        reads = 0

        async def get_position(self):
            type(self).reads += 1
            if type(self).reads == 1:
                raise ElementBoxError("no box")
            return await super().get_position()

    tab = _Rerendering(_LateLayout(tag="li", element_id="fresh"))

    state = await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert tab.resolutions == 1
    assert state["attributes"] == {"id": "fresh"}


async def test_upload_file_does_not_report_the_requested_count_for_a_replaced_input(
    tmp_path,
):
    """Two files to an input without ``multiple`` that the page then replaces:
    Chrome kept ONE, and the answer is what the input held when the page heard
    it, never what was asked. The truthful error keeps its ``multiple`` hint.
    RED against a replaced branch that answers the request: ``attached: 2``."""
    paths = []
    for name in ("one.txt", "two.txt"):
        (tmp_path / name).write_bytes(b"x")
        paths.append(str(tmp_path / name))
    removed = _RemovedOnSend()
    tab = _Rerendering(removed, FakeFileInput())

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.upload_file(tab, SELECTOR, paths))

    assert "sent 2 file(s)" in str(caught.value) and "holds 1" in str(caught.value)
    assert "no `multiple` attribute" in str(caught.value), str(caught.value)


class _ProbeReadFails(FakeFileInput):
    """The first READ of the probe fails (a departure, or a cancellation); the
    frame-world disposal that follows is answered."""

    def __init__(self, failure, **kwargs):
        super().__init__(**kwargs)
        self.failure = failure
        self.probe_reads_through_the_node = 0

    async def apply(self, js_function, *args, **kwargs):
        if (
            "stealth.click.probe" in js_function
            and "addEventListener" not in js_function
        ):
            self.probe_reads_through_the_node += 1
            if self.probe_reads_through_the_node == 1:
                raise self.failure
        return await super().apply(js_function, *args, **kwargs)


async def test_upload_file_leaves_no_probe_when_its_read_finds_the_node_dropped(a_file):
    """The read of the probe is refused (Chrome no longer holds the node): the
    probe is disposed through the frame's world, and the answer is the
    ``FileList``'s."""
    dropped = _ProbeReadFails(left_the_document())
    tab = _Rerendering(dropped)

    result = await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert result["attached"] == 1
    assert dropped.armed is None, "a probe was left armed on the window"


async def test_upload_file_leaves_no_probe_when_cancelled_during_its_read(a_file):
    cancelled = _ProbeReadFails(asyncio.CancelledError())
    tab = _Rerendering(cancelled)

    with pytest.raises(asyncio.CancelledError):
        await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert cancelled.armed is None, "a probe was left armed on the window"


async def test_get_element_state_keeps_its_box_error_when_the_connectivity_read_fails():
    """Only a DEPARTURE replaces the box error: a connectivity read that itself
    fails must not become the answer."""

    class _Unreadable(FakeClickTarget):
        async def get_position(self):
            raise ElementBoxError("no layout box")

        asked = 0

        async def apply(self, js_function, *args, **kwargs):
            if "isConnected" in js_function:
                # the refresh's read answers; the one after the box error fails
                type(self).asked += 1
                if type(self).asked > 1:
                    raise AssertionError("the page could not answer")
            return await super().apply(js_function, *args, **kwargs)

    tab = _Rerendering(_Unreadable(tag="li", element_id="x"))

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert "no layout box" in str(caught.value), str(caught.value)
    assert tab.resolutions == 1


def _box_error_then_connectivity_fails(failure):
    """A state double: its box read raises ``ElementBoxError`` and the connectivity
    read AFTER that one (the refresh's own read answers) raises *failure*."""

    class _Double(FakeClickTarget):
        asked = 0

        async def get_position(self):
            raise ElementBoxError("no layout box")

        async def apply(self, js_function, *args, **kwargs):
            if "isConnected" in js_function:
                type(self).asked += 1
                if type(self).asked > 1:
                    raise failure
            return await super().apply(js_function, *args, **kwargs)

    return _Double(tag="li", element_id="old")


@pytest.mark.parametrize(
    "failure",
    [
        left_the_document(),
        left_the_document("Node with given id does not belong to the document"),
        FrameGone("no frame of the page holds the node"),
    ],
    ids=["no-node", "does-not-belong", "frame-gone"],
)
async def test_get_element_state_re_resolves_when_chrome_says_the_node_left_at_the_box_error(
    failure,
):
    """Chrome's own departure replies, and a frame that is gone, are departures
    exactly as the page's ``no`` is: the element is read again on its successor,
    and "no layout box ... display:none" is not said about an element that was
    replaced. RED on 0bb83443: the original box error, with no re-resolve."""
    tab = _Rerendering(_box_error_then_connectivity_fails(failure), _item("new"))

    state = await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert tab.resolutions == 2
    assert state["attributes"] == {"id": "new"}


async def test_get_element_state_keeps_its_box_error_for_a_failed_connectivity_read():
    """A read that failed (``ReadError``) is no departure: the box error stays."""
    tab = _Rerendering(
        _box_error_then_connectivity_fails(ReadError("the page-side read threw")),
        _item("new"),
    )

    with pytest.raises(ToolError) as caught:
        await _bounded(DOMHandler.get_element_state(tab, SELECTOR))

    assert "no layout box" in str(caught.value), str(caught.value)
    assert tab.resolutions == 1


async def test_a_probe_that_cannot_be_disposed_leaves_a_debug_line_with_the_type_only(
    a_file, monkeypatch
):
    """The disposal is best effort and must not mask the answer, but it is not
    silent: one debug line, naming the exception TYPE and nothing from the page."""
    from stealth_chrome_devtools_mcp.embedded import page_natives
    from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

    lines = []

    async def failing(*_args, **_kwargs):
        raise RuntimeError("SECRET-PAGE-TEXT")

    monkeypatch.setattr(page_natives, "run_in_world", failing)
    monkeypatch.setattr(
        debug_logger, "log_debug", lambda *args, **kwargs: lines.append(args)
    )
    tab = _Rerendering(_ProbeReadFails(left_the_document()))

    result = await _bounded(DOMHandler.upload_file(tab, SELECTOR, [a_file]))

    assert result["attached"] == 1
    assert len(lines) == 1 and "RuntimeError" in lines[0][2], lines
    assert "SECRET-PAGE-TEXT" not in repr(lines)
