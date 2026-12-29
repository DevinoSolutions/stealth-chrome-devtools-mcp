"""A page that lists the accounts it remembers (login_picker): this login's own
is pressed, another person's is never followed, "Add account" is not a way in."""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import login_discover, login_picker
from stealth_chrome_devtools_mcp.embedded.secret_registry import Secret

OWN = "alice@example.test"


def control(text, href=None, **more):
    return {"text": text, "label": "", "title": "", "href": href, **more}


ROWS = [
    control("Bob Other bob@example.test", "/ap/signin?r=bob"),
    control("Alice Account Alice@Example.test", "/ap/signin?r=alice"),
    control("Add account", "/privacy-notice"),
]


@pytest.mark.parametrize(
    ("entry", "account"),
    [
        ({"username": OWN}, OWN),
        ({"username": Secret(OWN)}, OWN),
        ({"username": "alice"}, ""),
        ({"username": "+15551234567"}, ""),
        ({}, ""),
    ],
)
def test_only_an_e_mail_username_names_an_account(entry, account):
    assert login_picker.account_of(entry) == account


def test_the_row_is_the_control_that_names_this_address_in_any_case():
    assert login_picker.row(ROWS, OWN) is ROWS[1]
    assert login_picker.row(ROWS, "carol@example.test") is None
    assert login_picker.row(ROWS, "") is None


@pytest.mark.parametrize(
    "other",
    [
        "malice@example.test",  # the same letters, a longer local part
        "alice@example.test.au",  # the same address and more domain
        "alice@example.test.evil.io",
        "alice@example.testing",
        "alice@example.test-2.io",
    ],
)
def test_an_address_that_only_starts_or_ends_the_same_is_not_the_account(other):
    assert login_picker.row([control(other, "/x")], OWN) is None


@pytest.mark.parametrize(
    "words", ["alice@example.test", "(alice@example.test)", "alice@example.test."]
)
def test_an_address_set_in_a_sentence_still_is_the_account(words):
    row = control("Continue as " + words, "/x")
    assert login_picker.row([row], OWN) is row


@pytest.mark.parametrize(
    "words", ["Remove alice@example.test", "Forget alice@example.test", "Sign out"]
)
def test_a_control_that_acts_on_the_account_is_never_the_row(words):
    assert login_picker.row([control(words + " alice@example.test")], OWN) is None


def test_a_control_that_submits_a_form_is_never_the_row():
    assert login_picker.row([control(OWN, None, submits=True)], OWN) is None


def test_the_rows_of_the_list_are_not_ranked_as_ways_to_sign_in():
    assert login_picker.without_accounts(ROWS) == [ROWS[2]]


async def test_pick_does_nothing_for_a_login_that_has_no_address():
    async def never():
        raise AssertionError("the page was read")

    def note(_url):
        return None

    ops = login_discover.Ops(None, never, never, bool, note, note, "x.test")
    assert await login_discover.pick(ops, frozenset()) is False
