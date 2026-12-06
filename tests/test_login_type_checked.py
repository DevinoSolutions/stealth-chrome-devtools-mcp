"""The login's typing is checked before every key, hermetically (T-24632).

No browser: a tab that records the commands sent to it, and fields whose focus and
focus check the test scripts. The real-Chrome side (a page that replaces ``focus``,
takes the focus, navigates) is ``test_login_typing_host_check``.
"""

from __future__ import annotations

import pytest
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_form,
    login_form_action,
    login_frames,
    text_entry,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

SECRET = "Zq7-fake-secret-9"


class FakeTab:
    """Records every command (the key events are the ``keyDown`` ones with text)."""

    def __init__(self):
        self.sent = []

    async def send(self, command):
        self.sent.append(next(command))  # the command's own dict, before any reply

    def pressed(self):
        return sum(
            1
            for event in self.sent
            if event["method"] == "Input.dispatchKeyEvent"
            and event["params"].get("text")
        )


class FakeField:
    """A field whose own ``focus`` the page controls: calling it is the defect."""

    def __init__(self):
        self.page_world_focus_calls = 0

    async def focus(self):
        self.page_world_focus_calls += 1


async def test_type_characters_cannot_be_called_without_a_before_key():
    """T-24641 (convention 4): the page-world ``element.focus()`` branch is gone, so
    a caller cannot type without saying where its keys go."""
    tab, field = FakeTab(), FakeField()
    with pytest.raises(TypeError, match="before_key"):
        await text_entry.type_characters(tab, field, "abc", 0)
    assert field.page_world_focus_calls == 0
    assert tab.pressed() == 0


async def test_before_key_runs_before_each_key_instead_of_the_elements_own_focus():
    tab, field, order = FakeTab(), FakeField(), []

    async def before_key(element):
        assert element is field
        order.append(("check", tab.pressed()))

    await text_entry.type_characters(tab, field, "abc", 0, before_key=before_key)
    assert order == [("check", 0), ("check", 1), ("check", 2)]
    assert field.page_world_focus_calls == 0
    assert tab.pressed() == 3


async def test_what_before_key_raises_stops_the_typing_before_the_next_key():
    tab, field = FakeTab(), FakeField()

    async def before_key(_element):
        if tab.pressed() == 2:
            raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        await text_entry.type_characters(tab, field, "abcdef", 0, before_key=before_key)
    assert tab.pressed() == 2


class Cleared:
    """What a refusal cleared, in order: ``("field", field)`` (the field typed into,
    natively) and ``("passwords",)``. ``confirmed`` is what the native clear answers:
    a bool, or an exception it raises."""

    def __init__(self):
        self.done = []
        self.confirmed = True


@pytest.fixture
def cleared(monkeypatch):
    state = Cleared()

    async def clear_passwords(tab):
        state.done.append(("passwords",))

    async def clear(field):
        state.done.append(("field", field))
        if isinstance(state.confirmed, Exception):
            raise state.confirmed
        return state.confirmed

    monkeypatch.setattr(login_form, "clear_passwords", clear_passwords)
    monkeypatch.setattr(login_form_action, "clear", clear)
    return state


def _script(monkeypatch, *, focus=None, held=None, landed=None):
    async def focus_it(field):
        if focus is not None:
            await focus(field)

    async def holds_focus(field):
        return True if held is None else await held(field)

    async def land(field):
        if landed is not None:
            await landed(field)

    async def nothing(field):
        return None

    monkeypatch.setattr(login_form_action, "focus", focus_it)
    monkeypatch.setattr(login_form_action, "holds_focus", holds_focus)
    # the key watch (T-24804): armed before the first key, read after the last
    monkeypatch.setattr(login_form_action, "watch", nothing)
    monkeypatch.setattr(login_form_action, "landed", land)
    monkeypatch.setattr(login_form_action, "unwatch", nothing)


def _both(field, kind):
    return [("field", field)] + ([("passwords",)] if kind == "password" else [])


