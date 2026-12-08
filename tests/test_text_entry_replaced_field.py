"""T-24641, hermetic: the keys of ``type_text`` / ``paste_text`` go only to the node
they resolved, and every way they cannot says so truthfully.

The real-Chrome half (``test_e2e_text_entry_replaced_field``) pins what a page does
to the field; this half pins the ORDER of what the tool asks and sends, and the one
home of each fact:

* before EVERY key: ``DOM.focus``, then the held-focus read, then the key;
* ONE hook (``type_characters``' ``before_key``, the signature T-24632 gave the
  sealed login), and one spelling of the focus and of the held-focus script;
* a departure before the first key is re-resolved (the caller's selector, only the
  successor that holds the focus is cleared or typed into); after the first key it
  is never re-resolved;
* "replaced" and "did not take the focus" are different sentences, and no sentence
  carries the text.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from pathlib import Path

import pytest

from fakes import FakeTab, FakeTextField
from stealth_chrome_devtools_mcp.embedded import (
    element_focus,
    login_form_action,
    text_entry,
)
from stealth_chrome_devtools_mcp.embedded.dom_handler import DOMHandler
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("instant_element_wait"),
]

SELECTOR = "#tb"
SECRET = "Zq7-fake-secret-9"


class _Page(FakeTab):
    """A tab that runs a callable after the Nth key event it is sent (a ``keyDown``
    and a ``keyUp`` are one event each) and keeps the page's order of events."""

    def __init__(self, field, events=None):
        super().__init__(select_result=field)
        self.events = [] if events is None else events
        self.after = {}
        self.key_events = 0

    async def send(self, cdp_obj, *args, **kwargs):
        result = await super().send(cdp_obj, *args, **kwargs)
        if self.send_calls[-1] == "dispatch_key_event":
            self.key_events += 1
            self.events.append("key")
            hook = self.after.pop(self.key_events, None)
            if hook is not None:
                hook()
        return result


class _Field(FakeTextField):
    """A field that logs, in the page's order, what is asked of it."""

    def __init__(self, events, **kwargs):
        super().__init__(**kwargs)
        self.events = events

    def dom_focus(self):
        self.events.append("focus")
        super().dom_focus()

    async def apply(self, js_function, *args, **kwargs):
        if "'activeElement'" in js_function:
            self.events.append("held")
        return await super().apply(js_function, *args, **kwargs)


def _typed(tab):
    return "".join(
        f["params"].get("text", "")
        for f in tab.cdp_frames
        if f.get("method") == "Input.dispatchKeyEvent"
        and f["params"].get("type") == "keyDown"
    )


def _cleared(field):
    return any("elem.value = ''" in js for js in field.apply_calls)


async def test_every_key_is_preceded_by_the_native_focus_and_the_held_read():
    events = []
    field = _Field(events, value="old")
    tab = _Page(field, events)

    assert await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0) is True

    assert field.value == "abc"
    # one "key" per key EVENT, and a character is a keyDown and a keyUp. From the
    # second key on the node is asked BEFORE it is focused again (what the last key
    # left behind), and once more after the last key.
    first = ["focus", "held", "key", "key"]
    later = ["held", "focus", "held", "key", "key"]
    assert events[-len(first + later * 2) - 1 :] == first + later * 2 + ["held"], events
    # and never through the page's own ``focus()``
    assert not any("focus()" in js for js in field.apply_calls)


async def test_the_hook_is_the_one_before_key_of_type_characters(monkeypatch):
    names = list(inspect.signature(text_entry.type_characters).parameters)
    assert names == ["tab", "element", "text", "delay", "before_key"]

    seen = []
    real = text_entry.type_characters

    async def spy(*args, **kwargs):
        seen.append(kwargs.get("before_key"))
        return await real(*args, **kwargs)

    monkeypatch.setattr(text_entry, "type_characters", spy)
    field = FakeTextField()
    await DOMHandler.type_text(FakeTab(select_result=field), SELECTOR, "ab", delay_ms=0)

    assert [hook.__func__ for hook in seen] == [text_entry.Entry.before_key]
    assert list(inspect.signature(text_entry.Entry.before_key).parameters) == [
        "self",
        "element",
    ]


