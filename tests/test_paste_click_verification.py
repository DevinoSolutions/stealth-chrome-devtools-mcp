"""F-876: ``paste_text`` and ``click_element`` reported a dispatch, not a result.

Two tools, one shape — the shape F-873 named and left for this PR:

* **``paste_text``** sent one ``Input.insertText`` and returned ``True``.
  Measured on Chrome 152.0.7977.83, product code path, throwaway profile: a
  ``readonly`` input, a ``range``/``date``/``color`` control and a non-editable
  ``<div>`` all take the insert and move nothing — five of seven controls, every
  one of them answered ``True``.

* **``click_element``** dispatched a coordinate click and returned ``True``.
  Same run: an overlay eats the click (the page logs ``click:overlay``, not
  ``click:covered``); a ``disabled`` control, a ``pointer-events:none`` target, a
  zero-size target and a ``visibility:hidden`` target each receive **nothing**;
  and a ``display:none`` target makes ``Element.mouse_click`` raise, so the tool
  silently downgrades to the synthetic, **untrusted** ``Element.click``. All five
  answered ``True``, identically to the control.

The fixes differ because the honest answers differ. ``paste_text`` joins
``text_entry``'s read-back and RAISES when the page refused. ``click_element``
gains a RECORD — which kind of click was dispatched, and what
``document.elementFromPoint`` saw at the click point — because "did the page
react" is unbounded and its absence is not evidence.

Hermetic (``FakeTab`` + ``FakeTextField`` + ``FakeClickTarget`` from
``tests/fakes.py``); the real-Chrome half is
``tests/test_e2e_paste_click_verification.py``.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from fakes import FakeClickTarget, FakeTab, FakeTextField
from stealth_chrome_devtools_mcp.embedded import click_target, text_entry
from stealth_chrome_devtools_mcp.embedded.dom_handler import DOMHandler
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

pytestmark = pytest.mark.asyncio

SELECTOR = "#q"
CLICK_SELECTOR = "#covered"


def _field_tab(**kwargs):
    field = FakeTextField(**kwargs)
    return FakeTab(select_result=field), field


def _click_tab(**kwargs):
    target = FakeClickTarget(**kwargs)
    return FakeTab(select_result=target), target


def _inserted(tab):
    """Every ``Input.insertText`` frame this tab was sent, params only."""
    return [
        f["params"] for f in tab.cdp_frames if f.get("method") == "Input.insertText"
    ]


# ---------------------------------------------------------------------------
# paste_text -- the page has to be asked
# ---------------------------------------------------------------------------


async def test_paste_into_a_refusing_control_raises():
    """The whole of the paste defect: every event delivered, nothing moved.

    RED before the fix: ``paste_text`` returned ``True`` here, exactly as it did
    for the five real controls in the finding's §2a matrix.
    """
    tab, field = _field_tab(value="", accepts=False)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.paste_text(tab, SELECTOR, "INJECT")

    assert _inserted(tab), "the insert must still have been attempted"
    assert field.value == ""
    assert SELECTOR in str(caught.value)


async def test_paste_failure_message_carries_no_pasted_text():
    """A raised ``ToolError`` reaches the caller, the debug ring and Sentry, and
    the field may be a password box. Shape and counts only."""
    tab, _ = _field_tab(accepts=False)
    secret = "hunter2-correct-horse"

    with pytest.raises(ToolError) as caught:
        await DOMHandler.paste_text(tab, SELECTOR, secret)

    message = str(caught.value)
    assert secret not in message
    assert str(len(secret)) in message


async def test_paste_reads_the_field_back_through_the_one_home():
    """The read-back is ``text_entry``'s, not a second one grown here."""
    tab, field = _field_tab(accepts=True)

    await DOMHandler.paste_text(tab, SELECTOR, "abc")

    assert text_entry.READ_JS in field.apply_calls, field.apply_calls


async def test_paste_baseline_is_the_state_after_the_clear():
    """``clear_first`` empties the field, so the baseline must be read AFTER it.

    A baseline read before the clear would be the preset value, the after-read
    would be the pasted text, and a control that refused everything would still
    look like it had moved.
    """
    tab, field = _field_tab(value="preset-value", accepts=False)

    with pytest.raises(ToolError):
        await DOMHandler.paste_text(tab, SELECTOR, "new-text", clear_first=True)

    assert field.value == ""


async def test_paste_into_an_accepting_control_still_returns_true():
    """The guard against over-correcting."""
    tab, field = _field_tab(accepts=True)

    assert await DOMHandler.paste_text(tab, SELECTOR, "usb c hub") is True
    assert field.value == "usb c hub"


