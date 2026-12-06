"""F-873: ``type_text`` returned ``True`` for two things it had not done.

Two defects, one shape — "reported success, changed nothing":

* **A — the Enter that cannot submit.** ``parse_newlines``'s Enter was a
  ``KeyboardEvent`` constructed in the page by ``element.apply``. An event a
  script constructs is ``isTrusted: false`` and carries no ``charCode``, and a
  form's *implicit submission* is performed by Blink on the **keypress** of a
  trusted Enter. Measured on Chrome 152, against a one-input form with a submit
  listener: synthetic keydown -> 0 submits; ``rawKeyDown`` (trusted, no
  keypress) -> 0 submits; ``keyDown`` carrying ``text="\\r"`` -> keydown +
  keypress + **1 submit**. Adding a separate ``char`` event on top produced a
  SECOND keypress and **2 submits**, so the one keyDown is not merely
  sufficient, it is the whole of it.

* **B — the success that was never checked.** Nothing between "dispatch the
  events" and ``return True`` ever asked the page whether the characters
  landed. Measured, same Chrome: ``readonly``, ``range``, ``date`` and
  ``color`` controls each take every key event and leave their value exactly
  where it was — and the tool answered ``True`` for all four.

The pins here are hermetic (``FakeTab`` + ``FakeTextField`` from
``tests/fakes.py``); the real-Chrome half is
``tests/test_e2e_type_text_verification.py``.
"""

from __future__ import annotations

import json

import pytest

from fakes import FakeTab, FakeTextField, left_the_document
from stealth_chrome_devtools_mcp.embedded import element_resolution, text_entry
from stealth_chrome_devtools_mcp.embedded.dom_handler import DOMHandler
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

pytestmark = pytest.mark.asyncio

SELECTOR = "#q"


def _key_frames(tab, *, type_=None):
    """Every ``Input.dispatchKeyEvent`` this tab was sent, params only."""
    frames = [
        f["params"]
        for f in tab.cdp_frames
        if f.get("method") == "Input.dispatchKeyEvent"
    ]
    if type_ is not None:
        frames = [p for p in frames if p.get("type") == type_]
    return frames


def _field_tab(**kwargs):
    field = FakeTextField(**kwargs)
    return FakeTab(select_result=field), field


# ---------------------------------------------------------------------------
# A -- the Enter must be a real key press
# ---------------------------------------------------------------------------


async def test_enter_is_dispatched_as_a_real_key_press():
    """The Enter reaches Chrome as ``Input.dispatchKeyEvent``, not page JS.

    RED before the fix: the only Enter was a ``KeyboardEvent`` built inside
    ``element.apply``, so no key event was dispatched at all.
    """
    tab, field = _field_tab(multiline=True)

    assert await DOMHandler.type_text(
        tab, SELECTOR, "abc\ndef", delay_ms=0, parse_newlines=True
    )

    enters = [p for p in _key_frames(tab) if p.get("key") == "Enter"]
    assert enters, tab.cdp_frames
    assert not any("KeyboardEvent" in js for js in field.apply_calls), field.apply_calls


async def test_enter_keydown_carries_the_text_that_makes_chrome_submit():
    """``keyDown`` must carry ``text="\\r"`` -- that is what produces the
    keypress a form's implicit submission is performed on (measured, Chrome
    152). ``key``/``code``/``windowsVirtualKeyCode`` come with it so a page's
    own keydown handler sees the key it would see from a keyboard."""
    tab, _ = _field_tab(multiline=True)

    await DOMHandler.type_text(
        tab, SELECTOR, "abc\ndef", delay_ms=0, parse_newlines=True
    )

    downs = [p for p in _key_frames(tab, type_="keyDown") if p.get("key") == "Enter"]
    assert len(downs) == 1, downs
    assert downs[0]["text"] == "\r"
    assert downs[0]["code"] == "Enter"
    assert downs[0]["windowsVirtualKeyCode"] == 13


async def test_enter_is_not_dispatched_twice():
    """No separate ``char`` event on top of the ``keyDown``.

    Measured: ``keyDown(text="\\r")`` + ``char(text="\\r")`` fires keypress
    TWICE and submits the form TWICE. One key press is one submit.
    """
    tab, _ = _field_tab(multiline=True)

    await DOMHandler.type_text(
        tab, SELECTOR, "abc\ndef", delay_ms=0, parse_newlines=True
    )

    enters = [p for p in _key_frames(tab) if p.get("key") == "Enter"]
    assert [p["type"] for p in enters] == ["keyDown", "keyUp"], enters


