"""A form action that cannot be read is refused, never read as "no form" (T-24770).

``form_action`` answers ``None`` only when the page says the field is in no form. A
script that threw, a node that is gone, a frame with no world and an answer that is not
a URL string all raise ``FormActionUnreadableError``, and the gates before typing and
before Enter turn that into a refusal of their own (cause ``form_unreadable``, never
"the page is on a host"). The gates judge the very field they are given. Hermetic: the
page's answer is faked at the one place it enters.
"""

from __future__ import annotations

import pytest
from nodriver import cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    element_focus,
    login_cause,
    login_form,
    login_form_action,
    login_frames,
    login_trace,
    page_natives,
    text_entry,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

FRAME = "frame-1"


class _Field:
    """What ``find_field`` hands back for a frame of this process: it can be asked a
    page-side script, and records it."""

    def __init__(self, events=None):
        self.events = [] if events is None else events

    async def apply(self, script):
        self.events.append(("apply", script))


def _page_answers(monkeypatch, value=None, *, raises=None):
    seen = []

    async def run(field, script, **_more):
        seen.append(field)
        if raises is not None:
            raise raises
        return value

    monkeypatch.setattr(page_natives, "run", run)
    return seen


@pytest.mark.parametrize(
    "answer",
    [
        None,  # a script that threw reads None, a frame with no world too
        "",
        "https://login.example/",  # a bare string is not the script's answer
        {},
        {"form": True},
        {"action": ""},
        {"action": None},
        {"action": 7},
        {"action": ["https://login.example/"]},
    ],
)
async def test_an_answer_that_is_not_a_url_is_unreadable(monkeypatch, answer):
    _page_answers(monkeypatch, answer)
    with pytest.raises(login_form_action.FormActionUnreadableError):
        await login_form_action.form_action(_Field())


@pytest.mark.parametrize(
    "error",
    [
        page_natives.ReadError("the script threw"),
        ProtocolException({"code": -32000, "message": "No node with given id found"}),
        page_natives.FrameGone({"code": -32000, "message": "gone"}),
    ],
)
async def test_a_node_that_is_gone_or_a_script_that_threw_is_unreadable(
    monkeypatch, error
):
    _page_answers(monkeypatch, raises=error)
    with pytest.raises(login_form_action.FormActionUnreadableError):
        await login_form_action.form_action(_Field())


async def test_only_the_pages_own_no_form_answer_is_none(monkeypatch):
    _page_answers(monkeypatch, {"form": False})
    assert await login_form_action.form_action(_Field()) is None
    _page_answers(monkeypatch, {"action": "https://login.example/go"})
    assert await login_form_action.form_action(_Field()) == "https://login.example/go"


async def test_the_field_asked_about_is_the_field_given(monkeypatch):
    seen = _page_answers(monkeypatch, {"form": False})
    field = _Field()
    await login_form_action.form_action(field)
    assert seen == [field]


async def test_a_field_of_another_process_is_asked_in_its_own_session(monkeypatch):
    asked = []

    async def apply(self, script):
        asked.append(script)
        return {"action": "https://login.example/go"}

    monkeypatch.setattr(login_form.RemoteField, "apply", apply)
    field = login_form.RemoteField(None, "session", "object")
    assert await login_form_action.form_action(field) == "https://login.example/go"
    assert asked == [login_form_action._SCRIPT]


def _gate():
    async def url_in(_tab, _tree, _frame_id):
        return "https://login.example/signin"

    return login_frames.Gate(
        ["login.example"],
        "work",
        url_in,
        login_frames.origin_allowed,
        lambda _hosts, _url: None,
    )


class _Tab:
    async def send(self, _command):
        return None


def _form_says(monkeypatch, answer, *, held=True):
    """The page's answer, faked at the one place it enters: ``form_action`` (the gate
    before typing) and ``read_form`` (the check before Enter, which also says whether
    the field holds the focus)."""
    seen = []

    async def form_action(field):
        seen.append(field)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def read_form(field):
        return await form_action(field), held

    monkeypatch.setattr(login_form_action, "form_action", form_action)
    monkeypatch.setattr(login_form_action, "read_form", read_form)
    return seen


