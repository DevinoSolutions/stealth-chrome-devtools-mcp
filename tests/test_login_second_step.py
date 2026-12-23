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
)
from test_login_outcome import (
    FORM_EMPTY_WITH_ERROR,
    FORM_FILLED,
    HOSTS,
    LOGIN_URL,
    NEW,
    NO_FORM,
    NO_MARKS,
    OLD,
    script,
)

JOBBANK = "https://www.jobbank.gc.ca/login"
SECURITY = "https://www.jobbank.gc.ca/login/loginsecurityanswers"
#: What the page shows: a password-typed input and nothing else (no username, no error).
ANSWER = {**NO_FORM, "password": True}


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
    assert result["next"] == "`stealthy login try jobbank --watch`"
    assert "stealthy login edit" not in result["detail"]  # the unfreeze command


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
    """The same document (the loader did not change) moved to another path."""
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
