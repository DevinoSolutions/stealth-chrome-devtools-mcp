"""T-23749 in a REAL Chrome: the element is replaced between resolve and act.

``tests/test_form_tools_left_the_page.py`` pins the contract with Chrome's reply
built by hand; this file pins that the reply a REAL Chrome gives for a
``<select>``, an ``<input type=file>`` and a state read of a node the page
re-rendered is one ``element_resolution.detached_element`` recognises, and that
the tool lands on the page's CURRENT control.

The race is made deterministic by a seam at the one place the tools resolve:
``resolve_element`` resolves for real, and then -- once -- the page
replaces the very element it just handed out with a clone of itself (what a
framework re-render does), so the tool is left holding a node that is no longer
in the document. Everything after that is the product's own code over the real
CDP connection.
"""

from __future__ import annotations

import json

import pytest

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    navigate_and_settle,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import (
    click_target,
    control_state,
    dom_handler,
    element_resolution,
)

pytestmark = integration_pytestmark()

PAGE = "interactions.html"


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture
def replace_after_first_resolution(monkeypatch):
    """Arm the seam; ``log`` records every resolution the tools made."""
    real = element_resolution.resolve_element
    log: list[str] = []

    def arm(iid: str):
        state = {"done": False}

        async def resolve(tab, selector, *args, **kwargs):
            element = await real(tab, selector, *args, **kwargs)
            log.append(selector)
            if element and not state["done"]:
                state["done"] = True
                await eval_js(
                    iid,
                    f"(() => {{ const e = document.querySelector({selector!r});"
                    " e.replaceWith(e.cloneNode(true)); return true; })()",
                )
            return element

        # The name the tools reach it by: ``dom_handler``'s own import (what
        # they used before T-23749) and ``element_resolution``'s global.
        monkeypatch.setattr(dom_handler, "resolve_element", resolve)
        monkeypatch.setattr(element_resolution, "resolve_element", resolve)
        return log

    return arm


async def _session(fixture_app_server):
    spawn = get_fn("spawn_browser")
    iid = (await spawn(headless=True, **sandbox_kwargs()))["instance_id"]
    await navigate_and_settle(iid, f"{fixture_app_server}/{PAGE}")
    return iid


async def test_select_option_lands_on_the_select_the_page_holds_now(
    fixture_app_server, tmp_empty_root, replace_after_first_resolution
):
    """RED before the fix, measured: the write was TAKEN by the removed select and
    answered ``selected_index: 2, changed: true`` while the select the page holds
    now stayed on option 0."""
    iid = await _session(fixture_app_server)
    try:
        log = replace_after_first_resolution(iid)

        record = await get_fn("select_option")(
            instance_id=iid, selector="#select-fidelity", value="three"
        )

        now = await eval_js(
            iid, "document.querySelector('#select-fidelity').selectedIndex"
        )
        assert int(now) == 2, f"the page's select holds {now}; the tool said {record}"
        assert record["selected_index"] == 2 and record["changed"] is True
        assert len(log) == 2, log
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_upload_file_attaches_to_the_input_the_page_holds_now(
    fixture_app_server,
    tmp_empty_root,
    tmp_path_factory,
    replace_after_first_resolution,
):
    """RED before the fix, measured: ``DOM.setFileInputFiles`` succeeded on the
    removed input and the tool answered ``attached: 1`` while the input the page
    holds now had no file."""
    # NOT ``tmp_path``: ``tmp_empty_root`` makes that the browser-session root.
    path = tmp_path_factory.mktemp("uploads") / "avatar.png"
    path.write_bytes(b"x" * 12)
    iid = await _session(fixture_app_server)
    try:
        log = replace_after_first_resolution(iid)

        record = await get_fn("upload_file")(
            instance_id=iid, selector="#file-single", file_paths=[str(path)]
        )

        now = await eval_js(iid, "document.querySelector('#file-single').files.length")
        assert int(now) == 1, f"the page's input holds {now}; the tool said {record}"
        assert record["attached"] == 1
        assert len(log) == 2, log
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_get_element_state_reads_the_element_the_page_holds_now(
    fixture_app_server, tmp_empty_root, replace_after_first_resolution
):
    """RED before the fix: ``left the page after it was resolved`` for an element
    that was on the page, under the same selector, the whole time."""
    iid = await _session(fixture_app_server)
    try:
        log = replace_after_first_resolution(iid)

        state = await get_fn("get_element_state")(
            instance_id=iid, selector="#select-fidelity"
        )

        assert state["attributes"]["id"] == "select-fidelity"
        assert len(log) == 2, log
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ---------------------------------------------------------------------------
# a control whose OWN change handler replaces it (T-23749 review, H1)
# ---------------------------------------------------------------------------
#
# ``rerender_on_change.html``: every handler is delegated from the document and
# runs synchronously inside the ``change`` dispatch, so the control the tool
# wrote to has left the page when the write returns. The tool must write once,
# answer from the write's own read-back, and never run the select again against
# the successor (which fires the page's handler a second time per re-render).