async def test_shift_enter_carries_the_shift_modifier():
    """``shift_enter=True`` must reach the page as a real Shift+Enter, so a
    chat app's ``event.shiftKey`` branch is taken. Shift is bit 8."""
    tab, _ = _field_tab(multiline=True)

    await DOMHandler.type_text(
        tab,
        SELECTOR,
        "abc\ndef",
        delay_ms=0,
        parse_newlines=True,
        shift_enter=True,
    )

    downs = [p for p in _key_frames(tab, type_="keyDown") if p.get("key") == "Enter"]
    assert downs and downs[0].get("modifiers") == 8, downs


async def test_characters_are_typed_with_the_full_key_lifecycle():
    """Each character gets a keyDown AND a keyUp.

    RED before the fix: ``Element.send_keys`` dispatched a lone ``char`` event
    per character, so ``keypress``+``input`` fired and ``keydown``/``keyup``
    never did -- a page whose autocomplete or shortcut handling is bound to
    ``keydown`` saw nothing at all.
    """
    tab, _ = _field_tab()

    await DOMHandler.type_text(tab, SELECTOR, "ab", delay_ms=0)

    assert [p["type"] for p in _key_frames(tab)] == [
        "keyDown",
        "keyUp",
        "keyDown",
        "keyUp",
    ]
    assert [p["text"] for p in _key_frames(tab, type_="keyDown")] == ["a", "b"]


# ---------------------------------------------------------------------------
# B -- success must be verified against the page
# ---------------------------------------------------------------------------


async def test_raises_when_the_control_does_not_accept_the_text():
    """A control that takes the events and keeps its value is a FAILURE.

    This is the measured Amazon/Gmail shape and the measured readonly/range/
    date/color shape alike: every key event delivered, the element's text
    unchanged. Before the fix the tool returned ``True``.
    """
    tab, _ = _field_tab(accepts=False)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.type_text(tab, SELECTOR, "usb c hub", delay_ms=0)

    message = str(caught.value)
    assert SELECTOR in message
    assert "9" in message  # the number of characters typed


async def test_the_failure_never_carries_the_typed_text():
    """The message reports shape and count only.

    A ``type_text`` failure reaches the durable log, the debug ring and Sentry
    at once, and the field it failed on may be a password box -- so the one
    thing it must never repeat is what was typed (same discipline as F-869's
    storage reader).
    """
    secret = "hunter2-correct-horse"
    tab, _ = _field_tab(accepts=False)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.type_text(tab, SELECTOR, secret, delay_ms=0)

    assert secret not in str(caught.value)
    assert "hunter" not in str(caught.value)


async def test_raises_when_the_readback_is_not_the_promised_json():
    """An unreadable element is "cannot be verified", which is also a failure.

    ``Element.apply`` hands back ``result[0].value``, and a script that THREW
    lands there as ``None`` -- silently. Answering ``True`` on the strength of
    an answer we could not read would be the same lie in a new costume.
    """

    class _MuteField(FakeTextField):
        async def apply(self, js_function, *args, **kwargs):
            if "JSON.stringify" in js_function:
                return None
            return await super().apply(js_function, *args, **kwargs)

    field = _MuteField()
    tab = FakeTab(select_result=field)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0)

    assert SELECTOR in str(caught.value)


async def test_returns_true_when_the_text_lands():
    """The guard against over-correcting: a control that accepts the text still
    answers ``True``, and the value is what was typed."""
    tab, field = _field_tab()

    assert await DOMHandler.type_text(tab, SELECTOR, "usb c hub", delay_ms=0) is True
    assert field.value == "usb c hub"


async def test_clear_first_then_typing_is_verified_against_the_cleared_state():
    """``clear_first`` empties the field programmatically; the verification
    baseline is what is there AFTER the clear, so the pre-existing text can
    never stand in for text that was never typed."""
    tab, field = _field_tab(value="old value", accepts=False)

    with pytest.raises(ToolError):
        await DOMHandler.type_text(tab, SELECTOR, "new", delay_ms=0)

    assert field.value == ""


async def test_a_contenteditable_is_verified_from_its_text_content():
    """A ``contentEditable`` element carries its text in ``textContent``.

    Measured: both dispatches insert into such a div and its ``.value`` is
    ``undefined``, which is why ``READ_JS`` branches on ``isContentEditable``.
    What THIS pin holds is the surrounding contract — an editable answers the
    read-back as ``editable``, takes the Enter as a newline rather than dropping
    it the way a single-line ``<input>`` does, and is verified line by line to a
    ``True``. The branch inside the JS is the page's to evaluate, so the witness
    for it is a real Chrome:
    ``tests/test_e2e_hard_dom.py::test_contenteditable_and_multiselect``.
    """
    tab, field = _field_tab(content_editable=True)

    assert await DOMHandler.type_text(
        tab, SELECTOR, "one\ntwo", delay_ms=0, parse_newlines=True
    )

    # An editable takes the Enter as a newline rather than dropping it the way
    # a single-line <input> does, so both lines are verified and both land.
    assert field.value == "one\ntwo"
    answer = json.loads(await field.apply(text_entry.READ_JS))
    assert answer == {"editable": True, "text": "one\ntwo"}