async def test_paste_into_a_contenteditable_is_verified_the_same_way():
    tab, field = _field_tab(accepts=True, content_editable=True)

    assert await DOMHandler.paste_text(tab, SELECTOR, "hello-ce") is True
    assert field.value == "hello-ce"


async def test_paste_into_a_refusing_contenteditable_raises():
    tab, _ = _field_tab(accepts=False, content_editable=True)

    with pytest.raises(ToolError):
        await DOMHandler.paste_text(tab, SELECTOR, "hello-ce")


async def test_paste_of_empty_text_is_not_a_failure():
    """Pasting nothing changes nothing, and that is not a refusal."""
    tab, _ = _field_tab(accepts=True)

    assert await DOMHandler.paste_text(tab, SELECTOR, "") is True


async def test_paste_read_back_that_cannot_be_read_raises():
    """ "I could not read it" and "it is empty" are different facts."""

    class _Mute(FakeTextField):
        """A field whose read-back answers nothing — which is the shape
        ``Element.apply`` hands back when the script THREW."""

        async def apply(self, js_function, *args, **kwargs):
            answer = await super().apply(js_function, *args, **kwargs)
            return None if "JSON.stringify" in js_function else answer

    tab = FakeTab(select_result=_Mute())
    with pytest.raises(ToolError) as caught:
        await DOMHandler.paste_text(tab, SELECTOR, "abc")
    assert "could not read" in str(caught.value)


# ---------------------------------------------------------------------------
# click_element -- the record
# ---------------------------------------------------------------------------


async def test_click_answers_a_record_naming_the_dispatch():
    """RED before the fix: the answer was the bare ``True`` that cannot say
    which kind of click happened, let alone where it landed."""
    tab, _ = _click_tab()

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert isinstance(result, dict), result
    assert result["selector"] == CLICK_SELECTOR
    assert result["dispatch"] == "coordinate"
    assert result["reason"] is None


async def test_click_record_names_the_element_under_the_click_point():
    """The overlay case, which is the one a caller cannot otherwise see."""
    tab, _ = _click_tab(
        element_id="covered", hit=("div", "overlay", ("scrim", "modal"))
    )

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert result["hit"] == {
        "tag": "div",
        "id": "overlay",
        "classes": ["scrim", "modal"],
    }
    assert result["hit_is_target"] is False
    assert result["reason"] == "covered"
    assert result["target"] == {"tag": "button", "id": "covered", "classes": []}


async def test_click_point_is_the_centre_of_the_first_client_rect():
    """``Element.mouse_click`` clicks ``Position(quads[0]).center``. Measured on
    Chrome 152: ``getClientRects()[0]``'s centre is byte-equal to it, while
    ``getBoundingClientRect()``'s is 28.5 px off for an inline element wrapped
    over four line boxes — so the record would otherwise name a point the click
    never used."""
    tab, _ = _click_tab(rect=(100.0, 200.0, 60.0, 20.0))

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert result["point"] == {"x": 130.0, "y": 210.0}
    assert result["size"] == {"width": 60.0, "height": 20.0}


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"disabled": True}, "disabled"),
        (
            {"pointer_events": "none", "hit": ("body", "", ())},
            "pointer-events-none",
        ),
        (
            {"rect": (10.0, 20.0, 0.0, 0.0), "hit": ("body", "", ())},
            "zero-size",
        ),
        (
            {"visibility": "hidden", "hit": ("body", "", ())},
            "not-visible",
        ),
        ({"hit": ("div", "overlay", ())}, "covered"),
        ({"rect": (-500.0, -500.0, 33.5, 21.0)}, "off-viewport"),
    ],
    ids=[
        "disabled",
        "pointer-events-none",
        "zero-size",
        "not-visible",
        "covered",
        "off-viewport",
    ],
)
async def test_click_record_names_why_the_target_could_not_have_taken_it(
    kwargs, expected
):
    """The closed reason code set, one row per measured shape (§2c).

    Each of these dispatches a real coordinate click that the target does not
    receive; the tool used to answer ``True`` for every one of them.
    """
    tab, _ = _click_tab(**kwargs)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert result["dispatch"] == "coordinate"
    assert result["reason"] == expected


async def test_a_target_with_no_box_is_labelled_synthetic():
    """``display:none``: ``mouse_click`` raises (no content quads), the product
    falls back to ``Element.click`` -- an UNTRUSTED in-page ``el.click()``. The
    fallback is kept, because it is the only thing that reaches such an element
    at all; what changes is that the caller is told."""
    tab, target = _click_tab(
        rendered=False, mouse_click_error=RuntimeError("could not find position")
    )

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert result["dispatch"] == "synthetic"
    assert result["reason"] == "not-rendered"
    assert result["point"] is None
    assert result["size"] is None
    assert result["hit"] is None
    assert "click" in target.calls


