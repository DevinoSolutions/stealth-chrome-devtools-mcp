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

    def __init__(self, fail=None, fail_after=0):
        self.sent = []
        self.fail = fail
        self.fail_after = fail_after  # sends that succeed before ``fail`` is raised

    async def send(self, command):
        if self.fail is not None and len(self.sent) >= self.fail_after:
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
    assert "the login cancelled its Enter" in why
    assert f"the {kind} was cleared (the page can put it back)" in why
    # a cancelled key or submit is all this knows of: no claim about the rest
    assert "nothing was submitted" not in why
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
    assert "the password could not be confirmed cleared" in why
    assert "was cleared" not in why
    assert "nothing was submitted" not in why


async def test_a_key_that_fails_to_send_still_disposes_the_watch_and_raises_its_error(
    state,
):
    state.tab.fail = RuntimeError("the browser went away")
    with pytest.raises(RuntimeError, match="went away"):
        await login_frames.press_enter(state.tab, "field", "password")
    assert state.log == [("unwatch", 0)], "nothing cancelled: nothing to clear"


@pytest.mark.parametrize("kind", ["password", "username"])
async def test_a_keyup_that_fails_after_a_cancelled_keydown_still_clears_the_text(
    state, kind
):
    """LOW-2 (round 1): the guard cancelled the keyDown, then the keyUp send raised.
    The count is read and the text cleared in the ``finally`` path, THEN the key's own
    error is the answer: what was typed is never left in the field because the second
    half of the key failed."""
    state.tab.fail = RuntimeError("the browser went away")
    state.tab.fail_after = 1  # the keyDown went out, the keyUp did not
    state.cancelled = 1
    with pytest.raises(RuntimeError, match="went away"):
        await login_frames.press_enter(state.tab, "field", kind)
    assert state.tab.enters() == 1
    assert state.log[0] == ("unwatch", 1), "the count is read after the keyDown"
    assert ("clear", "field") in state.log
    assert (("passwords",) in state.log) is (kind == "password")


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
    handling sends it, so their watch listens for input events and nothing else. The
    login's guard is added to the SAME watch (one to arm, one to dispose)."""
    armed = []

    async def ask(_field, script):
        armed.append(script)
        return True

    monkeypatch.setattr(login_form_action, "_ask", ask)
    await login_form_action.watch("field")
    await login_form_action.watch("field", enter=True, action="https://a.example/x")
    guarded = login_form_action.enter_script("https://a.example/x")
    assert armed == [element_focus.ARM_JS, guarded]
    for word in ("keypress", "keydown", "submit"):
        assert word not in element_focus.ARM_JS
        assert word in guarded
    # the same watch: same key, same disposal, nothing second
    assert element_focus.WATCH_KEY in guarded
    assert guarded.count("Symbol.for") == element_focus.ARM_JS.count("Symbol.for")
    assert "__GUARD__" not in guarded
    assert "__CHECKED__" not in guarded


@pytest.mark.parametrize(
    "action",
    [None, 'https://login.example.com/in?a=1&b="2"', "https://x/" + chr(0x2028) + "y"],
)
def test_the_checked_destination_reaches_the_guard_as_a_json_literal(action):
    """Embedded with ``json.dumps``: a quote or a line separator in the URL cannot end
    the literal, and ``None`` is ``null`` (a field in no form)."""
    import json

    script = login_form_action.enter_script(action)
    assert f"const checked = originOf({json.dumps(action)});" in script


@pytest.mark.parametrize("nothing_submitted", [True, False])
@pytest.mark.parametrize("cleared", [True, False])
def test_the_sentence_for_what_a_refusal_did_only_claims_what_is_known(
    cleared, nothing_submitted
):
    did = login_frames._did(
        "password", cleared, typed=False, nothing_submitted=nothing_submitted
    )
    assert ("was cleared" in did) is cleared
    assert ("could not be confirmed cleared" in did) is (not cleared)
    assert ("nothing was submitted" in did) is nothing_submitted
    assert not did.endswith(",") and ",," not in did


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

    async def watch(_field, *, enter=False, action=None):
        seen["log"].append(("watch", enter, action))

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
    assert checked["log"] == [
        "focus",
        "read",
        ("watch", True, f"https://{HOSTS[0]}/login"),
    ], "armed for the destination just read"


@pytest.mark.parametrize("why", ["elsewhere", "moved"])
async def test_a_refusal_before_the_key_arms_nothing(checked, why):
    if why == "elsewhere":
        checked["action"] = "https://other.example.net/collect"
    else:
        checked["focused"] = False
    with pytest.raises(ToolError):
        await login_frames.before_enter(FakeTab(), _gate(), "field", "password")
    assert not any(isinstance(x, tuple) and x[0] == "watch" for x in checked["log"])
    assert "clear" in checked["log"]


async def test_a_guard_that_cannot_be_armed_is_an_unreadable_form(checked, monkeypatch):
    async def watch(_field, *, enter=False, action=None):
        raise login_form_action.FormActionUnreadableError

    monkeypatch.setattr(login_form_action, "watch", watch)
    with pytest.raises(ToolError) as caught:
        await login_frames.before_enter(FakeTab(), _gate(), "field", "username")
    why = str(caught.value)
    assert "could not be read to check where it sends what is typed" in why
    assert "nothing was submitted" in why
    assert login_cause.of("refused", why) == "form_unreadable"


# --------------------------------------- arming and disposal are one owned scope


async def test_a_login_cancelled_while_the_guard_is_being_armed_disposes_it(
    checked, monkeypatch
):
    """LOW-1 (round 1): the arm script may already have run in the page when the
    login is cancelled around it, so the cancelled arm disposes what it armed instead
    of leaving a guard to swallow a later Enter."""
    unwatched = []

    async def unwatch(field):
        unwatched.append(field)
        return 0

    async def watch(_field, *, enter=False, action=None):
        checked["log"].append(("watch", enter, action))
        await asyncio.sleep(30)

    monkeypatch.setattr(login_form_action, "watch", watch)
    monkeypatch.setattr(login_form_action, "unwatch", unwatch)
    task = asyncio.ensure_future(
        login_frames.before_enter(FakeTab(), _gate(), "field", "password")
    )
    await asyncio.sleep(0.01)
    assert ("watch", True, f"https://{HOSTS[0]}/login") in checked["log"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert unwatched == ["field"]


async def test_a_guard_that_fails_to_arm_is_disposed_before_the_refusal(
    checked, monkeypatch
):
    unwatched = []

    async def unwatch(field):
        unwatched.append(field)
        return 0

    async def watch(_field, *, enter=False, action=None):
        raise login_form_action.FormActionUnreadableError

    monkeypatch.setattr(login_form_action, "watch", watch)
    monkeypatch.setattr(login_form_action, "unwatch", unwatch)
    with pytest.raises(ToolError):
        await login_frames.before_enter(FakeTab(), _gate(), "field", "password")
    assert unwatched == ["field"]


async def test_a_guard_that_armed_is_left_for_press_enter_to_dispose(
    checked, monkeypatch
):
    unwatched = []

    async def unwatch(field):
        unwatched.append(field)
        return 0

    monkeypatch.setattr(login_form_action, "unwatch", unwatch)
    await login_frames.before_enter(FakeTab(), _gate(), "field", "password")
    assert unwatched == [], "a good arm stays armed until the key has been sent"