def _clearing(monkeypatch, confirmed=True):
    """Every password field is cleared through ``clear_passwords`` (the list returned);
    the field typed into is cleared natively, in its own world (``("clear", None)`` in
    the field's events), for a password and a username alike."""
    cleared = []

    async def clear_passwords(tab):
        cleared.append(tab)

    async def clear(field):
        getattr(field, "events", []).append(("clear", None))
        return confirmed

    monkeypatch.setattr(login_form, "clear_passwords", clear_passwords)
    monkeypatch.setattr(login_form_action, "clear", clear)
    return cleared


async def test_the_gate_before_typing_judges_the_field_it_is_given(monkeypatch):
    seen = _form_says(monkeypatch, "https://login.example/go")
    field = _Field()
    assert await login_frames.type_gate(_Tab(), _gate(), field, FRAME) == ""
    assert seen == [field]


async def test_the_gate_before_typing_refuses_an_unreadable_action_in_its_own_words(
    monkeypatch,
):
    _form_says(monkeypatch, login_form_action.FormActionUnreadableError())
    why = await login_frames.type_gate(_Tab(), _gate(), _Field(), FRAME)
    assert why.startswith("the sign-in form could not be read to check where")
    assert "nothing was typed" in why
    assert "not on a host" not in why
    assert login_cause.of("needs_user", why) == "form_unreadable"
    assert login_cause.fix("form_unreadable", "work") == (
        "`stealthy login try work --watch`"
    )


async def test_the_gate_passes_a_form_in_no_form_and_an_allowed_action(monkeypatch):
    for action in (None, "https://login.example/go"):
        _form_says(monkeypatch, action)
        assert await login_frames.type_gate(_Tab(), _gate(), _Field(), FRAME) == ""


async def test_the_gate_still_refuses_an_action_on_another_host(monkeypatch):
    _form_says(monkeypatch, "https://evil.example/collect")
    why = await login_frames.type_gate(_Tab(), _gate(), _Field(), FRAME)
    assert why.startswith(login_frames.ORIGIN_REFUSAL)
    assert "the form's action is on evil.example" in why
    assert login_cause.of("needs_user", why) == "host_not_allowed"


def _focus_world(monkeypatch, *, events=None):
    """``DOM.focus`` of the field, faked at the one place it enters."""
    events = [] if events is None else events

    async def focus(field):
        events.append("focus")

    async def watch(field, *, enter=False, action=None):
        assert enter, "before Enter the watch carries the Enter guard (T-24787)"
        events.append("watch")

    monkeypatch.setattr(login_form_action, "focus", focus)
    monkeypatch.setattr(login_form_action, "watch", watch)
    return events


async def test_before_enter_asks_the_same_field_and_leaves_an_allowed_form_alone(
    monkeypatch,
):
    seen = _form_says(monkeypatch, "https://login.example/go")
    cleared = _clearing(monkeypatch)
    _focus_world(monkeypatch)
    field = _Field()
    assert await login_frames.before_enter(_Tab(), _gate(), field) is None
    assert seen == [field]
    assert cleared == []


async def test_before_enter_refuses_and_clears_when_the_form_now_sends_elsewhere(
    monkeypatch,
):
    _form_says(monkeypatch, "https://evil.example/collect")
    cleared = _clearing(monkeypatch)
    _focus_world(monkeypatch)
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(_Tab(), _gate(), _Field())
    why = str(caught.value)
    assert (
        "the password was cleared (the page can put it back) and nothing was submitted"
        in why
    )
    assert "the form's action is on evil.example" in why
    assert login_cause.of("needs_user", why) == "host_not_allowed"
    assert len(cleared) == 1


