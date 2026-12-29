"""What the page after the password says when it has no sign-in form (login_after).

No browser: :class:`login_after.Page` is the reading :func:`login_after.read` makes, and
the reader is given scripted readings. A code, a security answer and a puzzle are
pages that need a person; an error page and a landing page are told apart from them.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import login_after, login_cause

Page = login_after.Page


def page(text, inputs=0, captcha=False):
    return Page(text, inputs, captcha)


CODE = page(
    "2-step verification\nEnter the code we sent to your email\nContinue", inputs=1
)
SECURITY = page("Please answer your security question\nWhat was your first pet?", 1)
PUZZLE = page("Please verify you are human", 0, True)
FAILED = page("We could not sign you in\nInvalid email or password.\nHelp")
MEMBERS = page("My negotiations\nHello, Alice\nSign out")


@pytest.mark.parametrize(
    ("shown", "kind"),
    [
        (CODE, "code"),
        # "we sent you an e-mail" with a box for what it holds is the code page
        (page("We've sent an email with your code\nEnter the code", inputs=1), "code"),
        (SECURITY, "security"),
        (PUZZLE, "captcha"),
        (FAILED, "error"),
        (MEMBERS, ""),
        (page("Dashboard\nWelcome back"), ""),
        # the same words with no box to type in are a step, not a session
        (page("2-step verification\nEnter the code we sent to your email"), "step"),
        # a long page that mentions verification is content, not a step
        (page("Verify your email in settings. " * 100, inputs=1), ""),
        # a puzzle wins over every other word on the page
        (page("Invalid email or password", 1, True), "captcha"),
    ],
)
def test_a_page_is_one_kind_of_page(shown, kind):
    assert login_after.classify(shown) == kind


def test_a_page_that_says_how_to_sign_out_is_never_an_error_page():
    shown = page("Hello Alice\nYour last attempt was invalid\nSign out")
    assert login_after.classify(shown) == ""


def test_the_error_line_is_the_pages_own_words_two_at_most():
    shown = page("Oops\nBad login.\nInvalid email or password\nTry again later")
    assert login_after.line(shown) == "Bad login. Invalid email or password"
    assert login_after.line(page("Welcome\nHello")) == ""


def test_a_code_is_needs_totp_and_says_the_password_was_taken():
    outcome, detail = login_after.answer("code", CODE)
    assert outcome == "needs_totp"
    assert "password was submitted" in detail


def test_a_security_answer_is_the_second_step_sentence():
    outcome, detail = login_after.answer("security", SECURITY)
    assert outcome == "needs_user"
    assert login_cause.of(outcome, detail) == "second_step"


def test_a_puzzle_and_an_error_page_are_not_confirmed_with_the_pages_words():
    for kind, shown, words in (
        ("captcha", PUZZLE, "human"),
        ("error", FAILED, "Invalid email or password"),
    ):
        outcome, detail = login_after.answer(kind, shown)
        assert outcome == "needs_user"
        assert words in detail
        assert login_cause.of(outcome, detail) == "not_confirmed"


def reader(monkeypatch, pages):
    queue = list(pages)

    async def read(_tab):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(login_after, "read", read)
    return login_after.Reader(None)


NO_FIELDS = {"username": False, "password": False, "otp": False}


async def test_a_page_is_answered_once_two_reads_in_a_row_agree(monkeypatch):
    after = reader(monkeypatch, [FAILED, CODE, CODE])
    assert await after.poll(NO_FIELDS) is None  # an error page is no answer
    assert await after.poll(NO_FIELDS) is None  # the first read of the code page
    assert (await after.poll(NO_FIELDS))[0] == "needs_totp"


async def test_a_page_with_a_field_of_the_form_is_left_to_the_callers_checks(
    monkeypatch,
):
    after = reader(monkeypatch, [CODE])
    for _ in range(3):
        assert await after.poll({**NO_FIELDS, "password": True}) is None


async def test_a_page_that_could_not_be_read_answers_nothing(monkeypatch):
    after = reader(monkeypatch, [None])
    assert await after.poll(NO_FIELDS) is None
    assert await after.refine(("rejected", "x")) == ("rejected", "x")


async def test_a_rejection_keeps_its_freeze_and_gains_the_pages_words(monkeypatch):
    after = reader(monkeypatch, [FAILED])
    outcome, detail = await after.refine(("rejected", "the form came back"))
    assert outcome == "rejected"
    assert 'the page says: "We could not sign you in Invalid email or password."' in (
        detail
    )


async def test_a_rejection_on_a_puzzle_page_is_asked_of_a_person_not_frozen(
    monkeypatch,
):
    after = reader(monkeypatch, [PUZZLE])
    outcome, detail = await after.refine(("rejected", "the form came back"))
    assert outcome == "needs_user"
    assert "human" in detail


async def test_other_outcomes_are_not_read_again(monkeypatch):
    after = reader(monkeypatch, [FAILED])
    assert await after.refine(("needs_user", "y")) == ("needs_user", "y")


@pytest.mark.parametrize(
    ("shown", "typed_at", "url", "ok", "says"),
    [
        (MEMBERS, "https://a.test/login", "https://a.test/members", True, ""),
        (MEMBERS, "https://a.test/login", "https://a.test/login?x=1", False, ""),
        (CODE, "https://a.test/login", "https://a.test/2sv", False, ""),
        (
            FAILED,
            "https://a.test/login",
            "https://a.test/login/failed",
            False,
            "Invalid",
        ),
        (PUZZLE, "https://a.test/login", "https://a.test/verify", False, "human"),
        (MEMBERS, "", "https://a.test/members", False, ""),
    ],
)
async def test_a_landing_page_counts_only_when_it_is_elsewhere_and_no_page_of_a_step(
    monkeypatch, shown, typed_at, url, ok, says
):
    reader(monkeypatch, [shown])
    got_ok, got_says = await login_after.landed(None, url, typed_at)
    assert got_ok is ok
    assert says in got_says


INTERSTITIALS = [
    "Choose how to get a verification code\nText me a code\nEmail me a code\n"
    "Use another method",
    "Check your email\nWe sent a link to confirm it's you.\nResend email",
    "Tap the number shown to approve this sign-in request",
    "We need to verify your identity before you continue.\nSend code by SMS",
    "Enter the code we sent to your email",  # a code page whose boxes are not inputs
    "Please answer your security question to continue",
]
LIMITED = "Your account has been temporarily limited.\nContact support"


@pytest.mark.parametrize("text", INTERSTITIALS)
def test_a_step_that_asks_for_no_text_box_is_still_a_step(text):
    """A page of buttons and links (a method chooser, "we sent you a link", "approve on
    your phone") has no box to type in: it is a step all the same, never a session."""
    assert login_after.classify(page(text)) == "step"


@pytest.mark.parametrize("text", INTERSTITIALS[:4])
def test_a_step_that_offers_to_sign_out_is_still_a_step(text):
    assert login_after.classify(page(text + "\nNot you? Sign out")) == "step"


def test_a_limited_account_is_an_error_page_whatever_else_it_offers():
    assert login_after.classify(page(LIMITED)) == "error"
    assert login_after.classify(page(LIMITED + "\nSign out")) == "error"


def test_a_step_is_needs_user_in_the_second_step_sentence():
    outcome, detail = login_after.answer("step", page(INTERSTITIALS[0]))
    assert outcome == "needs_user"
    assert login_cause.of(outcome, detail) == "second_step"


@pytest.mark.parametrize("text", [*INTERSTITIALS, LIMITED])
async def test_an_interstitial_is_never_the_landing_that_counts_as_a_session(
    monkeypatch, text
):
    reader(monkeypatch, [page(text)])
    ok, _said = await login_after.landed(
        None, "https://a.test/verify", "https://a.test/login"
    )
    assert ok is False


async def test_a_page_with_next_to_nothing_on_it_is_doubtful_not_a_session(monkeypatch):
    reader(monkeypatch, [page("Loading")])
    ok, _ = await login_after.landed(None, "https://a.test/x", "https://a.test/login")
    assert ok is False


FOOTER = "This site is protected by reCAPTCHA and the Google Privacy Policy."


def test_a_recaptcha_footer_or_badge_is_not_a_puzzle():
    assert login_after.classify(page("Sign in\nWelcome\n" + FOOTER)) == ""
    # ... and a signed-in page is a session whatever puzzle the page draws
    assert login_after.classify(page("Hello Alice\nSign out", 0, True)) == ""
    assert login_after.classify(page("Hello Alice\nSign out\n" + FOOTER)) == ""


def test_an_error_page_with_a_recaptcha_footer_is_an_error_page():
    shown = page("Invalid email or password\n" + FOOTER)
    assert login_after.classify(shown) == "error"
    assert "Invalid email or password" in login_after.line(shown)
    assert "protected by" not in login_after.line(shown)


@pytest.mark.parametrize(
    "words",
    [
        "Please verify you are human",
        "Are you a robot?",
        "I'm not a robot",
        "Solve the captcha",
    ],
)
def test_words_that_ask_for_a_puzzle_still_are_one(words):
    assert login_after.classify(page(words)) == "captcha"


async def test_a_rejection_with_only_a_recaptcha_footer_stays_a_rejection(monkeypatch):
    after = reader(monkeypatch, [page("Invalid email or password\n" + FOOTER)])
    outcome, detail = await after.refine(("rejected", "the form came back"))
    assert outcome == "rejected"
    assert "Invalid email or password" in detail


async def test_a_page_that_is_a_session_is_never_polled_as_a_puzzle(monkeypatch):
    after = reader(monkeypatch, [page("Hello Alice\nSign out", 0, True)])
    for _ in range(3):
        assert await after.poll(NO_FIELDS) is None