async def test_the_aim_is_read_before_the_click_is_dispatched():
    """Reading afterwards would describe a page the click may already have
    changed -- and for a ``display:none`` target there is no node left to ask."""
    tab, target = _click_tab()

    await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert target.calls == ["scroll_into_view", "aim", "mouse_click"]


async def test_the_record_carries_no_text_content():
    """An overlay is frequently a consent banner or a modal; its words are the
    page's, not the tool's to echo into an MCP payload."""
    tab, _ = _click_tab(text="SECRET-BUTTON-LABEL", hit=("div", "overlay", ()))

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert "SECRET-BUTTON-LABEL" not in json.dumps(result)


async def test_a_disabling_ancestor_is_reported_as_disabled():
    """A ``<button>`` inside a ``<fieldset disabled>`` reports
    ``elem.disabled === false``, matches ``:disabled``, hit-tests to ITSELF and
    receives nothing (measured, Chrome 152). Reading the IDL attribute therefore
    answered ``hit_is_target: true, reason: null`` for a click the target never
    acted on — the exact false claim this work retires."""
    tab, _ = _click_tab(disabled=True)  # what ``:disabled`` matches, not the IDL

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert result["hit_is_target"] is True
    assert result["reason"] == "disabled"


async def test_a_descendant_that_re_enables_pointer_events_is_not_a_reason():
    """Measured, Chrome 152: a ``pointer-events: none`` span whose child
    re-enables them hit-tests to the CHILD and DOES receive the click (it
    bubbles — the page logged both). Deciding ``pointer-events`` before the
    hit-test would report a cause for a click that worked."""
    tab, _ = _click_tab(pointer_events="none", hit=None)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert result["hit_is_target"] is True
    assert result["reason"] is None


async def test_a_long_class_list_is_bounded():
    """A page can put two hundred utility classes on one element; a record that
    copied them all would be a payload, not a diagnostic."""
    from stealth_chrome_devtools_mcp.embedded import click_target

    many = tuple(f"c{i}" for i in range(50))
    tab, _ = _click_tab(classes=many)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert len(result["target"]["classes"]) == click_target.MAX_CLASSES


async def test_a_single_long_token_is_bounded_too():
    """The COUNT bound is not a bound: one hashed class name from a build tool
    can be longer than eight ordinary ones together, and an id is unbounded by
    spec. Same character discipline as ``page_storage``."""
    from stealth_chrome_devtools_mcp.embedded import click_target

    tab, _ = _click_tab(element_id="i" * 500, classes=("c" * 500,))

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert len(result["target"]["id"]) == click_target.MAX_TOKEN_CHARS
    assert len(result["target"]["classes"][0]) == click_target.MAX_TOKEN_CHARS


async def test_an_aim_that_cannot_be_read_raises():
    """Same discipline as ``text_entry.entered_text``: the promised answer is a
    JSON string, and anything else is "could not be read", never a blank
    record. The aim is read BEFORE the click, so raising here costs a click that
    never happened rather than hiding one that did."""
    tab, _ = _click_tab(aim_answer=None)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert "could not read" in str(caught.value)


# ---------------------------------------------------------------------------
# click_element -- under a device-metrics override that carries a ``scale``
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [1.25, 0.8, 2.0])
async def test_click_lands_on_the_target_under_an_emulation_scale(scale):
    """F-1017 (T-5907). ``Input.dispatchMouseEvent`` takes widget coordinates, so
    under ``setDeviceMetricsOverride(scale=...)`` the page sees ``x / scale`` while
    the aim stays in CSS pixels: a click at CSS (30, 30) reached (24, 24) at 1.25
    and hit ``<body>``, and ``elementFromPoint`` at (30, 30) still said "button".

    RED before the fix: the press landed outside the box and the record still
    answered ``reason: None``."""
    tab, target = _click_tab(rect=(10.0, 20.0, 40.0, 20.0), input_scale=scale)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    pressed = [land for land in target.landings if land[0] == "mousePressed"]
    assert len(pressed) == 1, target.landings
    _, x, y, inside = pressed[0]
    assert inside, f"the press reached the page at ({x}, {y}), outside the box"
    assert (round(x, 6), round(y, 6)) == (30.0, 30.0)
    assert result["dispatch"] == "coordinate"
    assert result["reason"] is None