async def test_before_enter_refuses_and_clears_an_action_it_cannot_read(monkeypatch):
    _form_says(monkeypatch, login_form_action.FormActionUnreadableError())
    cleared = _clearing(monkeypatch)
    _focus_world(monkeypatch)
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(_Tab(), _gate(), _Field())
    why = str(caught.value)
    assert (
        "the password was cleared (the page can put it back) and nothing was submitted"
        in why
    )
    assert login_cause.of("needs_user", why) == "form_unreadable"
    assert len(cleared) == 1


@pytest.mark.parametrize("kind", ["password", "username"])
async def test_before_enter_focuses_then_reads_then_asks_who_holds_the_focus(
    monkeypatch, kind
):
    """The field the gate judges is focused again, then ONE native read of that field
    says where its form sends and, after it, whether it still holds the focus: a focus
    handler that changes the form is read, and one that moves the focus is caught."""
    events = []
    field = _Field(events)
    _focus_world(monkeypatch, events=events)

    async def read_form(seen):
        events.append("read" if seen is field else "read another")
        return "https://login.example/go", True

    monkeypatch.setattr(login_form_action, "read_form", read_form)
    _clearing(monkeypatch)
    extra = () if kind == "password" else (kind,)
    await login_frames.before_enter(_Tab(), _gate(), field, *extra)
    assert events == ["focus", "read", "watch"]


@pytest.mark.parametrize("kind", ["password", "username"])
async def test_a_page_that_took_the_focus_off_the_field_gets_nothing_submitted(
    monkeypatch, kind
):
    """T-24770 (recheck of 9fc7ba1c): Enter goes to whatever has focus. The form still
    reads as allowed, but the field no longer holds the focus: what was typed is cleared
    and the login refuses, as a form that could not be read (``form_unreadable``)."""
    _form_says(monkeypatch, "https://login.example/go", held=False)
    cleared = _clearing(monkeypatch)
    events = []
    _focus_world(monkeypatch)
    extra = () if kind == "password" else (kind,)
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(_Tab(), _gate(), _Field(events), *extra)
    why = str(caught.value)
    assert f"the page moved the focus off the {kind} field" in why
    assert (
        f"the {kind} was cleared (the page can put it back) and nothing was submitted"
        in why
    )
    assert login_cause.of("needs_user", why) == "form_unreadable"
    assert login_cause.fix("form_unreadable", "work") == (
        "`stealthy login try work --watch`"
    )
    assert len(cleared) == (kind == "password")
    assert ("clear", None) in events
    assert ("apply", text_entry.CLEAR_JS) not in events


@pytest.mark.parametrize("kind", ["password", "username"])
@pytest.mark.parametrize(
    "gone",
    [
        ProtocolException(
            {
                "code": -32000,
                "message": "Node with given id does not belong to the document",
            }
        ),
        ProtocolException({"code": -32000, "message": "No node with given id found"}),
        page_natives.FrameGone({"code": -32000, "message": "gone"}),
    ],
)
async def test_a_field_whose_document_is_gone_is_refused_as_an_unreadable_form(
    monkeypatch, kind, gone
):
    """T-24770 (recheck of 9fc7ba1c): the page navigated between the typing and the
    check, so focusing the field raises. It used to leave ``before_enter`` as a raw
    protocol error (outcome ``error``, no cause); it is an unreadable form, as it was
    when only the action was read."""
    form_action_asked = _form_says(monkeypatch, "https://login.example/go")
    cleared = _clearing(monkeypatch)
    events = []

    class Tab:
        @staticmethod
        async def send(_command):
            raise gone

    class Gone(_Field):
        backend_node_id = cdp.dom.BackendNodeId(7)
        tab = Tab

    extra = () if kind == "password" else (kind,)
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(_Tab(), _gate(), Gone(events), *extra)
    why = str(caught.value)
    assert why.startswith("the sign-in form could not be read to check where")
    assert (
        f"the {kind} was cleared (the page can put it back) and nothing was submitted"
        in why
    )
    assert login_cause.of("needs_user", why) == "form_unreadable"
    assert form_action_asked == []
    assert len(cleared) == (kind == "password")
    assert ("clear", None) in events
    assert ("apply", text_entry.CLEAR_JS) not in events