RERENDER = "rerender_on_change.html"


async def _rerender_session(fixture_app_server):
    iid = (await get_fn("spawn_browser")(headless=True, **sandbox_kwargs()))[
        "instance_id"
    ]
    await navigate_and_settle(iid, f"{fixture_app_server}/{RERENDER}")
    return iid


async def _heard(iid) -> dict:
    return json.loads(await eval_js(iid, "JSON.stringify(window.log)"))


async def test_select_option_on_a_list_that_re_sorts_on_change_changes_one_row(
    fixture_app_server, tmp_empty_root
):
    """RED on c60982bb, measured: the re-sort moved the first row out from under
    the selector ``#list select``, the tool selected again on whatever was first
    now, changed all three rows and raised "left the page ... before anything
    was selected"."""
    iid = await _rerender_session(fixture_app_server)
    try:
        record = await get_fn("select_option")(
            instance_id=iid, selector="#list select", value="z"
        )

        assert (await _heard(iid))["sort"] == ["a"], "the page heard one change"
        assert record["selected_index"] == 2 and record["changed"] is True
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_select_option_on_an_action_select_runs_the_action_once(
    fixture_app_server, tmp_empty_root
):
    """RED on c60982bb, measured: the action ran three times and the tool
    raised."""
    iid = await _rerender_session(fixture_app_server)
    try:
        record = await get_fn("select_option")(
            instance_id=iid, selector="#act", value="add"
        )

        assert (await _heard(iid))["act"] == 1
        assert record["selected_index"] == 1 and record["changed"] is True
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_select_option_on_a_dependent_select_answers_what_it_selected(
    fixture_app_server, tmp_empty_root
):
    """The change handler re-renders the control with OTHER options. RED on
    c60982bb, measured: the second run looked for ``x`` among the new options and
    raised "no option ... matches ... Nothing was changed." after the change had
    fired."""
    iid = await _rerender_session(fixture_app_server)
    try:
        record = await get_fn("select_option")(
            instance_id=iid, selector="#dep", value="x"
        )

        assert (await _heard(iid))["dep"] == 1
        assert record["selected_index"] == 1 and record["changed"] is True
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_select_option_on_a_select_re_rendered_keeping_its_value_says_changed(
    fixture_app_server, tmp_empty_root
):
    """RED on c60982bb, measured: the successor already held ``y``, so the
    second run moved nothing and the tool answered ``changed: false`` for a call
    that had made the change."""
    iid = await _rerender_session(fixture_app_server)
    try:
        record = await get_fn("select_option")(
            instance_id=iid, selector="#keep", value="y"
        )

        assert (await _heard(iid))["keep"] == 1
        assert record["selected_index"] == 1 and record["changed"] is True
        assert await eval_js(iid, "document.querySelector('#keep').value") == "y"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_select_option_does_not_write_to_a_node_replaced_after_the_options_were_read(
    fixture_app_server, tmp_empty_root, monkeypatch
):
    """The page re-renders in the gap between the read of the options and the
    write. A removed node still hears ``dispatchEvent`` (``bound`` counts the
    node's own listener), so a connectivity read made BEFORE that gap lets the
    write land on a dead node and the successor is written as well: ``bound``
    is 2 on c60982bb. The write script asks and writes in one task, so the dead
    node is never written and the successor is, once."""
    iid = await _rerender_session(fixture_app_server)
    real = control_state.read_select
    state = {"done": False}

    async def read_then_rerender(element, selector):
        facts = await real(element, selector)
        if not state["done"]:
            state["done"] = True
            await eval_js(iid, "window.rerenderBound()")
        return facts

    monkeypatch.setattr(control_state, "read_select", read_then_rerender)
    try:
        record = await get_fn("select_option")(
            instance_id=iid, selector="#bsel", value="y"
        )

        assert (await _heard(iid))["bound"] == 1, "one write, on the live node"
        assert await eval_js(iid, "document.querySelector('#bsel').value") == "y"
        assert record["selected_index"] == 1
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ---------------------------------------------------------------------------
# a FILE input whose own change handler replaces it (T-23749 headed proof, U1)
# ---------------------------------------------------------------------------
#
# ``setFileInputFiles`` fires a trusted ``input`` then ``change`` on the node
# (measured, Chrome 152: both bubble, ``input`` is composed). A probe armed on
# ``window`` hears them only if the node was in a document, which is how a send
# that reached a live control is told apart from one that landed on a node the
# page had already replaced.