@pytest.mark.parametrize("kind", ["password", "username"])
async def test_a_field_that_cannot_be_focused_is_refused_and_cleared(
    monkeypatch, cleared, kind
):
    """The page moved on: ``DOM.focus`` of the held node fails. Typing stops after the
    keys already sent, what was typed is cleared (the typed field natively, and every
    password for a password), and the refusal is an unreadable form that never carries
    the text."""
    tab, field = FakeTab(), FakeField()

    async def focus(_field):
        if tab.pressed() == 2:
            raise login_form_action.FormActionUnreadableError

    _script(monkeypatch, focus=focus)
    with pytest.raises(ToolError) as caught:
        await login_frames.type_checked(tab, field, SECRET, 0, kind)
    why = str(caught.value)
    assert tab.pressed() == 2
    assert why.startswith(
        "the sign-in form could not be read to check where it sends what is typed, so "
    )
    assert f"what had been typed of the {kind} was cleared" in why
    assert "nothing was submitted" in why
    assert SECRET not in why
    assert login_cause.of("refused", why) == "form_unreadable"
    assert cleared.done == _both(field, kind)


async def test_a_field_that_lost_the_focus_stops_the_typing(monkeypatch, cleared):
    tab, field = FakeTab(), FakeField()

    async def held(_field):
        return tab.pressed() < 1

    _script(monkeypatch, held=held)
    with pytest.raises(ToolError) as caught:
        await login_frames.type_checked(tab, field, SECRET, 0)
    why = str(caught.value)
    assert tab.pressed() == 1
    assert "the page moved the focus off the password field" in why
    assert SECRET not in why
    assert login_cause.of("refused", why) == "form_unreadable"
    assert cleared.done == _both(field, "password")


@pytest.mark.parametrize("on", ["a key", "the last key"])
@pytest.mark.parametrize("kind", ["password", "username"])
async def test_a_key_whose_text_went_to_another_element_stops_the_typing(
    monkeypatch, cleared, kind, on
):
    """T-24804: the field held the focus at every check, and the watch says a trusted
    edit reached another element. Typing stops before the next key (after the last one
    the read after it says so), what was typed is cleared, and the refusal is the
    unreadable form (``form_unreadable``) that says how many keys were out and that a
    typed key went to another element, never the text."""
    tab, field = FakeTab(), FakeField()

    async def held(_field):
        if on == "a key" and tab.pressed() == 2:
            raise login_form_action.KeyElsewhereError
        return True

    async def landed(_field):
        raise login_form_action.KeyElsewhereError

    _script(monkeypatch, held=held, landed=landed if on == "the last key" else None)
    with pytest.raises(ToolError) as caught:
        await login_frames.type_checked(tab, field, SECRET, 0, kind)
    why = str(caught.value)
    expected = 2 if on == "a key" else len(SECRET)
    assert tab.pressed() == expected
    assert f"another element than the {kind} field" in why
    assert f"after {expected} of {len(SECRET)} were typed" in why
    assert f"what had been typed of the {kind} was cleared" in why
    assert "nothing was submitted" in why
    assert SECRET not in why
    assert "moved the focus off" not in why
    assert login_cause.of("refused", why) == "form_unreadable"
    assert cleared.done == _both(field, kind)


@pytest.mark.parametrize("focus_fails", [True, False])
async def test_a_field_the_page_replaced_has_its_own_sentence(
    monkeypatch, cleared, focus_fails
):
    """A re-render that swaps the field for a clone: the held node is no longer in the
    document. That is not a focus the page took (both orders: ``DOM.focus`` of a node
    that left the page fails, or it is not refused and the read says so)."""
    tab, field = FakeTab(), FakeField()

    async def focus(_field):
        if focus_fails and tab.pressed() == 1:
            raise login_form_action.FormActionUnreadableError

    async def held(_field):
        if tab.pressed() == 1:
            raise login_form_action.FieldGoneError
        return True

    _script(monkeypatch, focus=focus, held=held)
    with pytest.raises(ToolError) as caught:
        await login_frames.type_checked(tab, field, SECRET, 0)
    why = str(caught.value)
    assert tab.pressed() == 1
    assert "the page replaced or removed the password field" in why
    assert "moved the focus" not in why
    assert SECRET not in why
    assert login_cause.of("refused", why) == "form_unreadable"


