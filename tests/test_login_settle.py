"""A sign-in page that settled empty is loaded again early (T-22231): the signal itself
(``login_settle.empty``) and the wait that honours it (``login_flow._wait_for``)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from stealth_chrome_devtools_mcp.embedded import login_flow, login_settle, login_trace


class FakeTab:
    """A tab whose frame tree has ``frames`` child frames."""

    def __init__(self, frames):
        self.frames = frames
        self.asked = 0

    async def send(self, _command):
        self.asked += 1
        return SimpleNamespace(child_frames=self.frames)


def aged(monkeypatch, ms):
    monkeypatch.setattr(login_trace, "since_load", lambda: (ms, 3))


async def test_a_document_older_than_the_settle_with_no_frame_is_settled(monkeypatch):
    aged(monkeypatch, int(login_settle.SETTLE_S * 1000) + 1)
    assert await login_settle.empty(FakeTab([])) is True
    assert await login_settle.empty(FakeTab(None)) is True


async def test_a_young_document_is_not_settled_and_costs_no_frame_read(monkeypatch):
    aged(monkeypatch, int(login_settle.SETTLE_S * 1000) - 1)
    tab = FakeTab([])
    assert await login_settle.empty(tab) is False
    assert tab.asked == 0


async def test_a_page_with_a_frame_is_never_settled_it_gets_the_whole_wait(monkeypatch):
    """The commonest 'no input on the top document' case is the form in an iframe
    that is still loading: it must not be reloaded out from under itself."""
    aged(monkeypatch, 60_000)
    assert await login_settle.empty(FakeTab([object()])) is False


async def test_outside_a_login_nothing_is_settled():
    assert login_trace.since_load() is None
    assert await login_settle.empty(FakeTab([])) is False


def test_the_trace_says_why_the_page_was_loaded_again_early():
    text = login_settle.said(3.2)
    assert "3200 ms" in text and "no form and no frame" in text


@pytest.fixture
def quick_reads(monkeypatch):
    async def probe(_tab):
        return {"username": False, "password": False, "otp": False}

    async def main(_tab):
        return "https://a.example/", "L1"

    monkeypatch.setattr(login_flow.login_form, "probe", probe)
    monkeypatch.setattr(login_flow, "_main", main)
    monkeypatch.setattr(login_flow, "POLL_S", 0.0)


async def test_the_wait_ends_when_the_early_signal_says_settled(quick_reads):
    asked = []

    async def early(_tab):
        asked.append(1)
        return len(asked) >= 3

    state, url = await login_flow._wait_for(
        None, 60.0, login_flow._has_form, early=early
    )
    assert len(asked) == 3 and url == "https://a.example/"
    assert not login_flow._has_form(state, url)


async def test_a_form_that_shows_up_still_wins_over_the_early_signal(
    quick_reads, monkeypatch
):
    seen = iter([False, False, True])

    async def probe(_tab):
        return {"username": next(seen), "password": False, "otp": False}

    monkeypatch.setattr(login_flow.login_form, "probe", probe)

    async def never(_tab):
        return False

    state, _url = await login_flow._wait_for(
        None, 60.0, login_flow._has_form, early=never
    )
    assert state["username"] is True


async def test_without_an_early_signal_the_wait_runs_to_its_end(quick_reads):
    state, _url = await login_flow._wait_for(None, 0.05, login_flow._has_form)
    assert not login_flow._has_form(state, _url)


# ------------------------------------------- a username is not submitted alone too early

NOTHING = {"username": True, "password": False, "otp": False}
DRAWN = {"username": True, "password": True, "otp": False}


def _wait_that_sees(later, asked):
    async def wait_for(_tab, seconds, ready, hosts):
        asked.append((seconds, ready(later, ""), hosts))
        return later, "https://a.example/"

    return wait_for


async def test_a_young_page_with_only_a_username_is_waited_on_for_a_password(
    monkeypatch,
):
    """A one-form page still drawing its password field and an identifier-first page
    look the same until the document has settled: Enter on the first posts the
    username alone. The wait is on the condition (the field), bounded by the settle."""
    aged(monkeypatch, 500)
    asked, said = [], []
    state = await login_settle.late_password(
        None, NOTHING, ["a.example"], _wait_that_sees(DRAWN, asked), said.append
    )
    assert state == DRAWN
    assert asked == [(pytest.approx(login_settle.SETTLE_S - 0.5), True, ["a.example"])]
    assert said and "password" in said[0]


async def test_a_young_page_that_draws_no_password_keeps_its_first_reading(monkeypatch):
    aged(monkeypatch, 500)
    state = await login_settle.late_password(
        None, NOTHING, [], _wait_that_sees(NOTHING, []), lambda _step: None
    )
    assert state is NOTHING


@pytest.mark.parametrize("shown", [DRAWN, {**NOTHING, "password": False, "otp": True}])
async def test_a_page_that_already_shows_its_next_field_is_not_waited_on(
    monkeypatch, shown
):
    aged(monkeypatch, 100)
    asked = []
    state = await login_settle.late_password(
        None, shown, [], _wait_that_sees(NOTHING, asked), lambda _step: None
    )
    assert state is shown
    assert asked == []


async def test_a_settled_page_is_not_waited_on(monkeypatch):
    aged(monkeypatch, int(login_settle.SETTLE_S * 1000))
    asked = []
    state = await login_settle.late_password(
        None, NOTHING, [], _wait_that_sees(DRAWN, asked), lambda _step: None
    )
    assert state is NOTHING
    assert asked == []


async def test_outside_a_login_nothing_is_waited_on():
    asked = []
    state = await login_settle.late_password(
        None, NOTHING, [], _wait_that_sees(DRAWN, asked), lambda _step: None
    )
    assert state is NOTHING
    assert asked == []