def test_the_focus_and_the_held_script_have_one_home():
    """The login and the text tools share ``element_focus``: no second copy of the
    script that reads ``activeElement``, no second ``DOM.focus`` of a node."""
    package = Path(text_entry.__file__).resolve().parent.parent
    sources = {
        path.relative_to(package).as_posix(): path.read_text(encoding="utf-8")
        for path in package.rglob("*.py")
    }
    assert [
        name
        for name, text in sources.items()
        if "native(kind, 'activeElement')" in text
    ] == ["embedded/element_focus.py"]
    assert [
        name
        for name, text in sources.items()
        if "cdp.dom.focus(backend_node_id" in text
    ] == ["embedded/element_focus.py"]
    assert element_focus.HELD_JS in login_form_action._FOCUS_JS
    assert not hasattr(login_form_action, "_HELD_JS")
    assert not hasattr(login_form_action, "_ONLY_FOCUS_JS")


async def test_a_field_replaced_before_the_first_key_is_retried_on_its_successor():
    """Review items 1/6: the successor is the caller's selector resolved again, it
    is focused and asked before it is cleared, and the replaced node is never
    cleared, typed into, or read for a baseline."""
    events = []
    successor = _Field(events, value="old")
    old = _Field(events, value="old")
    tab = _Page(old, events)

    def replace():
        old.disconnected = True
        tab._select_result = successor

    real_focus = old.dom_focus

    def focus_then_replace():
        real_focus()
        replace()

    old.dom_focus = focus_then_replace

    assert await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0) is True

    assert successor.value == "abc"
    assert old.value == "old"
    assert not _cleared(old), "the replaced node was cleared"
    assert _cleared(successor)
    assert tab.select_calls == [SELECTOR, SELECTOR]
    assert _typed(tab) == "abc"


async def test_a_departure_after_the_first_key_is_never_re_resolved():
    events = []
    field = _Field(events)
    tab = _Page(field, events)
    tab.after[2] = lambda: setattr(field, "disconnected", True)  # after "a"

    with pytest.raises(ToolError, match=r"replaced by the page after 1 of 3") as c:
        await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0)

    assert tab.select_calls == [SELECTOR], "never resolved again once a key was out"
    assert _typed(tab) == "a"
    assert "the other 2 were not sent and nothing was sent twice" in str(c.value)


async def test_replaced_and_lost_the_focus_are_different_sentences():
    gone_field = FakeTextField()
    gone_field.disconnected = True

    class _Taken(FakeTextField):
        def dom_focus(self):
            super().dom_focus()
            self.focused = False  # the page gave the focus to another element

    class _Refused(FakeTextField):
        def __init__(self):
            super().__init__()
            self.focusable = False

    messages = {}
    for name, field in {
        "gone": gone_field,
        "taken": _Taken(),
        "refused": _Refused(),
    }.items():
        tab = FakeTab(select_result=field)
        with pytest.raises(ToolError) as caught:
            await DOMHandler.type_text(tab, SELECTOR, SECRET, delay_ms=0)
        messages[name] = str(caught.value)
        assert _typed(tab) == "", f"{name}: a key was sent"
        assert SECRET not in messages[name]
        assert "read-only" not in messages[name]

    assert "left the page, or the page replaced it" in messages["gone"]
    assert "did not take the page's focus (another element" in messages["taken"]
    assert "Chrome would not focus it: Element is not focusable" in messages["refused"]
    assert len(set(messages.values())) == 3


def _watch_calls(field):
    """``(armed, disposed)``: how many times the key watch was armed and disposed."""
    return (
        sum(
            "heard.forEach" in js and "addEventListener" in js
            for js in field.apply_calls
        ),
        sum(
            "watch.dispose()" in js and "activeElement" not in js
            for js in field.apply_calls
        ),
    )


async def test_the_watch_is_armed_once_before_the_keys_and_disposed_when_the_call_ends():
    """T-24804: ONE arm before the first key, one dispose after the last, whatever the
    number of keys, and the read before each key is the held read (no extra script)."""
    events = []
    field = _Field(events, value="old")
    tab = _Page(field, events)

    assert await DOMHandler.type_text(tab, SELECTOR, "abcd", delay_ms=0) is True

    assert _watch_calls(field) == (1, 1)
    held_reads = [js for js in field.apply_calls if "'activeElement'" in js]
    drains = ["if (true && watch" in js for js in held_reads]
    # the reads before the first key and the one after each DOM.focus only peek; the
    # one before each later key (3) and the one after the last drain: no extra read
    assert drains == [False] * 3 + [True, False] * 3 + [True], drains


