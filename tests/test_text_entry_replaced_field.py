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

import inspect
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


async def test_the_sentences_never_carry_the_text():
    entry = text_entry.Entry(
        FakeTab(), FakeTextField(), SELECTOR, tool="type_text", verb="typed", total=17
    )
    for sent in (0, 5):
        entry.sent = sent
        for error in (entry.replaced(), entry.not_held("another element")):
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
    a hook, and ``read_current`` no longer carries a page-world ``focus`` of its own."""
    from stealth_chrome_devtools_mcp.embedded import element_resolution

    parameters = inspect.signature(text_entry.type_characters).parameters
    assert parameters["before_key"].default is inspect.Parameter.empty
    assert "focus" not in inspect.signature(element_resolution.read_current).parameters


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
