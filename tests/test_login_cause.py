"""Every login outcome has one named cause and one fix (T-22231).

The sentences below are the ones ``login_flow`` / ``login_frames`` really produce (copied
from their ``return`` and ``raise`` sites), so a reworded sentence that no rule matches
fails here as ``other`` instead of reaching a person as an answer with no next step.
"""

from __future__ import annotations

import json

import pytest

from stealth_chrome_devtools_mcp import cli_login_why
from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_provider_account,
    login_providers,
    login_trace,
    vault_store,
)

# (outcome, detail the flow says, the cause it must have)
SENTENCES = [
    (
        "logged_in",
        "signed in (a session cookie, and the site's home page offers no sign-in)",
        "signed_in",
    ),
    (
        "already_logged_in",
        "the login page sent the browser on without a form",
        "signed_in",
    ),
    (
        "use_provider",
        "the provider account is signed in; use the site's own button",
        "signed_in",
    ),
    (
        "rejected",
        "the login form came back after the attempt; this login is now frozen",
        "password_rejected",
    ),
    ("needs_totp", "a one-time code is being asked for", "code_needed"),
    ("timed_out", "the login did not finish within 120 s", "timed_out"),
    ("locked", "the vault is locked", "vault_locked"),
    (
        "refused",
        "there is no stored login named 'x'; `stealthy login list` shows the stored ones",
        "unknown_login",
    ),
    (
        "refused",
        "this login was rejected earlier and is frozen so it is not retried into an account lockout; a person must run `stealthy login edit x`",
        "frozen",
    ),
    (
        "refused",
        "the page is not on a host this login may be used on; nothing was typed: the form's action is on evil.example",
        "host_not_allowed",
    ),
    (
        "needs_user",
        "the sign-in form is in a frame on secure.example, which this login does not allow, so nothing was typed",
        "host_not_allowed",
    ),
    (
        "needs_user",
        "the login page could not be loaded (net::ERR_NAME_NOT_RESOLVED)",
        "page_unreachable",
    ),
    (
        "needs_user",
        "no sign-in form was found on shop.example (the home page showed 3 controls)",
        "no_form",
    ),
    (
        "needs_user",
        "no username or password field was found on the page (looked at: the page)",
        "no_form",
    ),
    (
        "needs_user",
        "the username field did not take all of the typed text",
        "typing_failed",
    ),
    ("needs_user", "the password field did not take the typed text", "typing_failed"),
    (
        "refused",
        "the password field went away before it could be typed into",
        "typing_failed",
    ),
    (
        "needs_user",
        "the page did not ask for a password after the username",
        "no_password_step",
    ),
    ("needs_user", "the page went back to its first step", "not_confirmed"),
    (
        "needs_user",
        "the page gave no clear answer within the time limit",
        "not_confirmed",
    ),
    (
        "needs_user",
        "the page changed after the password but gave no sign of a session",
        "not_confirmed",
    ),
    (
        "needs_user",
        "a cookie was set, but the site's home page still offers to sign in; look at it",
        "not_confirmed",
    ),
    (
        "needs_user",
        "the page left the login's hosts, but the site's home page never settled to show a signed-in page; look at it",
        "not_confirmed",
    ),
    (
        "refused",
        "the browser's command line could not be read, so it cannot be shown free of proxy overrides",
        "browser_not_ready",
    ),
    ("refused", "a DevTools inspector is open in this browser", "browser_not_ready"),
]


@pytest.mark.parametrize(("outcome", "detail", "cause"), SENTENCES)
def test_each_sentence_the_flow_says_has_its_cause(outcome, detail, cause):
    assert login_cause.of(outcome, detail) == cause


@pytest.mark.parametrize(("outcome", "detail", "cause"), SENTENCES)
def test_every_answer_but_a_sign_in_ends_with_a_command(outcome, detail, cause):
    result = {"outcome": outcome, "detail": detail}
    login_cause.attach(result, "shop")
    assert result["cause"] == cause
    if cause == "signed_in":
        assert result["next"] == ""
        assert result["detail"] == detail  # unchanged
        return
    assert result["next"].startswith("`stealthy ")
    assert "`stealthy " in result["detail"]


