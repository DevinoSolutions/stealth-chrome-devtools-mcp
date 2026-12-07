"""The Enter key of the sealed login is judged where it lands, hermetically (T-24787).

No browser: a tab that records the commands sent to it, and a watch whose count of
cancelled keys the test scripts. The real-Chrome side (a page that moves the focus
between the last check and the key, or from its own ``keydown`` handler) is
``test_login_enter_target``.
"""

from __future__ import annotations

import asyncio

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    element_focus,
    login_cause,
    login_form,
    login_form_action,
    login_frames,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

SECRET = "Zq7-fake-secret-9"
HOSTS = ["login.example.com"]


class FakeTab:
    """Records the commands sent; the Enter key is the ``keyDown`` with ``\\r``."""

    def __init__(self, fail=None):
        self.sent = []
        self.fail = fail

    async def send(self, command):
        if self.fail is not None:
            raise self.fail
        self.sent.append(next(command))

    def enters(self):
        return sum(
            1
            for event in self.sent
            if event["method"] == "Input.dispatchKeyEvent"
            and event["params"].get("text") == "\r"
        )


class State:
    """What the page-facing steps were asked, in order."""

    def __init__(self, tab):
        self.tab = tab
        self.log = []
        self.cancelled = 0
        self.confirmed = True


@pytest.fixture
def state(monkeypatch):
    tab = FakeTab()
    state = State(tab)

    async def unwatch(field):
        state.log.append(("unwatch", state.tab.enters()))
        return state.cancelled

    async def clear(field):
        state.log.append(("clear", field))
        return state.confirmed

    async def clear_passwords(_tab):
        state.log.append(("passwords",))

    monkeypatch.setattr(login_form_action, "unwatch", unwatch)
    monkeypatch.setattr(login_form_action, "clear", clear)
    monkeypatch.setattr(login_form, "clear_passwords", clear_passwords)
    return state


async def test_an_enter_nobody_cancelled_is_pressed_once_and_the_watch_disposed(state):
    await login_frames.press_enter(state.tab, "field", "password")
    assert state.tab.enters() == 1
    assert state.log == [("unwatch", 1)], "the watch is read after the key, not before"


@pytest.mark.parametrize("kind", ["password", "username"])
async def test_an_enter_the_guard_cancelled_is_a_refusal_that_clears_what_was_typed(
    state, kind
):
    state.cancelled = 1
    with pytest.raises(ToolError) as caught:
        await login_frames.press_enter(state.tab, "field", kind)
    why = str(caught.value)
    assert "Enter was stopped" in why
    assert f"the {kind} was cleared (the page can put it back)" in why
    assert "and nothing was submitted" in why
    assert f"the {kind} field" in why
    assert SECRET not in why
    assert login_cause.of("refused", why) == "form_unreadable"
    assert state.log[0] == ("unwatch", 1)
    assert ("clear", "field") in state.log
    assert (("passwords",) in state.log) is (kind == "password")


async def test_a_clear_that_cannot_be_confirmed_is_not_called_a_clear(state):
    state.cancelled = 2
    state.confirmed = False
    with pytest.raises(ToolError) as caught:
        await login_frames.press_enter(state.tab, "field", "password")
    why = str(caught.value)
    assert "could not be confirmed cleared, and nothing was submitted" in why
    assert "was cleared" not in why


async def test_a_key_that_fails_to_send_still_disposes_the_watch_and_raises_its_error(
    state,
):
    state.tab.fail = RuntimeError("the browser went away")
    state.cancelled = 1  # whatever the watch says, the key's own error is the answer
    with pytest.raises(RuntimeError, match="went away"):
        await login_frames.press_enter(state.tab, "field", "password")
    assert state.log == [("unwatch", 0)]


async def test_a_cancelled_login_still_disposes_the_watch(state):
    async def never(command):
        await asyncio.sleep(30)

    state.tab.send = never
    task = asyncio.ensure_future(login_frames.press_enter(state.tab, "field"))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert state.log == [("unwatch", 0)]


# ------------------------------------------------ the disposal says what it cancelled


