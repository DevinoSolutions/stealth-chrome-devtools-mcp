"""A form action that cannot be read is refused, never read as "no form" (T-24770).

``form_action`` answers ``None`` only when the page says the field is in no form. A
script that threw, a frame with no world, a field that is gone and an answer that is
not a URL string all raise ``FormActionUnreadableError``, and the gate before typing turns
that into a refusal. Hermetic: the page's answer is faked at the one place it enters.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    login_form,
    login_form_action,
    login_frames,
)

FRAME = "frame-1"


def _answering(value, *, thrown=False):
    async def evaluate(tab, frame_id, expression, *, by_value):
        assert by_value
        if thrown:
            return None
        return SimpleNamespace(value=value)

    return evaluate


@pytest.mark.parametrize(
    "answer",
    [
        None,  # no field at all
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
    monkeypatch.setattr(login_form, "_evaluate", _answering(answer))
    with pytest.raises(login_form_action.FormActionUnreadableError):
        await login_form_action.form_action(None, "password", FRAME)


async def test_a_script_that_threw_or_a_frame_without_a_world_is_unreadable(
    monkeypatch,
):
    monkeypatch.setattr(login_form, "_evaluate", _answering(None, thrown=True))
    with pytest.raises(login_form_action.FormActionUnreadableError):
        await login_form_action.form_action(None, "password", FRAME)


async def test_only_the_pages_own_no_form_answer_is_none(monkeypatch):
    monkeypatch.setattr(login_form, "_evaluate", _answering({"form": False}))
    assert await login_form_action.form_action(None, "password", FRAME) is None
    monkeypatch.setattr(
        login_form, "_evaluate", _answering({"action": "https://login.example/go"})
    )
    assert (
        await login_form_action.form_action(None, "password", FRAME)
        == "https://login.example/go"
    )


async def test_an_unknown_kind_is_still_refused():
    with pytest.raises(ValueError, match="kind must be one of"):
        await login_form_action.form_action(None, "pin", FRAME)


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


async def test_the_gate_before_typing_refuses_an_unreadable_action(monkeypatch):
    async def unreadable(*_args):
        raise login_form_action.FormActionUnreadableError

    monkeypatch.setattr(login_form_action, "form_action", unreadable)
    why = await login_frames.type_gate(_Tab(), _gate(), "password", FRAME)
    assert why.startswith(": the form's action could not be read")


async def test_the_gate_passes_a_form_in_no_form_and_an_allowed_action(monkeypatch):
    for action in (None, "https://login.example/go"):

        async def readable(*_args, action=action):
            return action

        monkeypatch.setattr(login_form_action, "form_action", readable)
        assert await login_frames.type_gate(_Tab(), _gate(), "password", FRAME) == ""


async def test_the_gate_still_refuses_an_action_on_another_host(monkeypatch):
    async def elsewhere(*_args):
        return "https://evil.example/collect"

    monkeypatch.setattr(login_form_action, "form_action", elsewhere)
    why = await login_frames.type_gate(_Tab(), _gate(), "password", FRAME)
    assert "the form's action is on evil.example" in why