def test_a_command_the_detail_already_names_is_kept_not_replaced():
    token = login_trace.start("shop")
    try:
        own = login_cause.command(
            "stealthy login edit shop --host b.example --host a.example"
        )
        detail = (
            f"the form is in a frame on a.example; a person can allow it with {own}"
        )
        result = {"outcome": "needs_user", "detail": detail}
        login_cause.attach(result, "shop")
    finally:
        login_trace.end(token)
    assert result["detail"] == detail
    assert (
        result["next"] == "`stealthy login edit shop --host b.example --host a.example`"
    )


def test_a_form_covered_by_a_dialog_is_its_own_cause_with_the_watch_command():
    result = {
        "outcome": "needs_user",
        "detail": "a dialog is open over the page and covers its login form: close it "
        "(a cookie or consent banner?), then run the login again (looked at: ...)",
    }
    login_cause.attach(result, "shop")
    assert result["cause"] == "covered_by_dialog"
    assert result["next"] == "`stealthy login try shop --watch`"


def test_a_form_that_could_not_be_read_is_its_own_cause_not_a_wrong_host():
    """T-24770: an unreadable form action was filed under ``host_not_allowed`` because
    the refusal began with the sentence about hosts. It has its own cause and the
    watch command, whether it happened before typing or before Enter."""
    for did in (
        "nothing was typed",
        "the password was cleared (the page can put it back) and nothing was submitted",
    ):
        sentence = (
            "the sign-in form could not be read to check where it sends what is typed, "
            f"so {did}; try again, or watch it"
        )
        result = {"outcome": "needs_user", "detail": sentence}
        login_cause.attach(result, "shop")
        assert result["cause"] == "form_unreadable"
        assert result["next"] == "`stealthy login try shop --watch`"
    moved = (
        "the sign-in form could not be read to check where it sends what is typed: the "
        "page moved the focus off the username field, so the username was cleared and "
        "nothing was submitted; try again, or watch it"
    )
    result = {"outcome": "needs_user", "detail": moved}
    login_cause.attach(result, "shop")
    assert result["cause"] == "form_unreadable"
    old = "the page is not on a host this login may be used on; nothing was typed"
    assert login_cause.of("needs_user", old) == "host_not_allowed"


def test_a_sentence_no_rule_matches_is_other_and_still_names_a_command():
    result = {"outcome": "needs_user", "detail": "something new happened"}
    login_cause.attach(result, "shop")
    assert result["cause"] == "other"
    assert "`stealthy login why shop`" in result["detail"]


#: Causes whose fix is a person's own action at the provider, not a ``stealthy`` command.
HAND_FIXES = {"provider_signed_out", "provider_account_missing", "provider_reauth"}


def test_every_cause_the_rules_can_give_is_named_and_has_a_fix():
    given = {cause for cause, _o, _p in login_cause._RULES} | {"other"}
    assert given <= set(login_cause.CAUSES)
    for cause in given - {"signed_in"} - HAND_FIXES:
        assert login_cause.fix(cause, "shop").startswith("`stealthy "), cause
    for cause in HAND_FIXES:  # a person signs in at the provider, by hand: no command
        assert login_cause.fix(cause, "shop").startswith("sign in to "), cause
    assert login_cause.fix("signed_in", "shop") == ""
    assert not set(login_cause._FIX) - set(login_cause.CAUSES)