async def test_a_field_that_holds_the_focus_is_typed_in_full(monkeypatch, cleared):
    tab, field = FakeTab(), FakeField()
    _script(monkeypatch)
    await login_frames.type_checked(tab, field, SECRET, 0)
    assert tab.pressed() == len(SECRET)
    assert field.page_world_focus_calls == 0
    assert cleared.done == []


def _gone_with(message):
    error = login_form_action.FormActionUnreadableError()
    error.__cause__ = ProtocolException({"code": -32000, "message": message})
    return error


@pytest.mark.parametrize(
    ("confirmed", "said"),
    [
        (True, "was cleared (the page can put it back)"),
        (False, "could not be confirmed cleared"),
        (
            _gone_with("No node with given id found"),
            "was cleared (the page can put it back)",
        ),
        (
            login_form_action.FormActionUnreadableError(),
            "could not be confirmed cleared",
        ),
    ],
)
async def test_the_refusal_says_cleared_only_when_it_is_known(
    monkeypatch, cleared, confirmed, said
):
    """True when the field read back empty or the page that held it is gone (what was
    typed went with it); an unreadable field that is not known to be gone, or a read
    that is not empty, is never called cleared."""
    cleared.confirmed = confirmed
    tab, field = FakeTab(), FakeField()

    async def focus(_field):
        raise login_form_action.FormActionUnreadableError

    _script(monkeypatch, focus=focus)
    with pytest.raises(ToolError) as caught:
        await login_frames.type_checked(tab, field, SECRET, 0)
    why = str(caught.value)
    assert said in why
    assert "nothing was submitted" in why
    assert ("could not be confirmed cleared" in why) != ("was cleared" in why)


@pytest.mark.parametrize("kind", ["password", "username"])
async def test_a_read_back_of_a_field_that_has_gone_is_an_unreadable_form(
    monkeypatch, cleared, kind
):
    async def gone(_field, _length):
        raise ProtocolException("No node with given id found")

    monkeypatch.setattr(login_form, "holds", gone)
    field = FakeField()
    with pytest.raises(ToolError) as caught:
        await login_frames.holds(FakeTab(), field, 5, kind)
    why = str(caught.value)
    assert login_cause.of("refused", why) == "form_unreadable"
    assert "nothing was submitted" in why
    assert cleared.done == _both(field, kind)


async def test_a_read_back_that_answers_is_passed_on(monkeypatch):
    async def answers(_field, length):
        return length == 5

    monkeypatch.setattr(login_form, "holds", answers)
    assert await login_frames.holds(FakeTab(), FakeField(), 5) is True
    assert await login_frames.holds(FakeTab(), FakeField(), 6) is False


async def test_a_replaced_field_whose_clear_is_not_confirmed_is_not_called_cleared(
    monkeypatch, cleared
):
    """The native clear answers ``False`` for a field that is no longer in its page (its
    replacement is not the node that was emptied): whatever the order of the failure,
    the sentence is the unconfirmed one."""
    cleared.confirmed = False
    tab, field = FakeTab(), FakeField()

    async def held(_field):
        raise login_form_action.FieldGoneError

    _script(monkeypatch, held=held)
    with pytest.raises(ToolError) as caught:
        await login_frames.type_checked(tab, field, SECRET, 0)
    why = str(caught.value)
    assert (
        "what had been typed of the password could not be confirmed cleared, and "
        in why
    )
    assert "was cleared" not in why
    assert "the page replaced or removed the password field" in why
