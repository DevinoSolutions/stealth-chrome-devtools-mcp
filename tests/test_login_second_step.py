"""A step that comes AFTER an accepted password is not a rejection (jobbank, 2026-12-23).

The site took the password and went to ``/login/loginsecurityanswers``, a page whose one
input is password-TYPED (a security answer). ``login_flow._outcome`` read "a password
field is showing in a new document" as "the login form came back", returned ``rejected``
and froze a login whose password was right.

No browser: the page is a script of readings, as in ``test_login_outcome.py``.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_flow,
    login_form,
    login_freeze,
    login_step,
)
from test_login_outcome import (
    FORM_EMPTY,
    FORM_EMPTY_WITH_ERROR,
    FORM_FILLED,
    HOSTS,
    LOGIN_URL,
    NEW,
    NO_FORM,
    NO_MARKS,
    OLD,
    SESSION,
    script,
)

JOBBANK = "https://www.jobbank.gc.ca/login"
SECURITY = "https://www.jobbank.gc.ca/login/loginsecurityanswers"
#: What the page shows: a password-typed input and nothing else (no username, no error).
ANSWER = {**NO_FORM, "password": True}
#: The whole sign-in form again: a username field AND a password field, no error flag.
FORM_AGAIN = {**NO_FORM, "username": True, "password": True}
HOME = "https://www.jobbank.gc.ca/home"


@pytest.fixture(autouse=True)
def _no_frames(monkeypatch):
    async def count(_tab):
        return 0

    monkeypatch.setattr(login_form, "frame_count", count)


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(login_flow, "POLL_S", 0.0)
    monkeypatch.setattr(login_flow, "OUTCOME_WAIT_S", 0.5)
    monkeypatch.setattr(login_flow, "_REJECT_SETTLE_S", 0.0)


async def outcome(typed_at=JOBBANK, hosts=("www.jobbank.gc.ca",), error=False):
    """``_outcome`` for a password typed at ``typed_at``."""
    baseline = login_flow._Baseline(
        [typed_at], NO_MARKS, typed_at, error, None, typed_at
    )
    return await login_flow._outcome(None, list(hosts), OLD, baseline)


async def test_a_password_input_on_another_page_is_a_second_step_not_a_rejection(
    monkeypatch,
):
    script(monkeypatch, [(ANSWER, SECURITY, NEW)])
    outcome_, detail = await outcome()
    assert outcome_ == "needs_user", detail
    assert login_cause.of(outcome_, detail) == "second_step"


async def test_the_second_step_names_what_to_do_and_freezes_nothing(monkeypatch):
    script(monkeypatch, [(ANSWER, SECURITY, NEW)])
    result = {"outcome": "needs_user", "detail": (await outcome())[1]}
    login_cause.attach(result, "jobbank")
    assert result["cause"] == "second_step"
    # never a command that submits the password again (H1c)
    assert result["next"] == "`stealthy login why jobbank`"
    assert "stealthy login edit" not in result["detail"]  # the unfreeze command
    assert "try" not in result["next"]
    assert "may have taken" in login_cause.CAUSES["second_step"]
    assert " took " not in login_cause.CAUSES["second_step"]


async def test_the_same_page_with_its_form_back_is_still_a_rejection(monkeypatch):
    script(monkeypatch, [(FORM_FILLED, JOBBANK, NEW)])
    assert (await outcome())[0] == "rejected"


async def test_the_same_path_with_a_new_query_is_still_a_rejection(monkeypatch):
    script(monkeypatch, [(FORM_FILLED, JOBBANK + "?error=1", NEW)])
    assert (await outcome())[0] == "rejected"


async def test_another_page_that_shows_an_error_is_still_a_rejection(monkeypatch):
    """A site that answers a wrong password with ``/login/failed`` and says so."""
    script(monkeypatch, [(FORM_EMPTY_WITH_ERROR, JOBBANK + "/failed", NEW)])
    assert (await outcome())[0] == "rejected"


async def test_a_single_page_app_that_moves_to_a_second_step_is_not_a_rejection(
    monkeypatch,
):
    """The same document (the loader did not change) moved to another path, and stayed
    there for the settle."""
    monkeypatch.setattr(login_step, "SAME_DOCUMENT_SETTLE_S", 0.0)
    script(monkeypatch, [(ANSWER, SECURITY, OLD)])
    outcome_, detail = await outcome()
    assert outcome_ == "needs_user"
    assert login_cause.of(outcome_, detail) == "second_step"


async def test_a_second_step_page_seen_for_one_poll_is_not_a_verdict(monkeypatch):
    script(
        monkeypatch,
        [(ANSWER, SECURITY, NEW), (NO_FORM, "https://www.jobbank.gc.ca/home", NEW)],
        marks=frozenset({("sid", "www.jobbank.gc.ca", "/", "0123456789abcdef")}),
    )
    assert (await outcome())[0] == "logged_in"


async def test_the_older_default_still_reads_the_login_url_as_where_it_was_typed(
    monkeypatch,
):
    """A baseline built without the typed address (the form's own page stands for it)."""
    script(monkeypatch, [(FORM_FILLED, LOGIN_URL, NEW)])
    baseline = login_flow._Baseline([LOGIN_URL], NO_MARKS, LOGIN_URL, False)
    result = await login_flow._outcome(None, HOSTS, OLD, baseline)
    assert result[0] == "rejected"


async def test_a_second_step_freezes_nothing_and_a_rejection_freezes_the_login(
    monkeypatch,
):
    """The freeze is made by ``_answer`` and only for ``rejected``: a security question
    after a right password must leave the login alone, the same form back must not."""
    frozen = []
    monkeypatch.setattr(
        login_freeze, "freeze", lambda label: frozen.append(label) or True
    )
    script(monkeypatch, [(ANSWER, SECURITY, NEW)])
    outcome_, detail = await outcome()
    answer = login_flow._answer("jobbank", outcome_, detail, 0)
    assert answer["outcome"] == "needs_user"
    assert frozen == []
    script(monkeypatch, [(FORM_FILLED, JOBBANK, NEW)])
    outcome_, detail = await outcome()
    answer = login_flow._answer("jobbank", outcome_, detail, 0)
    assert answer["outcome"] == "rejected"
    assert frozen == ["jobbank"]


# ------------------------------------------- H1: the full form back is a rejection

KEYCLOAK = "https://sso.x.test/realms/r/protocol/openid-connect/auth"


@pytest.mark.parametrize(
    ("typed_at", "url", "hosts"),
    [
        (JOBBANK, "https://www.jobbank.gc.ca/sessions", ("www.jobbank.gc.ca",)),
        ("https://www.jobbank.gc.ca/", JOBBANK + "?failed=1", ("www.jobbank.gc.ca",)),
        (JOBBANK, JOBBANK + ";jsessionid=AB12", ("www.jobbank.gc.ca",)),
        ("https://x.test/login", "https://www.x.test/login", ("x.test", "www.x.test")),
        (
            KEYCLOAK,
            "https://sso.x.test/realms/r/login-actions/authenticate",
            ("sso.x.test",),
        ),
    ],
)
async def test_the_full_sign_in_form_back_on_any_route_is_a_rejection(
    monkeypatch, typed_at, url, hosts
):
    """A page with a username AND a password field is the sign-in form, whatever its
    path: a site that re-renders it from another route is saying "no"."""
    script(monkeypatch, [(FORM_AGAIN, url, NEW)])
    outcome_, detail = await outcome(typed_at, hosts)
    assert outcome_ == "rejected", detail


async def test_the_full_form_back_is_a_rejection_even_when_an_error_was_showing_before(
    monkeypatch,
):
    """A cookie banner with ``role=alert`` was visible before Enter, so no error is NEW:
    the form back on another route must not be read as a step because of that."""
    script(monkeypatch, [({**FORM_AGAIN, "error": True}, SECURITY, NEW)])
    outcome_, detail = await outcome(error=True)
    assert outcome_ == "rejected", detail


@pytest.mark.parametrize(
    ("typed_at", "url", "hosts"),
    [
        (JOBBANK, JOBBANK + ";jsessionid=AB12", ("www.jobbank.gc.ca",)),
        ("https://x.test/login", "https://www.x.test/login", ("x.test", "www.x.test")),
    ],
)
async def test_a_password_input_on_the_same_place_is_not_a_step_whatever_the_spelling(
    monkeypatch, typed_at, url, hosts
):
    """``;params`` on the path and a ``www.`` on the host are not another page."""
    script(monkeypatch, [(FORM_EMPTY, url, NEW)])
    outcome_, detail = await outcome(typed_at, hosts)
    assert outcome_ == "rejected", detail


# ------------------------------------------- L8: a path change in flight is waited for


async def test_a_single_page_app_that_changes_path_while_its_request_is_in_flight_is_waited_for(
    monkeypatch,
):
    """The password box still shows and the path moved for four polls, then the session
    came: that is a sign-in, not a second step after ~2 s."""
    monkeypatch.setattr(login_step, "SAME_DOCUMENT_SETTLE_S", 5.0)
    moved = (ANSWER, SECURITY, OLD)
    script(
        monkeypatch,
        [moved, moved, moved, moved, (NO_FORM, HOME, NEW)],
        marks=SESSION,
    )
    outcome_, detail = await outcome()
    assert outcome_ == "logged_in", detail


async def test_a_path_change_in_a_new_document_needs_no_longer_settle(monkeypatch):
    monkeypatch.setattr(login_step, "SAME_DOCUMENT_SETTLE_S", 5.0)
    script(monkeypatch, [(ANSWER, SECURITY, NEW)])
    outcome_, detail = await outcome()
    assert outcome_ == "needs_user"
    assert login_cause.of(outcome_, detail) == "second_step"


async def test_a_path_change_that_stays_in_the_same_document_is_a_step_after_the_settle(
    monkeypatch,
):
    monkeypatch.setattr(login_step, "SAME_DOCUMENT_SETTLE_S", 0.2)
    monkeypatch.setattr(login_flow, "OUTCOME_WAIT_S", 3.0)
    monkeypatch.setattr(login_flow, "POLL_S", 0.05)
    script(monkeypatch, [(ANSWER, SECURITY, OLD)])
    outcome_, detail = await outcome()
    assert login_cause.of(outcome_, detail) == "second_step", detail


# ------------------------------------------- H1b: a step is not offered twice


@pytest.fixture
def clock(monkeypatch):
    """A clock the cooldown reads, set by the test; a clean cooldown before and after."""
    now = [1000.0]
    monkeypatch.setattr(login_step, "clock", lambda: now[0])
    login_step.forget_all()
    yield now
    login_step.forget_all()


def test_a_second_step_holds_the_label_for_fifteen_minutes(clock):
    assert login_step.cooling("jobbank") is None
    login_step.note("jobbank", "needs_user", login_step.SECOND_STEP)
    held = login_step.cooling("jobbank")
    assert held is not None
    assert login_cause.of("needs_user", held) == "second_step"
    assert "15 minutes" in held
    assert login_step.cooling("other") is None  # per label
    clock[0] += 14 * 60
    assert login_step.cooling("jobbank") is not None
    clock[0] += 61
    assert login_step.cooling("jobbank") is None


def test_the_detail_says_when_the_label_may_be_tried_again(clock):
    login_step.note("jobbank", "needs_user", login_step.SECOND_STEP)
    clock[0] += 5 * 60
    assert "10 minutes" in (login_step.cooling("jobbank") or "")


@pytest.mark.parametrize("outcome_", ["logged_in", "already_logged_in"])
def test_a_sign_in_ends_the_hold(clock, outcome_):
    login_step.note("jobbank", "needs_user", login_step.SECOND_STEP)
    login_step.note("jobbank", outcome_, "signed in")
    assert login_step.cooling("jobbank") is None


@pytest.mark.parametrize("outcome_", ["needs_user", "rejected", "needs_totp"])
def test_another_answer_neither_starts_nor_ends_the_hold(clock, outcome_):
    login_step.note("jobbank", outcome_, "something else")
    assert login_step.cooling("jobbank") is None
    login_step.note("jobbank", "needs_user", login_step.SECOND_STEP)
    login_step.note("jobbank", outcome_, "something else")
    assert login_step.cooling("jobbank") is not None


def test_the_hold_answer_does_not_renew_itself(clock):
    login_step.note("jobbank", "needs_user", login_step.SECOND_STEP)
    clock[0] += 10 * 60
    held = login_step.cooling("jobbank")
    login_step.note("jobbank", "needs_user", held)
    clock[0] += 6 * 60
    assert login_step.cooling("jobbank") is None


class _Sealed:
    """``login_flow.sealed`` whose work is never run: it answers from a list."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    async def __call__(self, _manager, _instance, _work):
        self.calls += 1
        return self.answers.pop(0), 0, True


@pytest.fixture
def stored(monkeypatch):
    entry = {"kind": "password", "site": "jobbank.gc.ca", "username": "u"}
    monkeypatch.setattr(login_flow.vault_store, "entry", lambda _label: dict(entry))
    return entry


async def test_a_label_held_for_a_second_step_is_not_loaded_or_typed_again(
    clock, stored, monkeypatch
):
    step = ("needs_user", login_step.SECOND_STEP)
    sealed = _Sealed(step, ("logged_in", "signed in"))
    monkeypatch.setattr(login_flow, "sealed", sealed)
    first = await login_flow._run(None, "i", "jobbank", "test")
    assert first["outcome"] == "needs_user"
    second = await login_flow._run(None, "i", "jobbank", "test")
    assert sealed.calls == 1  # no tab, no page, no key
    assert second["outcome"] == "needs_user"
    login_cause.attach(second, "jobbank")
    assert second["cause"] == "second_step"
    assert second["next"] == "`stealthy login why jobbank`"
    clock[0] += 16 * 60
    third = await login_flow._run(None, "i", "jobbank", "test")
    assert sealed.calls == 2
    assert third["outcome"] == "logged_in"
    assert login_step.cooling("jobbank") is None


async def test_a_second_step_writes_nothing_to_the_vault_entry(
    clock, stored, monkeypatch
):
    frozen = []
    monkeypatch.setattr(login_freeze, "freeze", lambda label: frozen.append(label))
    monkeypatch.setattr(
        login_flow, "sealed", _Sealed(("needs_user", login_step.SECOND_STEP))
    )
    before = dict(stored)
    await login_flow._run(None, "i", "jobbank", "test")
    assert frozen == [] and stored == before
