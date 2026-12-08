"""T-24648 in a REAL Chrome: a re-resolve must not act on a DIFFERENT element.

``click_element`` (T-10034) and ``select_option`` / ``upload_file`` /
``get_element_state`` (T-23749) re-resolve the selector when the element they
resolved left the page before anything was sent. Resolution takes the FIRST match
(``tab.query_selector``), so when the page REMOVES that element and the selector
matches several, the re-resolve answered with the NEXT match: a different
element, acted on, and the call said ok.

The race is made deterministic by the seam ``tests/test_e2e_form_tools_left_the_page.py``
uses: ``resolve_element`` resolves for real and then -- once -- the page changes
the very element it just handed out, here by REMOVING it (the defect) or by
REPLACING it with a clone (what a re-render does, the case the re-resolve is
for). Everything after that is the product's own code over the real CDP
connection. The page body is written by the test, so which element a click or a
write reached is read off the page itself and not off the tool's answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time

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
    dom_handler,
    element_resolution,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

pytestmark = integration_pytestmark()

PAGE = "interactions.html"

BUTTONS = (
    '<button id="b1">One</button><button id="b2">Two</button>'
    '<button id="b3">Three</button>'
)
SELECTS = (
    '<select id="s1"><option value="a">A</option><option value="b">B</option>'
    "</select>"
    '<select id="s2"><option value="a">A</option><option value="b">B</option>'
    "</select>"
)
FILES = '<input type="file" id="f1"><input type="file" id="f2">'


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture
def change_after_first_resolution(monkeypatch):
    """Arm the seam: ``arm(iid, how)`` -> the selectors the tools resolved.

    ``how`` is a JS statement on ``e``, the element the tool was just handed:
    ``"e.remove()"`` or ``"e.replaceWith(e.cloneNode(true))"``. ``text=True``
    arms the text path (``click_element(text_match=...)``) instead.
    """
    real = element_resolution.resolve_element
    real_text = element_resolution.resolve_by_text
    log: list[str] = []

    async def change(iid: str, target: str, how: str) -> None:
        await eval_js(
            iid,
            f"(() => {{ const e = {target}; {how}; return true; }})()",
        )

    def arm(iid: str, how: str, *, text: bool = False):
        state = {"done": False}

        async def resolve(tab, selector, *args, **kwargs):
            element = await real(tab, selector, *args, **kwargs)
            log.append(selector)
            if element and not state["done"]:
                state["done"] = True
                await change(iid, f"document.querySelector({selector!r})", how)
            return element

        async def resolve_text(tab, wanted, *args, **kwargs):
            element = await real_text(tab, wanted, *args, **kwargs)
            log.append(wanted)
            if element and not state["done"]:
                state["done"] = True
                await change(iid, "document.querySelector('button')", how)
            return element

        # The name the tools reach it by: ``dom_handler``'s own import and
        # ``element_resolution``'s global (what ``act_on_current`` calls).
        monkeypatch.setattr(dom_handler, "resolve_element", resolve)
        monkeypatch.setattr(element_resolution, "resolve_element", resolve)
        monkeypatch.setattr(dom_handler, "resolve_by_text", resolve_text)
        monkeypatch.setattr(element_resolution, "resolve_by_text", resolve_text)
        return log

    return arm


async def _page(fixture_app_server, body: str) -> str:
    """A browser on a page whose body is ``body``; clicks are logged by id."""
    spawn = get_fn("spawn_browser")
    iid = (await spawn(headless=True, **sandbox_kwargs()))["instance_id"]
    await navigate_and_settle(iid, f"{fixture_app_server}/{PAGE}")
    await eval_js(
        iid,
        f"(() => {{ document.body.innerHTML = {body!r}; window.__clicked = [];"
        " document.addEventListener('click', (e) => window.__clicked.push("
        "e.target.id), true); return true; })()",
    )
    return iid


async def _until_loaded_on(iid: str, hostname: str, within: float = 15.0) -> None:
    """Poll (a real sleep between polls) until the tab is a loaded page of ``hostname``."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        with contextlib.suppress(Exception):  # the old page's context goes away
            if (
                await eval_js(
                    iid,
                    f"location.hostname === {hostname!r}"
                    " && document.readyState === 'complete'",
                )
                is True
            ):
                return
        await asyncio.sleep(0.1)
    raise AssertionError(f"the tab never finished loading a page of {hostname}")


async def _clicked(iid: str) -> list[str]:
    return json.loads(await eval_js(iid, "JSON.stringify(window.__clicked)"))


REMOVE = "e.remove()"
REPLACE = "e.replaceWith(e.cloneNode(true))"


# ---------------------------------------------------------------------------
# the defect: the element was REMOVED and the selector matches several
# ---------------------------------------------------------------------------