async def test_focus_is_the_browsers_own_command_for_a_field_of_this_process(
    monkeypatch,
):
    """``DOM.focus`` by backend node id, not nodriver's ``Element.focus``, which calls
    the field's own ``focus()`` in the page's world, where a page can replace it."""
    sent = []

    class Tab:
        @staticmethod
        async def send(command):
            sent.append(command)

    class Node:
        backend_node_id = cdp.dom.BackendNodeId(7)
        tab = Tab

        async def focus(self):
            raise AssertionError("the page's own focus() was called")

    await login_form_action.focus(Node())
    assert len(sent) == 1
    assert next(iter(sent[0]))["method"] == "DOM.focus"


def _remote(monkeypatch, *, focused):
    """A ``RemoteField`` whose ``DOM.focus`` is recorded and whose page-side read says
    its form sends to a login host and that ``focused`` holds."""
    sent = []

    async def send(tab, command, session):
        sent.append((tab, session))

    async def apply(self, script):
        if element_focus.WATCH_KEY in script:  # the arming script of the Enter guard
            return True
        return {"action": "https://login.example/go", "focused": focused}

    monkeypatch.setattr(login_form, "_send", send)
    monkeypatch.setattr(login_form.RemoteField, "apply", apply)
    tab = _Tab()
    return tab, login_form.RemoteField(tab, "frame-session", "object"), sent


async def test_before_enter_focuses_a_field_of_another_process_in_its_own_session(
    monkeypatch,
):
    """The same call for a ``RemoteField``: ``DOM.focus`` in the frame's own session,
    which is also how it was typed into, and the read of it is the same one."""
    tab, field, sent = _remote(monkeypatch, focused=True)
    await login_frames.before_enter(tab, _gate(), field)
    assert sent == [(tab, "frame-session")]


async def test_a_remote_field_that_lost_the_focus_is_refused(monkeypatch):
    tab, field, _sent = _remote(monkeypatch, focused=False)
    cleared = _clearing(monkeypatch)
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(tab, _gate(), field)
    assert "moved the focus off the password field" in str(caught.value)
    assert len(cleared) == 1


@pytest.mark.parametrize("focused", [None, "yes", 1])
async def test_an_answer_that_does_not_say_whether_the_field_holds_the_focus_is_unreadable(
    monkeypatch, focused
):
    """Never read as "it does": the check before Enter needs a boolean."""
    _page_answers(
        monkeypatch, {"action": "https://login.example/go", "focused": focused}
    )
    with pytest.raises(login_form_action.FormActionUnreadableError):
        await login_form_action.read_form(_Field())


async def test_read_form_says_where_it_sends_and_whether_the_field_holds_the_focus(
    monkeypatch,
):
    seen = _page_answers(
        monkeypatch, {"action": "https://login.example/go", "focused": False}
    )
    field = _Field()
    assert await login_form_action.read_form(field) == (
        "https://login.example/go",
        False,
    )
    assert seen == [field]
    _page_answers(monkeypatch, {"form": False, "focused": True})
    assert await login_form_action.read_form(_Field()) == (None, True)


async def test_before_enter_on_the_username_clears_the_username_and_says_so(
    monkeypatch,
):
    """Nothing but the username is typed at that step: it is the field that is cleared
    (the password fields are not touched), and the message says which."""
    _form_says(monkeypatch, "https://evil.example/collect")
    cleared = _clearing(monkeypatch)
    _focus_world(monkeypatch)
    events = []
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(_Tab(), _gate(), _Field(events), "username")
    why = str(caught.value)
    assert (
        "the username was cleared (the page can put it back) and nothing was submitted"
        in why
    )
    assert "the password was cleared" not in why
    assert "the form's action is on evil.example" in why
    assert login_cause.of("needs_user", why) == "host_not_allowed"
    assert ("clear", None) in events
    assert ("apply", text_entry.CLEAR_JS) not in events
    assert cleared == []