def test_each_ending_of_a_provider_login_has_its_cause_and_its_fix():
    """``login_provider_account`` says each ending in one sentence; the cause is read
    from it by ``login_cause._RULES``, so a reworded sentence is caught here."""
    google = login_providers.PROVIDERS["google"]
    said = login_provider_account
    endings = [
        ("provider_button_missing", said.no_button(google, "no link was found")),
        ("provider_signed_out", said.signed_out(google, "owner@example.com")),
        ("provider_signed_out", said.row_signed_out(google, "owner@example.com")),
        ("provider_account_missing", said.account_missing(google, 2)),
        ("provider_account_missing", said.account_missing(google, 1)),
        ("provider_account_missing", said.account_other(google, 2)),
        ("provider_account_missing", said.consent_unnamed(google)),
        ("provider_reauth", said.reauth(google)),
        ("provider_consent", said.consent(google)),
        ("provider_stuck", said.unreached(google)),
        ("provider_stuck", said.unreadable(google)),
        ("provider_stuck", said.unchanged(google)),
        ("provider_window_missing", said.window_missing(google)),
        ("provider_button_in_frame", said.in_frame(google)),
        ("provider_stuck", said.foreign_window(google)),
        (
            "not_confirmed",
            said.unconfirmed("the site's home page still offers to sign in"),
        ),
        ("not_confirmed", said.unconfirmed(said.NO_SESSION)),
        ("provider_refused", said.refused(google, "access_denied")),
        ("provider_refused", said.refused(google, "")),
    ]
    for cause, sentence in endings:
        result = {"outcome": "needs_user", "detail": sentence}
        login_cause.attach(result, "shop")
        assert result["cause"] == cause, sentence
        assert result["next"], sentence


def test_a_walk_that_ends_on_an_identity_host_names_the_host_and_does_not_say_login_url():
    """Its page shows no button the flow can read; the entry's sign-in URL is not what is
    wrong there, so the next is to look at the page, and the host is named (and only it)."""
    google = login_providers.PROVIDERS["google"]
    token = login_trace.start("shop")
    try:
        watch = login_cause.command("stealthy login try shop --watch")
        sentence = login_provider_account.not_readable_on(
            google, "account.vendor.example", watch
        )
        result = {"outcome": "needs_user", "detail": sentence}
        login_cause.attach(result, "shop")
    finally:
        login_trace.end(token)
    assert result["cause"] == "provider_button_missing"
    assert result["next"] == watch
    assert result["detail"] == sentence  # it carries its own command: nothing added
    assert "account.vendor.example" in sentence
    assert "--login-url" not in sentence + str(result["next"])
    assert login_cause.of("needs_user", sentence) == "provider_button_missing"


def test_a_provider_login_that_signs_in_has_the_signed_in_cause():
    for outcome in ("logged_in", "already_logged_in"):
        result = {"outcome": outcome, "detail": "signed in through Google"}
        login_cause.attach(result, "shop")
        assert (result["cause"], result["next"]) == ("signed_in", "")


# ----------------------------------------------------------------- the why verb