async def test_click_that_cannot_be_aimed_raises_instead_of_missing_silently():
    """The real event target is what decides, not ``elementFromPoint``: a press
    the page received outside an element the hit-test named must raise."""
    tab, target = _click_tab(rect=(10.0, 20.0, 40.0, 20.0), input_scale=1.25)
    real_receive = target.receive_mouse

    def _drifting(params):
        # The page moved under the input between the aim and the press.
        if params["type"] == "mousePressed":
            params = {**params, "x": params["x"] * 3}
        real_receive(params)

    target.receive_mouse = _drifting

    with pytest.raises(ToolError) as caught:
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert "missed" in str(caught.value)
    assert "SECRET-BUTTON-LABEL" not in str(caught.value)


async def test_an_unscaled_click_sends_no_corrective_move():
    """The guard against over-correcting: scale 1 is one probe move, one press."""
    tab, target = _click_tab()

    await DOMHandler.click_element(tab, CLICK_SELECTOR)

    kinds = [land[0] for land in target.landings]
    assert kinds == ["mouseMoved", "mousePressed", "mouseReleased"], kinds


# ---------------------------------------------------------------------------
# click_element -- review of F-1017 (PR 266)
# ---------------------------------------------------------------------------


def _presses(target):
    return [land for land in target.landings if land[0] == "mousePressed"]


async def test_a_page_that_navigates_on_the_press_gets_exactly_one_press():
    """RED before the fix: the post-press read threw (the document was gone), the
    generic fallback answered with ``Element.click`` and the page took a SECOND,
    synthetic click, reported as ``dispatch: synthetic``."""
    tab, target = _click_tab(navigates_on_press=True)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert len(_presses(target)) == 1, target.landings
    assert "click" not in target.calls, target.calls
    assert result["dispatch"] == "coordinate"


async def test_a_probe_that_lands_beyond_the_emulated_viewport_is_retried_nearer():
    """RED before the fix: at ``scale 0.8`` a move to x=1230 reaches the page at
    1537, beyond a 1280 viewport, and is DROPPED; the old code then claimed scale 1,
    pressed at the unscaled point and had no mousedown to compare."""
    tab, target = _click_tab(rect=(1200.0, 100.0, 60.0, 20.0), input_scale=0.8)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    ((_, x, y, inside),) = _presses(target)
    assert inside, (x, y)
    assert result["reason"] is None


async def test_a_click_whose_input_never_reaches_the_page_raises():
    """RED before the fix: nothing observed meant "scale 1", and the answer was a
    record that said the click reached the element."""
    tab, target = _click_tab(rect=(1200.0, 100.0, 60.0, 20.0), input_scale=0.1)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert "no probe move reached the page" in str(caught.value)
    assert not _presses(target), "nothing may be pressed at a point never measured"
    assert "click" not in target.calls


async def test_a_press_the_page_never_reported_raises():
    tab, target = _click_tab(swallows_press=True)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert "could not be verified" in str(caught.value)
    assert "click" not in target.calls, "a delivered press is never repeated"


@pytest.mark.parametrize("scale", [1.0, 0.8])
async def test_a_click_inside_a_frame_is_aimed_in_top_level_coordinates(scale):
    """RED before the fix: the aim was the frame-relative ``getClientRects`` point
    and the press went to (30, 30) of the TOP document, not the frame's button."""
    tab, target = _click_tab(
        rect=(10.0, 10.0, 80.0, 40.0), frame_offset=(100.0, 400.0), input_scale=scale
    )

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    ((_, x, y, inside),) = _presses(target)
    assert inside, (x, y)
    assert (round(x), round(y)) == (50, 30)  # frame-relative; the quad is (150, 430)
    assert result["reason"] is None


async def test_a_disabled_control_that_reports_no_press_is_not_a_miss():
    """Chrome sends a disabled control no mousedown; ``reason`` already says
    ``disabled``. Verifying the press would have failed two real-Chrome nodes."""
    tab, target = _click_tab(disabled=True, swallows_press=True)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert result["reason"] == "disabled"
    assert len(_presses(target)) == 1


# ---------------------------------------------------------------------------
# click_element -- second review of F-1017: the button is never left held
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [TimeoutError(), RuntimeError("socket closed")],
    ids=["timeout", "error"],
)
async def test_a_press_whose_reply_is_lost_does_not_leave_the_button_held(failure):
    """RED before the fix: the press was delivered, its reply timed out, and no
    ``mouseReleased`` followed -- the page stayed in the pressed state."""
    tab, target = _click_tab(fail_on={"mousePressed": (failure, True)})

    with pytest.raises(ToolError):
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert target.held is False
    assert "click" not in target.calls


