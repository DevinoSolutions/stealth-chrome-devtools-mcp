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

import pytest

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    navigate_and_settle,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import dom_handler, element_resolution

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