async def test_click_does_not_click_the_next_match_of_a_removed_element(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """RED on 3c4b4fef, measured: ``b1`` was removed, the re-resolve took ``b2``
    and clicked it, and the tool answered ok."""
    iid = await _page(fixture_app_server, BUTTONS)
    try:
        change_after_first_resolution(iid, REMOVE)

        with pytest.raises(ToolError, match="already on the page"):
            await get_fn("click_element")(instance_id=iid, selector="button")

        assert await _clicked(iid) == [], "a button the caller never named was clicked"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_select_option_does_not_write_to_the_next_match_of_a_removed_select(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """RED on 3c4b4fef: the write landed on ``s2`` and was answered as done."""
    iid = await _page(fixture_app_server, SELECTS)
    try:
        change_after_first_resolution(iid, REMOVE)

        with pytest.raises(ToolError, match="already on the page"):
            await get_fn("select_option")(instance_id=iid, selector="select", value="b")

        assert (
            int(await eval_js(iid, "document.querySelector('#s2').selectedIndex")) == 0
        )
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_upload_file_does_not_attach_to_the_next_match_of_a_removed_input(
    fixture_app_server, tmp_empty_root, tmp_path_factory, change_after_first_resolution
):
    """RED on 3c4b4fef: the file went to ``f2`` and was answered ``attached: 1``."""
    # NOT ``tmp_path``: ``tmp_empty_root`` makes that the browser-session root.
    path = tmp_path_factory.mktemp("uploads") / "avatar.png"
    path.write_bytes(b"x" * 12)
    iid = await _page(fixture_app_server, FILES)
    try:
        change_after_first_resolution(iid, REMOVE)

        with pytest.raises(ToolError, match="already on the page"):
            await get_fn("upload_file")(
                instance_id=iid, selector="input[type=file]", file_paths=[str(path)]
            )

        assert (
            int(await eval_js(iid, "document.querySelector('#f2').files.length")) == 0
        )
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_get_element_state_does_not_read_the_next_match_of_a_removed_element(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """RED on 3c4b4fef: the state of ``s2`` came back as the state of ``select``."""
    iid = await _page(fixture_app_server, SELECTS)
    try:
        change_after_first_resolution(iid, REMOVE)

        with pytest.raises(ToolError, match="already on the page"):
            await get_fn("get_element_state")(instance_id=iid, selector="select")
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ---------------------------------------------------------------------------
# what the re-resolve is FOR still works
# ---------------------------------------------------------------------------


async def test_click_still_lands_on_the_clone_that_replaced_the_first_match(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """Several matches, the first REPLACED by an equivalent node: the successor is
    the same logical element, so the click lands on it (and on nothing else)."""
    iid = await _page(fixture_app_server, BUTTONS)
    try:
        log = change_after_first_resolution(iid, REPLACE)

        await get_fn("click_element")(instance_id=iid, selector="button")

        assert await _clicked(iid) == ["b1"]
        assert len(log) == 2, log
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_select_option_still_lands_on_the_clone_that_replaced_the_first_match(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    iid = await _page(fixture_app_server, SELECTS)
    try:
        log = change_after_first_resolution(iid, REPLACE)

        record = await get_fn("select_option")(
            instance_id=iid, selector="select", value="b"
        )

        assert (
            int(await eval_js(iid, "document.querySelector('#s1').selectedIndex")) == 1
        )
        assert (
            int(await eval_js(iid, "document.querySelector('#s2').selectedIndex")) == 0
        )
        assert record["changed"] is True
        assert len(log) == 2, log
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_click_on_a_single_match_still_re_resolves_to_a_changed_successor(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """One match: whatever the selector names now IS the element, even when the
    re-render changed its label."""
    iid = await _page(fixture_app_server, BUTTONS)
    try:
        log = change_after_first_resolution(
            iid,
            "e.replaceWith(Object.assign(document.createElement('button'),"
            " {id: 'b2', textContent: 'Two, saved'}))",
        )

        await get_fn("click_element")(instance_id=iid, selector="#b2")

        assert await _clicked(iid) == ["b2"]
        assert len(log) == 2, log
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_click_lands_on_a_successor_whose_label_changed_in_the_re_render(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """Several matches, the first replaced by a node the page CREATED, with a new
    label: still its successor, because it was not on the page before."""
    iid = await _page(fixture_app_server, BUTTONS)
    try:
        log = change_after_first_resolution(
            iid,
            "e.replaceWith(Object.assign(document.createElement('button'),"
            " {id: 'b1', textContent: 'One, saved'}))",
        )

        await get_fn("click_element")(instance_id=iid, selector="button")

        assert await _clicked(iid) == ["b1"]
        assert len(log) == 2, log
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_click_refuses_a_node_that_was_on_the_page_when_one_match_is_left(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """The behaviour change for ONE match: the page removes the button the
    selector named and starts naming one that was already there (a panel it now
    shows). That is a different element, so nothing is clicked."""
    iid = await _page(fixture_app_server, BUTTONS)
    try:
        await eval_js(iid, "document.querySelector('#b1').className = 'on'")
        change_after_first_resolution(
            iid, "e.remove(); document.querySelector('#b2').className = 'on'"
        )

        with pytest.raises(ToolError, match="already on the page"):
            await get_fn("click_element")(instance_id=iid, selector=".on")

        assert await _clicked(iid) == []
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ---------------------------------------------------------------------------
# the text path, the replacement for every tool, and the limits
# ---------------------------------------------------------------------------

SAVES = '<button id="b1">Save</button><button id="b2">Save</button>'


async def test_click_by_text_does_not_click_the_next_match_of_a_removed_element(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """RED on a23a703f, measured: ``text_match`` re-resolved to the next button
    holding the text and clicked it (``['b2']``)."""
    iid = await _page(fixture_app_server, SAVES)
    try:
        change_after_first_resolution(iid, REMOVE, text=True)

        with pytest.raises(ToolError, match="already on the page"):
            await get_fn("click_element")(
                instance_id=iid, selector="", text_match="Save"
            )

        assert await _clicked(iid) == []
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_click_by_text_still_lands_on_the_clone_that_replaced_it(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    iid = await _page(fixture_app_server, SAVES)
    try:
        change_after_first_resolution(iid, REPLACE, text=True)

        await get_fn("click_element")(instance_id=iid, selector="", text_match="Save")

        assert await _clicked(iid) == ["b1"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_upload_file_still_attaches_to_the_clone_that_replaced_the_first_match(
    fixture_app_server, tmp_empty_root, tmp_path_factory, change_after_first_resolution
):
    path = tmp_path_factory.mktemp("uploads") / "avatar.png"
    path.write_bytes(b"x" * 12)
    iid = await _page(fixture_app_server, FILES)
    try:
        log = change_after_first_resolution(iid, REPLACE)

        record = await get_fn("upload_file")(
            instance_id=iid, selector="input[type=file]", file_paths=[str(path)]
        )

        assert record["attached"] == 1 and len(log) == 2, (record, log)
        assert (
            int(await eval_js(iid, "document.querySelector('#f1').files.length")) == 1
        )
        assert (
            int(await eval_js(iid, "document.querySelector('#f2').files.length")) == 0
        )
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_get_element_state_still_reads_the_clone_that_replaced_the_first_match(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    iid = await _page(fixture_app_server, SELECTS)
    try:
        log = change_after_first_resolution(iid, REPLACE)

        state = await get_fn("get_element_state")(instance_id=iid, selector="select")

        assert state["attributes"]["id"] == "s1" and len(log) == 2, (state, log)
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_known_limit_a_re_render_that_drops_the_first_match_clicks_the_next_one(
    fixture_app_server, tmp_empty_root, change_after_first_resolution
):
    """A KNOWN LIMIT, not a guarantee: pinned so it cannot be mistaken for one.

    The page drops the first button by re-rendering the whole list, so the second
    button is a NEW node too: it is not in the snapshot the first attempt
    resolved from, it looks like a successor, and the click lands on it. Telling
    it from a replaced element would take a look-alike test, which would refuse a
    legitimate replacement whose label changed (``element_lineage``)."""
    iid = await _page(fixture_app_server, BUTTONS)
    try:
        change_after_first_resolution(
            iid,
            'document.body.innerHTML = \'<button id="b2">Two</button>'
            '<button id="b3">Three</button>\'',
        )

        await get_fn("click_element")(instance_id=iid, selector="button")

        assert await _clicked(iid) == ["b2"], "if this changed, update the limit"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_navigation_to_another_origin_between_resolution_and_re_run_still_re_resolves(
    fixture_app_server, tmp_empty_root, monkeypatch
):
    """Backend node ids restart in a new renderer process, so the page the tab
    navigates to could hold an id the old snapshot also holds (``element_lineage``
    guards it with the document's identity). MEASURED, not reproduced: over about a dozen
    runs of the first button / first head child / a fresh node across
    ``127.0.0.1`` -> ``localhost`` no id of the new document was in the old
    snapshot, so this test passes without the guard too; it pins that the
    re-resolve after a cross-origin navigation is not refused."""
    port = fixture_app_server.rsplit(":", 1)[1]
    iid = await _page(fixture_app_server, BUTTONS)
    real = element_resolution.resolve_element
    state = {"done": False}

    async def resolve(tab, selector, *args, **kwargs):
        element = await real(tab, selector, *args, **kwargs)
        if element and not state["done"]:
            state["done"] = True
            await eval_js(iid, f"location.href = 'http://localhost:{port}/{PAGE}'")
            await _until_loaded_on(iid, "localhost")
        return element

    monkeypatch.setattr(dom_handler, "resolve_element", resolve)
    monkeypatch.setattr(element_resolution, "resolve_element", resolve)
    try:
        record = await get_fn("click_element")(instance_id=iid, selector="button")

        assert record["dispatch"] == "coordinate"
        assert await eval_js(iid, "location.hostname") == "localhost"
    finally:
        await get_fn("close_instance")(instance_id=iid)