async def test_the_watch_is_disposed_when_the_call_fails():
    events = []
    field = _Field(events)
    tab = _Page(field, events)
    tab.after[2] = lambda: setattr(field, "outside", 1)

    with pytest.raises(ToolError, match="another element than"):
        await DOMHandler.type_text(tab, SELECTOR, "abcd", delay_ms=0)

    assert _watch_calls(field) == (1, 1)


@pytest.mark.parametrize(
    ("after_event", "sent"), [(2, 1), (4, 2), (6, 3)], ids=["first", "second", "last"]
)
async def test_a_key_that_reached_another_element_stops_the_call_before_the_next(
    after_event, sent
):
    """The field held the focus at every check and a trusted edit reached another
    element: the call stops at the next read (the last key's: the one after it), after
    that key and no later one, with a sentence that carries counts only."""
    events = []
    field = _Field(events)
    tab = _Page(field, events)
    tab.after[after_event] = lambda: setattr(field, "outside", 1)

    with pytest.raises(ToolError) as caught:
        await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0)
    message = str(caught.value)

    assert f"after {sent} of 3 key press(es) had been sent" in message
    assert f"took number {sent} to another element than '{SELECTOR}'" in message
    assert f"the field holds the {sent - 1} before it" in message
    assert f"The other {3 - sent} were not sent and nothing was sent twice" in message
    assert _typed(tab) == "abc"[:sent]
    assert "abc" not in message


async def test_a_paste_that_reached_another_element_raises_the_same_sentence():
    class _Inserted(_Field):
        def insert(self, text):
            super().insert(text)
            self.outside = 1  # the insert's input event was heard at another element

    events = []
    field = _Inserted(events)
    tab = _Page(field, events)

    with pytest.raises(ToolError, match=r"after 1 of 1 insert\(s\) had been sent"):
        await DOMHandler.paste_text(tab, SELECTOR, SECRET)


async def test_a_page_that_moved_the_focus_after_the_last_key_is_a_success_only_with_proof():
    """After the LAST key, a field that lost the focus is a success when the watch saw
    the text arrive in it and nowhere else (a code box that advances), and a refusal
    when it saw nothing, or saw an edit elsewhere."""
    for inside, outside, ok in ((1, 0, True), (0, 0, False), (1, 1, False)):
        events = []
        field = _Field(events)
        tab = _Page(field, events)

        def moved(field=field, inside=inside, outside=outside):
            field.focused, field.inside, field.outside = False, inside, outside

        tab.after[2] = moved
        if ok:
            assert await DOMHandler.type_text(tab, SELECTOR, "a", delay_ms=0) is True
        else:
            with pytest.raises(
                ToolError, match="no longer held the focus after 1 of 1"
            ):
                await DOMHandler.type_text(tab, SELECTOR, "a", delay_ms=0)


async def test_a_page_that_moved_the_focus_before_another_key_is_refused_whatever_it_saw():
    events = []
    field = _Field(events)
    tab = _Page(field, events)

    def moved():
        field.focused, field.inside = False, 1

    tab.after[2] = moved
    with pytest.raises(ToolError, match="no longer held the focus after 1 of 2"):
        await DOMHandler.type_text(tab, SELECTOR, "ab", delay_ms=0)


class _Away(_Field):
    """A field the page takes the focus from after a key (``take``) and gives back at
    the ``back_at``-th read that follows, or never (``back_at=None``). Every read of
    the wait is a peek; the one before a key drains. ``polls`` counts the peeks."""

    def __init__(self, events, back_at=None):
        super().__init__(events)
        self.back_at = back_at
        self.away = False
        self.polls = 0
        #: an edit at another element that the read after the return reports
        self.late_outside = 0
        #: the poll from which ANOTHER ELEMENT holds the focus (None: never)
        self.elsewhere_at = None
        #: gives the focus away again right after it came back
        self.leave_again = False
        self.returned = False

    def take(self, **counts):
        self.focused, self.away = False, True
        for name, number in counts.items():
            setattr(self, name, number)
        self.events.append("away")

    def watch_reading(self, js_function):
        if self.away and "if (true && watch" not in js_function:
            self.polls += 1
            if self.elsewhere_at is not None and self.polls >= self.elsewhere_at:
                self.elsewhere = True
            if self.back_at is not None and self.polls >= self.back_at:
                self.focused, self.away, self.returned = True, False, True
                self.events.append("back")
        elif self.leave_again and self.returned:
            self.focused, self.returned = False, False
        reading = super().watch_reading(js_function)
        if self.focused and self.late_outside and "if (true && watch" in js_function:
            reading["outside"] = self.late_outside
        return reading