async def test_a_cancelled_press_releases_and_stays_a_cancellation():
    """RED before the fix: ``CancelledError`` became ``ToolError`` and the button
    stayed held."""
    tab, target = _click_tab(fail_on={"mousePressed": (asyncio.CancelledError(), True)})

    with pytest.raises(asyncio.CancelledError):
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert target.held is False


async def test_a_cancelled_read_between_press_and_release_releases():
    tab, target = _click_tab(read_error=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert target.held is False


async def test_a_release_that_fails_is_retried_and_reported():
    tab, target = _click_tab(fail_on={"mouseReleased": (TimeoutError(), False)})

    with pytest.raises(ToolError) as caught:
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert "could not release" in str(caught.value)
    assert target.held is False


async def test_a_cancelled_release_retries_and_stays_a_cancellation():
    tab, target = _click_tab(
        fail_on={"mouseReleased": (asyncio.CancelledError(), False)}
    )

    with pytest.raises(asyncio.CancelledError):
        await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert target.held is False


async def test_a_small_aimed_point_is_not_accepted_with_a_two_pixel_error():
    """RED before the fix: an absolute 2 px tolerance accepted x=10 landing at 8
    (scale 1.25) as "there", pressed unscaled, and missed a 2 px target."""
    tab, target = _click_tab(rect=(9.0, 9.0, 2.0, 2.0), input_scale=1.25)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    ((_, x, y, inside),) = _presses(target)
    assert inside, (x, y)
    assert result["reason"] is None


async def test_a_disabled_control_under_the_point_exempts_press_verification():
    """RED before the fix: an enabled wrapper around a disabled child hit-tests to
    the child, Chrome sends no mousedown, and the click was called unverified."""
    tab, target = _click_tab(hit_disabled=True, swallows_press=True)

    result = await DOMHandler.click_element(tab, CLICK_SELECTOR)

    assert len(_presses(target)) == 1
    assert result["dispatch"] == "coordinate"


# ---------------------------------------------------------------------------
# click_element -- third review of F-1017: the cleanup survives a second cancel
# ---------------------------------------------------------------------------


def _release_that_waits(tab, target):
    """Make the first ``mouseReleased`` after a press wait on a gate.

    Answers ``(entered, gate)``: ``entered`` is set when the release is in flight,
    ``gate`` lets it through. The page receives the release only once the gate
    opens, so a cleanup that a second cancellation can skip leaves ``held`` True.
    """
    entered, gate = asyncio.Event(), asyncio.Event()
    real_send = tab.send

    async def send(cdp_obj, *args, **kwargs):
        if (
            getattr(cdp_obj, "__name__", "") == "dispatch_mouse_event"
            and target.pressed
        ):
            entered.set()
            await gate.wait()
        return await real_send(cdp_obj, *args, **kwargs)

    tab.send = send
    return entered, gate


@pytest.mark.parametrize(
    "failure",
    [asyncio.CancelledError(), TimeoutError()],
    ids=["cancelled-press", "timed-out-press"],
)
async def test_a_second_cancellation_during_the_cleanup_still_releases(failure):
    """RED before the fix: the cleanup ``mouseReleased`` was awaited bare, so a
    cancellation landing while it ran skipped the release AND the disarm."""
    tab, target = _click_tab(fail_on={"mousePressed": (failure, True)})
    entered, gate = _release_that_waits(tab, target)

    task = asyncio.ensure_future(DOMHandler.click_element(tab, CLICK_SELECTOR))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert target.held is False
    assert target.armed is None


async def test_the_cleanup_after_a_second_cancellation_is_bounded(monkeypatch):
    """A release that never answers must not hold the cancellation for ever."""
    monkeypatch.setattr(click_target, "INPUT_BUDGET_S", 0.05)
    tab, target = _click_tab(fail_on={"mousePressed": (asyncio.CancelledError(), True)})
    entered, _never = _release_that_waits(tab, target)

    task = asyncio.ensure_future(DOMHandler.click_element(tab, CLICK_SELECTOR))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)


async def test_press_verification_is_not_exempted_by_a_plain_ancestor_of_a_fieldset():
    """The disabled question is asked of a form control, never of ``closest`` over
    everything: ``<fieldset disabled>`` itself matches ``:disabled``, which would
    call a ``<div>`` inside it disabled (real-Chrome pin:
    ``test_e2e_click_under_emulation``). The hermetic tier cannot run the DOM, so
    this pins the one fact its fakes would otherwise hide."""
    assert "closest(':disabled')" not in click_target.AIM_JS
    assert "fieldset" not in click_target.AIM_JS.split("const inert")[1].split("};")[0]