@pytest.fixture
def audit(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(vault_store, "AUDIT_PATH", path)
    return path


def _row(label, outcome, **more):
    return {
        "time": "2026-11-29T10:00:00+00:00",
        "label": label,
        "instance": "i-1",
        "caller": "c",
        "outcome": outcome,
        **more,
    }


def _write(path, *rows):
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def test_why_prints_the_last_attempt_its_cause_and_its_next_command(audit, capsys):
    steps = [
        {"n": 1, "did": "opening its tab", "ms": 2},
        {
            "n": 2,
            "did": "loading the login page",
            "ms": 30,
            "page": "https://a.example/in",
        },
    ]
    _write(
        audit,
        _row("shop", "logged_in", cause="signed_in"),
        _row(
            "shop",
            "needs_user",
            cause="no_form",
            detail="no sign-in form was found on a.example",
            next="`stealthy login edit shop --login-url https://...`",
            trace=steps,
        ),
        _row("other", "added"),
    )
    args = type("A", (), {"label": "shop"})()
    assert cli_login_why.cmd_why(args) == 0
    out = capsys.readouterr().out
    assert "last attempt on shop" in out and "needs_user" in out
    assert "cause: no_form - no sign-in form was found on the page" in out
    assert "it said: no sign-in form was found on a.example" in out
    assert "next: `stealthy login edit shop --login-url https://...`" in out
    assert "loading the login page" in out and "https://a.example/in" in out
    assert "logged_in" not in out  # the NEWEST attempt, not an older one


def test_why_without_a_label_takes_the_newest_attempt_of_any_login(audit, capsys):
    _write(
        audit,
        _row("a", "logged_in", cause="signed_in"),
        _row(
            "b", "rejected", cause="password_rejected", next="`stealthy login edit b`"
        ),
    )
    assert cli_login_why.cmd_why(type("A", (), {"label": None})()) == 0
    assert "last attempt on b" in capsys.readouterr().out


def test_why_says_so_when_nothing_was_attempted(audit, capsys):
    assert cli_login_why.cmd_why(type("A", (), {"label": "nope"})()) == 0
    assert "no login attempt of 'nope' has been recorded" in capsys.readouterr().out
    _write(audit, _row("shop", "added"))
    assert cli_login_why.cmd_why(type("A", (), {"label": None})()) == 0
    assert "no login attempt has been recorded" in capsys.readouterr().out


def test_why_says_an_old_line_had_no_cause_and_never_prints_control_characters(
    audit, capsys
):
    bad = chr(27) + "[2J"
    _write(
        audit, _row("shop", "needs_user", trace=[{"n": 1, "did": "x" + bad, "ms": 1}])
    )
    cli_login_why.cmd_why(type("A", (), {"label": "shop"})())
    out = capsys.readouterr().out
    assert "recorded before causes were" in out
    assert chr(27) not in out


def test_why_prints_no_control_character_from_detail_next_label_or_outcome(
    audit, capsys
):
    """L7: only the trace was cleaned; the detail and next of a line edited by hand
    could still carry an escape sequence to the terminal."""
    esc = chr(27) + "[2J"
    _write(
        audit,
        _row(
            "shop" + esc,
            "needs_user" + esc,
            cause="other",
            detail="it said" + esc + chr(7),
            next="`stealthy login why shop`" + esc,
        ),
    )
    cli_login_why.cmd_why(type("A", (), {"label": None})())
    out = capsys.readouterr().out
    assert "it said" in out and "stealthy login why shop" in out
    assert chr(27) not in out and chr(7) not in out


def test_the_audit_line_keeps_cause_next_and_detail_and_no_other_key(audit):
    vault_store.audit(
        "shop",
        "i",
        "c",
        "needs_user",
        facts={
            "cause": "no_form",
            "next": "`stealthy login list`",
            "detail": "d" * 900,
            "password": "leak",
        },
    )
    row = json.loads(audit.read_text(encoding="utf-8"))
    assert row["cause"] == "no_form" and row["next"] == "`stealthy login list`"
    assert len(row["detail"]) == 600
    assert "password" not in row and "leak" not in audit.read_text(encoding="utf-8")


def test_a_refusal_never_carries_the_username_or_password_it_was_typed_with():
    """M2: the sentence and the fix that leave a login are scrubbed like the trace."""
    from stealth_chrome_devtools_mcp.embedded import login_flow, login_trace
    from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

    token = login_trace.start("shop")
    try:
        login_trace.know(
            username="alice-the-user", password="Tr0ub4dor&3-x", show_username=False
        )
        error = ToolError("the page said alice-the-user Tr0ub4dor&3-x and went away")
        facts = login_flow._explain(error, "refused")
    finally:
        login_trace.end(token)
    for text in (str(error), *facts.values()):
        assert "alice-the-user" not in text and "Tr0ub4dor" not in text, text


def test_the_two_causes_a_refusal_at_enter_can_end_in_do_not_claim_nothing_was_typed():
    """T-24770: a refusal right before Enter comes after the typing, so "nothing was
    typed" is false for it; the sentence must be true whether the refusal came before
    the typing or at Enter (typed, cleared, not submitted)."""
    for cause in ("host_not_allowed", "form_unreadable"):
        sentence = login_cause.CAUSES[cause]
        assert "so nothing was typed" not in sentence, cause
        assert "so nothing was submitted" in sentence, cause
        assert "what was typed was cleared" in sentence, cause


def test_the_two_causes_do_not_name_the_password_where_the_username_step_can_end_in_them():
    """T-24770 (recheck of 9fc7ba1c): a refusal at the username step is about the
    username, so the sentences say "what is typed", not "the password"."""
    for cause in ("host_not_allowed", "form_unreadable"):
        assert "the password" not in login_cause.CAUSES[cause], cause
        assert "what is typed" in login_cause.CAUSES[cause], cause