async def _bounded(awaitable):
    """Fail instead of hanging: a wait that never ends is the defect under test."""
    return await asyncio.wait_for(awaitable, timeout=20)


async def test_a_field_whose_focus_comes_back_is_typed_into_and_no_key_goes_meanwhile(
    monkeypatch,
):
    """T-25326: the page blurred the field on ``input`` and gives the focus back from a
    timer. The key that follows waits for it, reading only (no key, no ``DOM.focus``),
    and the call goes on from the same field. The number of reads it takes is the
    page's; the bound is far off (30 s) and the pause is zero, so no clock decides."""
    monkeypatch.setattr(element_focus, "RETURN_SECONDS", 30.0)
    monkeypatch.setattr(element_focus, "RETURN_POLL_SECONDS", 0.0)
    events = []
    field = _Away(events, back_at=7)
    tab = _Page(field, events)
    tab.after[2] = field.take

    assert await _bounded(DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0))

    assert field.value == "abc"
    assert _typed(tab) == "abc"
    assert field.polls == 7
    # the read before the key found it away, then the seven reads of the wait; no key and
    # no DOM.focus in between, the field was not focused again while it waited
    gap = events[events.index("away") : events.index("back") + 1]
    assert gap == ["away"] + ["held"] * 8 + ["back"], gap


async def test_a_field_whose_focus_never_comes_back_is_refused_after_the_bound(
    monkeypatch,
):
    """The page took the focus (to another element, or to nothing) and keeps it: the
    refusal is the one it always was, after the whole bound, with nothing more sent."""
    monkeypatch.setattr(element_focus, "RETURN_SECONDS", 0.5)
    monkeypatch.setattr(element_focus, "RETURN_POLL_SECONDS", 0.001)
    events = []
    field = _Away(events)
    tab = _Page(field, events)
    tab.after[2] = field.take

    started = time.monotonic()
    with pytest.raises(ToolError, match="no longer held the focus after 1 of 17"):
        await _bounded(DOMHandler.type_text(tab, SELECTOR, SECRET, delay_ms=0))
    waited = time.monotonic() - started

    assert waited >= 0.45, "refused before the bound ran out"
    assert field.polls >= 1
    assert _typed(tab) == SECRET[0]
    assert "key" not in events[events.index("away") :]


async def test_a_key_whose_text_went_elsewhere_is_refused_at_once_not_after_the_bound(
    monkeypatch,
):
    """Waiting is for a field the page merely blurred. When the watch saw a key's text
    arrive at another element the focus is not coming back to anything that matters:
    refused on the first read, the bound (30 s here) never started."""
    monkeypatch.setattr(element_focus, "RETURN_SECONDS", 30.0)
    events = []
    field = _Away(events, back_at=1)
    tab = _Page(field, events)
    tab.after[2] = lambda: field.take(outside=1)

    with pytest.raises(ToolError, match="no longer held the focus after 1 of 3"):
        await _bounded(DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0))

    assert field.polls == 0
    assert _typed(tab) == "a"


async def test_a_field_that_returns_with_a_key_elsewhere_still_stops_the_call(
    monkeypatch,
):
    """The focus is back, and the read that says so also reports an edit at another
    element: it is the same refusal as with the focus held all along."""
    monkeypatch.setattr(element_focus, "RETURN_SECONDS", 30.0)
    monkeypatch.setattr(element_focus, "RETURN_POLL_SECONDS", 0.0)
    events = []
    field = _Away(events, back_at=2)
    field.late_outside = 1
    tab = _Page(field, events)
    tab.after[2] = field.take
    with pytest.raises(ToolError, match="took number 1 to another element"):
        await _bounded(DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0))
    assert _typed(tab) == "a"


async def test_a_focus_on_another_element_is_refused_at_once_not_after_the_bound(
    monkeypatch,
):
    """The wait is for a focus that went NOWHERE. Another element holding it (an input,
    a button, an iframe) is what main refused at once, and a page that gives the focus
    back from there shortly after must not get its keys: refused on the first read, the
    bound (30 s) never started, and nothing more was sent."""
    monkeypatch.setattr(element_focus, "RETURN_SECONDS", 30.0)
    events = []
    field = _Away(events, back_at=1)
    tab = _Page(field, events)
    tab.after[2] = lambda: field.take(elsewhere=True)

    with pytest.raises(ToolError, match="no longer held the focus after 1 of 3"):
        await _bounded(DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0))

    assert field.polls == 0
    assert _typed(tab) == "a"