async def test_a_contenteditable_that_refuses_still_raises():
    """The guard on the branch above: reading ``textContent`` must not become a
    way for a refusing editable to pass."""
    tab, _ = _field_tab(content_editable=True, accepts=False)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.type_text(tab, SELECTOR, "hello", delay_ms=0)

    assert SELECTOR in str(caught.value)


async def test_the_clear_fallback_is_a_real_keyboard_clear():
    """``clear_first``'s fallback presses Ctrl+A then Delete over CDP.

    It used to send WebDriver's private-use codepoints (U+E009 for Ctrl, U+E017
    for Delete) through ``send_keys``, which dispatches them as literal ``char``
    text — CDP has never spoken that protocol. Measured against an
    ``<input value="preset-value">``: the old fallback left
    ``"\\ue009a\\ue017preset-value"``; ``clear_via_keyboard`` leaves ``""``.
    One home, shared with ``paste_text``.
    """
    field = FakeTextField(value="preset")
    tab = FakeTab(select_result=field)

    await text_entry.clear_via_keyboard(tab)

    downs = _key_frames(tab, type_="keyDown")
    # Modifier bits: Alt=1, Ctrl=2, Meta=4, Shift=8.
    assert [(p.get("key"), p.get("modifiers")) for p in downs] == [
        ("a", 2),
        ("Delete", 0),
    ], downs
    assert downs[0]["code"] == "KeyA"
    assert downs[1]["code"] == "Delete"


async def test_empty_text_is_not_a_failure():
    """Typing nothing changes nothing, and that is not a defect -- the
    verification must not fire on a caller that only wanted the clear."""
    tab, field = _field_tab(value="old value")

    assert await DOMHandler.type_text(tab, SELECTOR, "", delay_ms=0) is True
    assert field.value == ""


# ---------------------------------------------------------------------------
# C -- the page replaced the field after the text went in (STEALTH-…-FQ)
# ---------------------------------------------------------------------------

#: Chrome's reply to a read of a node whose document has no frame any more: the
#: page navigated, or moved the node out of the live document. FQ's wording.
DETACHED = "Node with given id does not belong to the document"


class _ReplacedField(FakeTextField):
    """A field the page can take out of its document: every read, and every
    focus (nodriver's ``focus`` is an ``apply`` too), then gets Chrome's reply
    for such a node, built from nodriver's own exception. ``on_focus`` runs
    once, after the field first takes the focus."""

    gone = False
    on_focus = None

    async def apply(self, js_function, *args, **kwargs):
        if self.gone:
            raise left_the_document(DETACHED)
        return await super().apply(js_function, *args, **kwargs)

    async def focus(self):
        if self.gone:
            raise left_the_document(DETACHED)
        await super().focus()
        self._focus_heard()

    def dom_focus(self):
        """``DOM.focus``, which the product uses now: the same hook, the same reply."""
        if self.gone:
            raise left_the_document(DETACHED)
        super().dom_focus()
        self._focus_heard()

    def _focus_heard(self):
        hook, self.on_focus = self.on_focus, None
        if hook is not None:
            hook()


class _RemountingTab(FakeTab):
    """A page that re-mounts its field once ``after`` input commands landed.

    The old node leaves the document. With ``keep`` a new field holding the same
    text takes its place (a framework re-rendering a controlled input); without
    it nothing does. From then on the selector resolves to what the page holds.
    ``after=0`` re-mounts it as soon as the tool focused it, before anything was
    sent.
    A given ``successor`` is used as the page built it, unfocused; the default
    one carries the old text and keeps the focus.
    """

    def __init__(self, field, *, after, keep, successor=None):
        super().__init__(select_result=field)
        self.field = field
        self.successor = None
        self._after = after
        self._keep = keep
        self._given = successor
        self.inputs = 0
        if after == 0:
            field.on_focus = self._remount

    def _remount(self):
        self.field.gone = True
        if self._given is not None:
            self.successor = self._given
        elif self._keep:
            self.successor = FakeTextField(value=self.field.value)
            self.successor.focused = True
        self._select_result = self.successor

    async def send(self, cdp_obj, *args, **kwargs):
        result = await super().send(cdp_obj, *args, **kwargs)
        if self.send_calls[-1] in ("dispatch_key_event", "insert_text"):
            self.inputs += 1
            if self.inputs == self._after:
                self._remount()
        return result