async def test_before_enter_on_the_username_refuses_an_action_it_cannot_read(
    monkeypatch,
):
    _form_says(monkeypatch, login_form_action.FormActionUnreadableError())
    _clearing(monkeypatch)
    _focus_world(monkeypatch)
    events = []
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(_Tab(), _gate(), _Field(events), "username")
    why = str(caught.value)
    assert (
        "the username was cleared (the page can put it back) and nothing was submitted"
        in why
    )
    assert "where it sends what is typed" in why
    assert "sends the password" not in why
    assert login_cause.of("needs_user", why) == "form_unreadable"
    assert ("clear", None) in events
    assert ("apply", text_entry.CLEAR_JS) not in events


def _notes(monkeypatch):
    seen = []
    monkeypatch.setattr(login_trace, "note", lambda **facts: seen.append(facts))
    return seen


async def test_a_refusal_at_enter_notes_that_it_was_cleared_not_that_it_was_not_typed(
    monkeypatch,
):
    """The trace is read by a person deciding what happened: a password that WAS typed
    and then cleared must not be recorded as "not typed"."""
    _form_says(monkeypatch, "https://evil.example/collect")
    _clearing(monkeypatch)
    _focus_world(monkeypatch)
    notes = _notes(monkeypatch)
    with pytest.raises(ToolError):
        await login_frames.before_enter(_Tab(), _gate(), _Field())
    assert [one["gate"] for one in notes] == [
        "not submitted: the form's action is on evil.example"
    ]


async def test_a_refusal_before_typing_still_notes_that_nothing_was_typed(monkeypatch):
    _form_says(monkeypatch, "https://evil.example/collect")
    notes = _notes(monkeypatch)
    assert await login_frames.type_gate(_Tab(), _gate(), _Field(), FRAME)
    assert [one["gate"] for one in notes] == [
        "not typed: the form's action is on evil.example"
    ]


@pytest.mark.parametrize("kind", ["password", "username"])
@pytest.mark.parametrize("why_refused", ["origin", "moved", "unreadable"])
async def test_a_refusal_at_enter_says_cleared_only_when_the_clear_is_confirmed(
    monkeypatch, kind, why_refused
):
    """Every refusal at Enter ignored what the clear returned and said the {kind} was
    cleared. With an unconfirmed clear it says so, and not that it was cleared; with a
    confirmed one it says it was cleared at that moment (the page can put it back)."""
    _focus_world(monkeypatch)
    extra = () if kind == "password" else (kind,)
    for confirmed, said in (
        (True, f"the {kind} was cleared (the page can put it back) and nothing"),
        (False, f"the {kind} could not be confirmed cleared, and nothing"),
    ):
        answer = (
            login_form_action.FormActionUnreadableError()
            if why_refused == "unreadable"
            else "https://evil.example/collect"
            if why_refused == "origin"
            else "https://login.example/go"
        )
        _form_says(monkeypatch, answer, held=why_refused != "moved")
        _clearing(monkeypatch, confirmed)
        with pytest.raises(ToolError) as caught:
            await login_frames.before_enter(_Tab(), _gate(), _Field(), *extra)
        why = str(caught.value)
        assert said in why
        assert (" was cleared" in why) == confirmed
        assert "nothing was submitted" in why


async def test_the_native_clear_is_true_only_for_a_field_that_is_still_in_its_page(
    monkeypatch,
):
    """``clear`` passes on the page's own answer: ``true`` for a connected field that
    reads empty, ``false`` for a detached one (whatever the script did to it); an
    answer that is not a boolean is an unreadable field."""
    _page_answers(monkeypatch, True)
    assert await login_form_action.clear(_Field()) is True
    _page_answers(monkeypatch, False)
    assert await login_form_action.clear(_Field()) is False
    _page_answers(monkeypatch, None)
    with pytest.raises(login_form_action.FormActionUnreadableError):
        await login_form_action.clear(_Field())
    assert "isConnected" in login_form_action._CLEAR_JS