async def test_a_focus_that_goes_to_another_element_while_it_waits_ends_the_wait(
    monkeypatch,
):
    """Nowhere first (the body holds the focus), then on another element at the 3rd
    read: the wait ends at that read, instead of running to its bound (30 s)."""
    monkeypatch.setattr(element_focus, "RETURN_SECONDS", 30.0)
    monkeypatch.setattr(element_focus, "RETURN_POLL_SECONDS", 0.0)
    events = []
    field = _Away(events, back_at=99)
    field.elsewhere_at = 3
    tab = _Page(field, events)
    tab.after[2] = field.take

    with pytest.raises(ToolError, match="no longer held the focus after 1 of 3"):
        await _bounded(DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0))

    assert field.polls == 3
    assert _typed(tab) == "a"


async def test_the_last_key_waits_for_the_focus_too_and_a_success_needs_it_held(
    monkeypatch,
):
    """The wait is also the last key's (``after_keys``): a field the page blurred after
    its only key is a success when the focus comes back, and a refusal when it is away
    again on the read that follows the wait."""
    monkeypatch.setattr(element_focus, "RETURN_SECONDS", 30.0)
    monkeypatch.setattr(element_focus, "RETURN_POLL_SECONDS", 0.0)
    for leave_again in (False, True):
        events = []
        field = _Away(events, back_at=3)
        field.leave_again = leave_again
        tab = _Page(field, events)
        tab.after[2] = field.take
        call = DOMHandler.type_text(tab, SELECTOR, "a", delay_ms=0)

        if leave_again:
            with pytest.raises(
                ToolError, match="no longer held the focus after 1 of 1"
            ):
                await _bounded(call)
        else:
            assert await _bounded(call) is True
            assert field.value == "a"
        assert field.polls == 3
        assert _typed(tab) == "a"


async def test_the_wait_reads_at_least_once_even_with_no_time_to_wait():
    """``instant_element_wait`` zeroes the bound; the code path still runs: one read."""
    events = []
    field = _Away(events)
    tab = _Page(field, events)
    tab.after[2] = field.take

    with pytest.raises(ToolError, match="no longer held the focus after 1 of 2"):
        await _bounded(DOMHandler.type_text(tab, SELECTOR, "ab", delay_ms=0))

    assert element_focus.RETURN_SECONDS == 0.0
    assert field.polls == 1


async def test_the_sentences_never_carry_the_text():
    entry = text_entry.Entry(
        FakeTab(), FakeTextField(), SELECTOR, tool="type_text", verb="typed", total=17
    )
    for sent in (0, 5):
        entry.sent = sent
        for error in (
            entry.replaced(),
            entry.not_held("another element"),
            entry.elsewhere(),
        ):
            assert SECRET not in str(error)
            assert SELECTOR in str(error)


async def test_a_paste_into_a_field_replaced_before_the_insert_goes_to_its_successor():
    events = []
    successor = _Field(events, value="old")
    old = _Field(events, value="old")
    tab = _Page(old, events)
    real_focus = old.dom_focus

    def focus_then_replace():
        real_focus()
        old.disconnected = True
        tab._select_result = successor

    old.dom_focus = focus_then_replace

    assert await DOMHandler.paste_text(tab, SELECTOR, "hello") is True

    assert successor.value == "hello"
    assert old.value == "old"
    inserts = [f for f in tab.cdp_frames if f.get("method") == "Input.insertText"]
    assert len(inserts) == 1


def test_there_is_no_second_way_to_focus_a_field_before_a_key():
    """Convention 4 (review of 3a97aca2): ``type_characters`` cannot be called without
    a hook, and the text tools have ONE way to find a field again after a key
    (``Entry.find_successor``): ``element_resolution.read_current`` is gone."""
    from stealth_chrome_devtools_mcp.embedded import element_resolution

    parameters = inspect.signature(text_entry.type_characters).parameters
    assert parameters["before_key"].default is inspect.Parameter.empty
    assert not hasattr(element_resolution, "read_current")