def _typed(tab):
    return "".join(
        p["text"] for p in _key_frames(tab, type_="keyDown") if p.get("key") != "Enter"
    )


async def test_a_field_re_mounted_after_the_last_key_is_read_back_through_its_successor():
    """RED before the fix: the read-back went to the node the page had just
    replaced and the tool answered ``Failed to type text: Node with given id
    does not belong to the document`` for text the page had taken. Still so when
    the successor looks like the field and holds the focus (T-24641): that is where
    the last key's text went too."""
    field = _ReplacedField()
    tab = _RemountingTab(field, after=6, keep=True)  # 3 characters, down + up

    assert await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0) is True

    assert tab.successor.value == "abc"
    assert _typed(tab) == "abc"  # read again, never typed again
    # the caller's resolution, and the one read-only look at its successor; the
    # elements the selector matched when the call began are asked apart
    assert tab.select_calls == [SELECTOR, SELECTOR]
    assert tab.select_all_calls == [SELECTOR]


async def test_a_field_re_mounted_by_the_last_key_without_the_focus_is_not_success():
    """T-24641 (review of 3a97aca2, MEDIUM): the node the keys were sent to is gone
    and the successor does not hold the focus, so the last key may have gone to the
    element that does. The call says so and is never ``True``."""
    field = _ReplacedField()
    successor = FakeTextField(value="abc")  # as the page built it: unfocused
    tab = _RemountingTab(field, after=6, keep=True, successor=successor)

    with pytest.raises(ToolError, match=r"replaced by the page after 3 of 3"):
        await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0)

    assert _typed(tab) == "abc"  # never typed again
    assert successor.value == "abc"


async def test_a_field_that_left_with_no_successor_is_reported_and_not_retyped(
    monkeypatch,
):
    monkeypatch.setattr(element_resolution, "REFIND_SECONDS", 0.0)
    field = _ReplacedField()
    tab = _RemountingTab(field, after=6, keep=False)

    with pytest.raises(ToolError, match=r"replaced by the page after 3 of 3"):
        await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0)

    assert _typed(tab) == "abc"


async def test_the_line_after_an_enter_is_not_typed_into_the_re_mounted_field():
    """T-24641 (review of 91e29435, MEDIUM): an Enter that makes the page replace
    its field is the last key the old field gets. The next line used to be typed
    into the successor (at the START of it, when it was a fresh node) and the tool
    answered ``True``. Once a key is out the call never continues into a
    successor: it stops, says how many keys went where, and sends nothing more."""
    field = _ReplacedField()
    tab = _RemountingTab(field, after=6, keep=True)  # "ab" (4), then Enter (2)

    with pytest.raises(ToolError, match=r"replaced by the page after 3 of 5"):
        await DOMHandler.type_text(
            tab, SELECTOR, "ab\ncd", delay_ms=0, parse_newlines=True
        )

    assert field.value == "ab"
    assert tab.successor.value == "ab"  # what the page carried over, untouched
    assert _typed(tab) == "ab"


async def test_paste_reads_back_through_the_re_mounted_field():
    field = _ReplacedField()
    tab = _RemountingTab(field, after=1, keep=True)  # the one insertText

    assert await DOMHandler.paste_text(tab, SELECTOR, "abc") is True

    assert tab.successor.value == "abc"
    inserts = [f for f in tab.cdp_frames if f.get("method") == "Input.insertText"]
    assert len(inserts) == 1


async def test_paste_into_a_field_re_mounted_without_the_focus_is_not_success():
    field = _ReplacedField()
    successor = FakeTextField(value="abc")
    tab = _RemountingTab(field, after=1, keep=True, successor=successor)

    with pytest.raises(ToolError, match=r"replaced by the page after 1 of 1"):
        await DOMHandler.paste_text(tab, SELECTOR, "abc")


async def test_an_enter_is_not_sent_to_the_successor_of_a_replaced_field():
    """T-24641: the same stop for the Enter. Codex's review of an earlier fix found
    the Enter going to whatever held the focus after a re-mount; the answer is now
    that it goes nowhere, and the tool says so instead of answering ``True``."""
    field = _ReplacedField()
    successor = FakeTextField(value="abc", multiline=True)
    tab = _RemountingTab(field, after=6, keep=True, successor=successor)

    with pytest.raises(ToolError, match=r"replaced by the page after 3 of 4"):
        await DOMHandler.type_text(
            tab, SELECTOR, "abc\n", delay_ms=0, parse_newlines=True
        )

    assert successor.value == "abc"
    assert _typed(tab) == "abc"
    assert not [p for p in _key_frames(tab, type_="keyDown") if p.get("key") == "Enter"]


