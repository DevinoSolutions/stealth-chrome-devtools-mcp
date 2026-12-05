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
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_form,
    login_form_action,
    login_frames,
    page_natives,
)

FRAME = "frame-1"


class _Field:
    """What ``find_field`` hands back for a frame of this process (never inspected)."""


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


def _form_says(monkeypatch, answer):
    seen = []

    async def form_action(field):
        seen.append(field)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(login_form_action, "form_action", form_action)
    return seen


def _clearing(monkeypatch):
    cleared = []

    async def clear_passwords(tab):
        cleared.append(tab)

    monkeypatch.setattr(login_form, "clear_passwords", clear_passwords)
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


async def test_before_enter_asks_the_same_field_and_leaves_an_allowed_form_alone(
    monkeypatch,
):
    seen = _form_says(monkeypatch, "https://login.example/go")
    cleared = _clearing(monkeypatch)
    field = _Field()
    assert await login_frames.before_enter(_Tab(), _gate(), field) == ""
    assert seen == [field]
    assert cleared == []


async def test_before_enter_refuses_and_clears_when_the_form_now_sends_elsewhere(
    monkeypatch,
):
    _form_says(monkeypatch, "https://evil.example/collect")
    cleared = _clearing(monkeypatch)
    why = await login_frames.before_enter(_Tab(), _gate(), _Field())
    assert "the password was cleared and nothing was submitted" in why
    assert "the form's action is on evil.example" in why
    assert login_cause.of("needs_user", why) == "host_not_allowed"
    assert len(cleared) == 1


async def test_before_enter_refuses_and_clears_an_action_it_cannot_read(monkeypatch):
    _form_says(monkeypatch, login_form_action.FormActionUnreadableError())
    cleared = _clearing(monkeypatch)
    why = await login_frames.before_enter(_Tab(), _gate(), _Field())
    assert "the password was cleared and nothing was submitted" in why
    assert login_cause.of("needs_user", why) == "form_unreadable"
    assert len(cleared) == 1
