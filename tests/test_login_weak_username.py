"""A username that is only a guess from a lone field's words is taken last (review M4).

No browser. ``login_form.probe`` answers ``username_strong``: false when the only
username is the one ``login_identifier`` guessed (no ``autocomplete``, no ``type=email``,
no password field after it). Both readers of the probe honour it:

* ``login_discover._kind`` calls such a page ``weak`` on EVERY hop of a walk (a strong
  username after the first hop is still a ``form`` at once);
* ``login_form.strong_form``, the ready test of the ``login_url`` wait, does not end the
  wait on it, so a footer box that draws before a script-drawn sign-in form is not the
  form; the wait's last reading still counts it (``login_flow._has_form``).
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import login_discover, login_form


def reading(**seen: bool) -> dict[str, bool]:
    return {**dict.fromkeys(login_form.PROBE_KEYS, False), **seen}


WEAK = reading(username=True, username_strong=False)
STRONG = reading(username=True, username_strong=True)


@pytest.mark.parametrize("hop", [0, 1, 2])
def test_a_guessed_username_is_weak_on_every_page_of_a_walk(hop):
    assert login_discover._kind(WEAK, hop) == "weak"


def test_a_hinted_username_keeps_the_rule_it_had():
    assert login_discover._kind(STRONG, 0) == "weak"
    assert login_discover._kind(STRONG, 1) == "form"
    assert login_discover._kind({**STRONG, "username_hinted": True}, 0) == "form"


def test_a_reading_that_does_not_say_is_a_strong_one():
    """A reader that never heard of the key (a fake, an older caller) loses nothing."""
    plain = {"username": True, "password": False, "otp": False}
    assert login_discover._kind(plain, 1) == "form"
    assert login_form.strong_form(plain) is True


def test_the_wait_for_a_form_does_not_end_on_a_guessed_username():
    assert login_form.strong_form(WEAK) is False
    assert login_form.strong_form(STRONG) is True
    assert login_form.strong_form({**WEAK, "password": True}) is True
    assert login_form.strong_form({**WEAK, "otp": True}) is True
    assert login_form.strong_form(reading()) is False