class _FocusRewritingField(FakeTextField):
    """A control whose focus listener normalises its value (trims it)."""

    async def focus(self):
        if not self.focused:
            self.value = self.value.strip()
        await super().focus()

    def dom_focus(self):
        if not self.focused:
            self.value = self.value.strip()
        super().dom_focus()


async def test_a_focus_listener_on_the_successor_is_not_credited_as_the_paste():
    """Codex review, MEDIUM: the successor's baseline was read BEFORE it was
    focused, so a read-only successor whose focus listener rewrote its value
    looked as if it had taken the paste. It took nothing, and that is a failure."""
    field = _ReplacedField()
    successor = _FocusRewritingField(value=" 5 ", accepts=False)
    tab = _RemountingTab(field, after=0, keep=True, successor=successor)

    with pytest.raises(ToolError, match="did not change"):
        await DOMHandler.paste_text(tab, SELECTOR, "abc", clear_first=False)

    assert successor.value == "5"
    inserts = [f for f in tab.cdp_frames if f.get("method") == "Input.insertText"]
    assert len(inserts) == 1


async def test_a_refused_paste_is_not_rescued_by_the_successor_s_focus_listener():
    """Codex review of 206a1925, MEDIUM: the read AFTER the input focused the
    successor it found, and its focus listener's rewrite was credited as the
    paste. The read-only field took nothing, and that must stay a failure."""
    field = _ReplacedField(value=" 5 ", accepts=False)
    successor = _FocusRewritingField(value=" 5 ", accepts=False)
    tab = _RemountingTab(field, after=1, keep=True, successor=successor)

    with pytest.raises(ToolError, match=r"replaced by the page after 1 of 1"):
        await DOMHandler.paste_text(tab, SELECTOR, "abc", clear_first=False)

    assert successor.value == " 5 "  # never focused by anything


async def test_the_successor_of_a_field_replaced_by_the_last_key_is_never_focused():
    """Codex review of f67752f4, MEDIUM: a successor found after the last line was
    focused after the verdict, so its focus listener could rewrite the field after
    the tool had reported success. The call now stops at the departure, so nothing
    is resolved to be focused, let alone focused."""
    field = _ReplacedField()
    successor = _FocusRewritingField(value=" abc ")
    tab = _RemountingTab(field, after=6, keep=True, successor=successor)

    with pytest.raises(ToolError, match=r"replaced by the page after 3 of 3"):
        await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0)

    assert successor.value == " abc "
    assert successor.focused is False


class _LeavesAfterOneRead(_ReplacedField):
    """A successor the page re-mounts again right after it was read once."""

    then = None  # (tab, the field that replaces it)

    async def apply(self, js_function, *args, **kwargs):
        answer = await super().apply(js_function, *args, **kwargs)
        if "JSON.stringify" in js_function and self.then is not None:
            (tab, replacement), self.then = self.then, None
            self.gone = True
            tab._select_result = replacement
        return answer


async def test_a_field_re_mounted_twice_still_gets_no_enter():
    """T-24641: the successor the read-back found leaves again; the Enter belongs to
    the field that was typed into, which is gone, so it is sent to neither."""
    field = _ReplacedField()
    first = _LeavesAfterOneRead(value="abc")
    second = FakeTextField(value="abc", multiline=True)
    tab = _RemountingTab(field, after=6, keep=True, successor=first)
    first.then = (tab, second)

    with pytest.raises(ToolError, match=r"replaced by the page after 3 of 4"):
        await DOMHandler.type_text(
            tab, SELECTOR, "abc\n", delay_ms=0, parse_newlines=True
        )

    assert second.value == "abc"
    assert _typed(tab) == "abc"


async def test_an_empty_line_s_enter_is_not_sent_after_the_field_was_re_mounted():
    """T-24641: the first Enter makes the page re-mount its field; the second (an
    empty line) used to reach the successor and the tool reported success."""
    field = _ReplacedField(multiline=True)
    successor = FakeTextField(value="ab\n", multiline=True)
    tab = _RemountingTab(field, after=6, keep=True, successor=successor)

    with pytest.raises(ToolError, match=r"replaced by the page after 3 of 6"):
        await DOMHandler.type_text(
            tab, SELECTOR, "ab\n\ncd", delay_ms=0, parse_newlines=True
        )

    assert successor.value == "ab\n"
    assert _typed(tab) == "ab"
