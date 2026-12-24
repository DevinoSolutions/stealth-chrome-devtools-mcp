"""The parts of a provider login (``login_provider_account``) that need no browser: what
counts as the site's button for the provider, the scripts the provider's data is put
into, and the refusals. The flow itself, with a real page, is the login bed's
(``test_e2e_login_bed.py::test_provider_account``)."""

from __future__ import annotations

import json
import re

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    login_provider_account as account,
)
from stealth_chrome_devtools_mcp.embedded import login_providers
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

GOOGLE = login_providers.PROVIDERS["google"]


def _record(text="", label="", title="", **more):
    return {"text": text, "label": label, "title": title, "href": None, **more}


@pytest.mark.parametrize(
    "words",
    [
        "Continue with Google",
        "Sign in with Google",
        "Log in using Google",
        "Login with Google",
        "continue with google",
        "Continuer avec Google",
        "Anmelden mit Google",
    ],
)
def test_a_control_that_signs_in_with_the_provider_is_its_button(words):
    assert account._buttons([_record(words)], GOOGLE)
    assert account._buttons([_record("", label=words)], GOOGLE)
    assert account._buttons([_record("", title=words)], GOOGLE)


@pytest.mark.parametrize(
    "words",
    [
        "Sign in",
        "Continue",
        "Continue with Facebook",
        "Google",
        "Search Google",
        "Sign out of Google",
        "",
    ],
)
def test_other_controls_are_not_the_providers_button(words):
    assert not account._buttons([_record(words)], GOOGLE)


def test_a_control_that_submits_a_form_to_fill_is_never_the_button():
    pressable = _record("Continue with Google")
    submits = _record("Continue with Google", submits=True)
    assert account._buttons([submits, pressable], GOOGLE) == [pressable]
    assert not account._buttons([submits], GOOGLE)


def test_the_first_matching_control_is_the_one_pressed():
    first, second = _record("Sign in with Google"), _record("Continue with Google")
    assert account._buttons([_record("Home"), first, second], GOOGLE)[0] is first


def test_the_providers_data_goes_into_the_script_as_json_strings():
    nasty = 'a"b\\c</script>@example.com'
    script = account._script(account._ROW_JS, GOOGLE, nasty)
    assert json.dumps(nasty) in script
    assert json.dumps(GOOGLE.account_selector) in script
    assert json.dumps(GOOGLE.account_attr) in script
    assert "__" not in re.sub(r"__proto__", "", script)  # every placeholder is filled
    page = account._script(account._PAGE_JS, GOOGLE)
    assert json.dumps(GOOGLE.identifier_selector) in page
    assert "__" not in re.sub(r"__proto__", "", page)


def test_the_page_read_never_types_and_never_sends_page_words_but_the_rows():
    """The script is a read: it assigns to nothing and presses nothing."""
    for script in (account._PAGE_JS, account._ROW_JS):
        for verb in (".click(", ".focus(", "dispatchEvent", ".submit(", ".value ="):
            assert verb not in script, verb


async def test_a_provider_this_release_does_not_read_is_refused_before_a_tab_opens():
    entry = {
        "kind": "provider",
        "site": "shop.example",
        "provider": "nopegle",
        "account": "owner@example.com",
    }
    with pytest.raises(ToolError, match="provider must be one of: google"):
        await account.run(None, "inst-1", "shop", entry)