async def test_a_successor_that_looks_different_is_refused_and_one_that_looks_the_same_is_not():
    old = _Field([], value="old")
    other = _Field([], value="2")
    other.look = "INPUT\x01text\x01\x01two"
    same = _Field([], value="old")
    for successor, typed in ((other, False), (same, True)):
        old.disconnected = False
        old.focused = False
        old.value = "old"
        tab = _Page(old)
        real_focus = old.dom_focus

        def focus_then_replace(real=real_focus, tab=tab, successor=successor):
            real()
            old.disconnected = True
            tab._select_result = successor

        old.dom_focus = focus_then_replace
        if typed:
            assert await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0) is True
            assert successor.value == "abc"
        else:
            with pytest.raises(
                ToolError, match="left the page, or the page replaced it"
            ):
                await DOMHandler.type_text(tab, SELECTOR, "abc", delay_ms=0)
            assert successor.value == "2"
            assert _typed(tab) == ""
        old.dom_focus = real_focus


class _SuccessorPage(_Page):
    """A page that, after the Nth key event, replaces ``old`` with ``successor``."""

    def __init__(self, old, successor, *, after):
        super().__init__(old)
        self.after[after] = lambda: self._swap(old, successor)

    def _swap(self, old, successor):
        old.disconnected = True
        self._select_result = successor


async def test_a_successor_holding_the_wrong_text_is_not_a_success():
    """Round 2, 1b/1c: a new node of the same look that holds the focus is accepted
    after the last key only when it holds exactly the baseline plus the text."""
    for carried in ("ohell", "hell", "hello"):
        old = _Field([], value="")
        successor = _Field([], value=carried)
        successor.focused = True
        tab = _SuccessorPage(old, successor, after=10)  # the last keyUp of "hello"
        if carried == "hello":
            assert await DOMHandler.type_text(tab, SELECTOR, "hello", delay_ms=0)
        else:
            with pytest.raises(ToolError, match="replaced by the page after 5 of 5"):
                await DOMHandler.type_text(tab, SELECTOR, "hello", delay_ms=0)


async def test_a_successor_that_was_already_on_the_page_is_never_a_successor():
    """Round 2, 1a and 2: the selector may name another element that was there from
    the start; a re-mounted field is a NEW node."""
    old = _Field([], value="")
    other = _Field([], value="")
    other.focused = True
    other.look = old.look  # the same look: only its id says it was already there
    tab = _Page(old)
    real_select_all = tab.query_selector_all

    async def both(selector, *args, **kwargs):
        await real_select_all(selector)
        return [old, other]

    tab.query_selector_all = both
    tab.after[10] = lambda: (
        setattr(old, "disconnected", True),
        setattr(tab, "_select_result", other),
    )
    with pytest.raises(ToolError, match="replaced by the page after 5 of 5"):
        await DOMHandler.type_text(tab, SELECTOR, "hello", delay_ms=0)
    assert other.value == ""


async def test_a_departed_enter_node_is_a_submit_only_when_nothing_holds_the_focus():
    for idle, ok in ((True, True), (False, False)):
        old = _Field([], value="")
        old.multiline = True
        tab = _Page(old)
        gone = _Field([], value="")
        gone.page_idle = idle
        tab.after[6] = lambda old=old, tab=tab, gone=gone: (
            setattr(old, "disconnected", True),
            setattr(tab, "_select_result", gone),
        )
        call = DOMHandler.type_text(
            tab, SELECTOR, "ab\n", delay_ms=0, parse_newlines=True
        )
        if ok:
            assert await call is True
        else:
            with pytest.raises(ToolError, match="replaced by the page after 3 of 3"):
                await call


async def test_a_caret_in_another_part_of_the_editor_is_named():
    class _Child(FakeTextField):
        def __init__(self):
            super().__init__(content_editable=True)
            self.focusable = False  # Chrome: Element is not focusable

    tab = FakeTab(select_result=_Child())
    with pytest.raises(ToolError, match="the caret is in another part of the editor"):
        await DOMHandler.type_text(tab, SELECTOR, "X", delay_ms=0, clear_first=False)


async def test_a_successor_with_other_content_gets_the_unconfirmed_sentence():
    """Round 3, item 2: a successor that holds the focus and other content is neither
    ``replaced`` (nothing says the text went elsewhere) nor a success."""
    old = _Field([], value="")
    successor = _Field([], value="(514) 55")
    successor.focused = True
    tab = _SuccessorPage(old, successor, after=10)

    with pytest.raises(ToolError, match="could not be confirmed") as c:
        await DOMHandler.type_text(tab, SELECTOR, "51455", delay_ms=0)

    assert "another" not in str(c.value)
    assert "51455" not in str(c.value)