@pytest.fixture
def an_upload(tmp_path_factory):
    # NOT ``tmp_path``: ``tmp_empty_root`` makes that the browser-session root.
    path = tmp_path_factory.mktemp("uploads") / "avatar.png"
    path.write_bytes(b"x" * 12)
    return str(path)


async def test_upload_file_answers_for_an_input_that_takes_the_files_and_is_replaced_empty(
    fixture_app_server, tmp_empty_root, an_upload
):
    """RED on 3de44297, measured: the page heard one change and the upload had
    worked, and the tool raised "the send was not repeated"."""
    iid = await _rerender_session(fixture_app_server)
    try:
        record = await get_fn("upload_file")(
            instance_id=iid, selector="#f5", file_paths=[an_upload]
        )

        assert (await _heard(iid))["f5"] == 1, "the page heard one change"
        assert record["attached"] == 1 and record["replaced"] is True
        live = await eval_js(iid, "document.querySelector('#f5').files.length")
        assert int(live) == 0, "the page's handler put an empty input back"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_upload_file_answers_for_an_input_that_takes_the_files_and_is_replaced_carrying_them(
    fixture_app_server, tmp_empty_root, an_upload
):
    """RED on 3de44297, measured: same raise, with the files still in the page's
    new input."""
    iid = await _rerender_session(fixture_app_server)
    try:
        record = await get_fn("upload_file")(
            instance_id=iid, selector="#f6", file_paths=[an_upload]
        )

        assert (await _heard(iid))["f6"] == 1
        assert record["attached"] == 1 and record["replaced"] is True
        live = await eval_js(iid, "document.querySelector('#f6').files.length")
        assert int(live) == 1
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_upload_file_is_not_repeated_for_a_send_that_landed_on_a_replaced_input(
    fixture_app_server, tmp_empty_root, an_upload, monkeypatch
):
    """The page replaces the input between the connectivity read and the send:
    Chrome takes the files on a node in no document, the probe on ``window``
    hears nothing, and the tool says so instead of reporting an attachment. The
    send is not repeated on the successor."""
    iid = await _rerender_session(fixture_app_server)
    real = click_target.arm_probe

    async def arm_then_rerender(element, kinds):
        await real(element, kinds)
        await eval_js(iid, "window.rerenderBound()")

    monkeypatch.setattr(click_target, "arm_probe", arm_then_rerender)
    try:
        with pytest.raises(Exception, match="the send was not repeated"):
            await get_fn("upload_file")(
                instance_id=iid, selector="#bfile", file_paths=[an_upload]
            )

        live = await eval_js(iid, "document.querySelector('#bfile').files.length")
        assert int(live) == 0, "nothing was sent to the successor"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_upload_file_leaves_no_listener_on_the_window(
    fixture_app_server, tmp_empty_root, an_upload, monkeypatch
):
    """The probe is disposed by the read after the send: an ``input`` the page
    gets later is recorded by nothing (a listener left behind would have it)."""
    iid = await _rerender_session(fixture_app_server)
    real = click_target.read_probe
    held = []

    async def spy(element):
        held.append(element)
        return await real(element)

    monkeypatch.setattr(click_target, "read_probe", spy)
    try:
        await get_fn("upload_file")(
            instance_id=iid, selector="#bfile", file_paths=[an_upload]
        )
        await eval_js(
            iid,
            "document.querySelector('#bfile').dispatchEvent("
            "new Event('input', {bubbles: true, composed: true}))",
        )

        assert await real(held[0]) == [], "a listener was left behind"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_upload_file_does_not_report_the_requested_count_for_a_replaced_input(
    fixture_app_server, tmp_empty_root, tmp_path_factory
):
    """Two files to ``#f5`` (no ``multiple``), whose change handler replaces it:
    Chrome keeps one, the page heard one change, and the tool says so. RED for a
    replaced branch that answers the request (``attached: 2``)."""
    folder = tmp_path_factory.mktemp("uploads")
    paths = []
    for name in ("one.txt", "two.txt"):
        (folder / name).write_bytes(b"x")
        paths.append(str(folder / name))
    iid = await _rerender_session(fixture_app_server)
    try:
        with pytest.raises(Exception, match="holds 1") as caught:
            await get_fn("upload_file")(
                instance_id=iid, selector="#f5", file_paths=paths
            )

        assert "no `multiple` attribute" in str(caught.value), str(caught.value)
        assert (await _heard(iid))["f5"] == 1
    finally:
        await get_fn("close_instance")(instance_id=iid)