@pytest.mark.parametrize(
    ("answer", "count"),
    [(0, 0), (1, 1), (3, 3), (True, 0), ("1", 0), (None, 0), ({"blocked": 1}, 0)],
)
async def test_the_disposal_answers_a_count_and_nothing_else(
    monkeypatch, answer, count
):
    async def ask(_field, script):
        assert script == element_focus.DISARM_JS
        return answer

    monkeypatch.setattr(login_form_action, "_ask", ask)
    assert await login_form_action.unwatch("field") == count


async def test_a_page_that_cannot_answer_cancelled_nothing_that_is_known(monkeypatch):
    """A page that navigated has no watch to read (and an Enter that was cancelled leaves
    the page where it was): the disposal says ``0`` and never raises."""

    async def gone(_field, _script):
        raise login_form_action.FormActionUnreadableError

    monkeypatch.setattr(login_form_action, "_ask", gone)
    assert await login_form_action.unwatch("field") == 0


async def test_only_the_logins_watch_carries_the_enter_guard(monkeypatch):
    """The text tools arm ``ARM_JS``: their Enter goes where the page's own focus
    handling sends it, so their watch listens for input events and nothing else."""
    armed = []

    async def ask(_field, script):
        armed.append(script)
        return True

    monkeypatch.setattr(login_form_action, "_ask", ask)
    await login_form_action.watch("field")
    await login_form_action.watch("field", enter=True)
    assert armed == [element_focus.ARM_JS, element_focus.ARM_ENTER_JS]
    assert "keypress" not in element_focus.ARM_JS
    assert "keypress" in element_focus.ARM_ENTER_JS
    assert "keydown" in element_focus.ARM_ENTER_JS


# --------------------------------------------- the guard is armed after the last check


def _gate():
    return login_frames.Gate(
        HOSTS,
        "work",
        None,
        lambda url, hosts: any(h in url for h in hosts),
        lambda hosts, url: None,
    )


@pytest.fixture
def checked(monkeypatch):
    """``before_enter``'s page-facing steps, scripted: the action read and the focus."""
    seen = {"log": [], "action": f"https://{HOSTS[0]}/login", "focused": True}

    async def focus(_field):
        seen["log"].append("focus")

    async def read_form(_field):
        seen["log"].append("read")
        return seen["action"], seen["focused"]

    async def watch(_field, *, enter=False):
        seen["log"].append(("watch", enter))

    async def clear(_field):
        seen["log"].append("clear")
        return True

    async def clear_passwords(_tab):
        seen["log"].append("passwords")

    monkeypatch.setattr(login_form_action, "focus", focus)
    monkeypatch.setattr(login_form_action, "read_form", read_form)
    monkeypatch.setattr(login_form_action, "watch", watch)
    monkeypatch.setattr(login_form_action, "clear", clear)
    monkeypatch.setattr(login_form, "clear_passwords", clear_passwords)
    return seen


async def test_a_form_that_checks_out_is_followed_by_the_armed_guard(checked):
    await login_frames.before_enter(FakeTab(), _gate(), "field", "password")
    assert checked["log"] == ["focus", "read", ("watch", True)]


@pytest.mark.parametrize("why", ["elsewhere", "moved"])
async def test_a_refusal_before_the_key_arms_nothing(checked, why):
    if why == "elsewhere":
        checked["action"] = "https://other.example.net/collect"
    else:
        checked["focused"] = False
    with pytest.raises(ToolError):
        await login_frames.before_enter(FakeTab(), _gate(), "field", "password")
    assert ("watch", True) not in checked["log"]
    assert "clear" in checked["log"]


async def test_a_guard_that_cannot_be_armed_is_an_unreadable_form(checked, monkeypatch):
    async def watch(_field, *, enter=False):
        raise login_form_action.FormActionUnreadableError

    monkeypatch.setattr(login_form_action, "watch", watch)
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(FakeTab(), _gate(), "field", "username")
    why = str(caught.value)
    assert "could not be read to check where it sends what is typed" in why
    assert "nothing was submitted" in why
    assert login_cause.of("refused", why) == "form_unreadable"
