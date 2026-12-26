"""What the page AFTER the password is, when it shows no sign-in form (2026-12-26).

``login_flow._outcome`` knows a form that came back (``rejected``), a one-time-code
field that SAYS it is one (``needs_totp``) and a page that settled (``_verdict``). A
page that is none of those used to end as ``not_confirmed`` ("no clear answer within the
time limit"): Walmart Seller's "2-step verification, enter the code we sent to your
email", a Mirakl page asking for the code it e-mailed, Amazon's ``/ap/mfa`` (a
``type=tel`` box that says nothing of a one-time code) and Job Bank's security question
in a plain text box. Each of them means the password was taken, so the caller must be
told that, not that the login is unconfirmed.

:func:`classify` reads the page's own words (:func:`read`: its visible text, how many
text boxes it shows and whether it draws a puzzle) and answers one :data:`KINDS`, FIRST
of the questions about a page with no form: a puzzle (never read as a session or a
code), a code, a security answer, an error. :class:`Reader` asks it on every poll of the
wait and answers once two reads in a row agree, with the outcome the engine already has
for it (``needs_totp``, ``needs_user`` / ``second_step``) or, for a puzzle, a
``needs_user`` of its own words. Nothing is typed or pressed here, and a page's words
are data: they go through :func:`login_trace.page_text`, never into a command.

A code needs a box to type it in, so a signed-in page that merely says "set up two-step
verification" is not one; a page with a sign-out control is a session, whatever it says
(unless it says the account is on hold or waits on an approval or a method to choose: a
``step``, which needs no box). A puzzle is a VISIBLE widget or frame, or words that ask
for one; the invisible reCAPTCHA badge and its "protected by" line are on every page.
The words are English: another language's page stays what it was.

:func:`landed` is the other half of "did the sign-in take": the page the login ENDED on
is on an allowed host, is not the page the password was typed on, shows no form and is
none of the above. ``login_flow._verdict`` asks the site's home page whether it shows a
session; a site whose home page keeps offering "Sign in" (Domain Agents, TikTok for
Developers, GoCardless) never says yes, so the landing page is asked the same question.

A leaf above :mod:`login_form`, :mod:`login_step` and :mod:`login_trace`."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

from stealth_chrome_devtools_mcp.embedded import (
    login_form,
    login_signout,
    login_step,
    login_trace,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from nodriver import Tab

#: What a page with no form can be (``""``: none of these): a puzzle, a code the person
#: has to bring, a security answer, or an error the page states.
KINDS = ("captcha", "code", "security", "step", "error")
#: How many reads in a row must agree before the page is called one (a page still being
#: drawn changes under the first).
AGREE = 2
#: The most of a page's words that are read, and of a line that is said.
TEXT_CAP = 4000
LINE_CAP = 160
#: How many lines of the page's own words are said.
LINES = 2
#: A code page is a page of a few sentences: past this many characters "two-step
#: verification" is one mention among content.
_SHORT_PAGE = 1500
#: A landing page of fewer words than this ("Loading") is not taken for a session.
_MIN_WORDS = 3

#: Page-side: the visible text, the number of visible text boxes that are no search
#: box, and whether the page draws a puzzle (reCAPTCHA, hCaptcha, Turnstile or a frame
#: of one). Booleans, counts and the page's own words: nothing else leaves the page.
READ_JS = (
    "(() => {"
    + login_form.LIB_JS
    + """
    const body = document.body;
    const text = body ? textIn(body) : '';
    const kinds = ['text', 'email', 'tel', 'number', ''];
    const boxes = Array.from(document.querySelectorAll('input')).filter((el) =>
        kinds.includes(el.type) && why(el) === ''
        && !/search|query/i.test(String(el.name) + ' '
            + (attrOf.call(el, 'placeholder') || '') + ' '
            + (attrOf.call(el, 'role') || ''))).length;
    // a puzzle the person can SEE and has to answer: a widget or frame of real size on
    // screen. An invisible reCAPTCHA's badge, a bare data-sitekey and a "protected by"
    // line are on every login page and say nothing of this one.
    const shown = (el) => {
        if (el.closest('.grecaptcha-badge')) return false;
        const box = el.getBoundingClientRect();
        if (box.width < 100 || box.height < 50) return false;
        const style = getComputedStyle(el);
        return style.display !== 'none' && style.visibility === 'visible'
            && parseFloat(style.opacity) >= 0.05 && box.right > 0 && box.bottom > 0
            && box.left < innerWidth && box.top < innerHeight;
    };
    const puzzle = Array.from(document.querySelectorAll(
        '.g-recaptcha, .h-captcha, .cf-turnstile, iframe[src*=recaptcha], '
        + 'iframe[src*=hcaptcha], iframe[src*=captcha], '
        + 'iframe[src*="challenges.cloudflare.com"]')).some(shown);
    return {text: text.replace(/[ \\t]+/g, ' ').slice(0, """
    + str(TEXT_CAP)
    + """), inputs: boxes, captcha: puzzle};
})()"""
)

#: Words that ask for a puzzle. The bare word "captcha" is not one: "protected by
#: reCAPTCHA" is the footer of every page that draws the invisible badge.
_CAPTCHA = re.compile(
    r"not a robot|are you (?:a )?(?:human|robot)|human verification|"
    r"verify (?:that )?you(?:'re| are) (?:a )?human|validation required|"
    r"prove you(?:'re| are) (?:not a robot|human)|"
    r"(?:solve|complete|pass|enter|fill in) (?:the |this |a )?captcha|"
    r"captcha (?:challenge|verification|is required)",
    re.IGNORECASE,
)
#: A page that says the account is waiting on something no box answers: a method to
#: choose, a link e-mailed, a request to approve on a phone. It needs no text box.
_APPROVE = re.compile(
    r"approve (?:this|the|your) (?:sign[\s-]?in|log[\s-]?in|request|attempt)|"
    r"\b(?:tap|select|choose|press|enter) (?:the )?number\b|number (?:shown|displayed)|"
    r"check your (?:e-?mail|inbox|phone|messages|device)|"
    r"\b(?:we|i)(?:'ve| have)? (?:just )?(?:sent|e-?mailed) (?:you )?(?:an? )?"
    r"(?:link|e-?mail)\b|resend (?:the )?(?:e-?mail|code|link)|"
    r"(?:confirm|verify) (?:that )?it(?:'s| is) you|verify your identity|"
    r"choose how to (?:get|receive|verify|confirm)|"
    r"(?:text|e-?mail|call|send) me a code|"
    r"send (?:a )?code (?:by|via|to)|(?:use|try) another (?:method|way)|"
    r"another way to (?:verify|sign)",
    re.IGNORECASE,
)
#: An account the site has put on hold: said whatever else the page offers.
_LIMITED = re.compile(
    r"\baccount (?:has been |is |was )?(?:temporarily )?"
    r"(?:limited|restricted|locked|suspended|disabled|blocked|on hold)\b",
    re.IGNORECASE,
)
#: Words that ask for a code the page has sent or an app makes. Alone they are enough.
_CODE = re.compile(
    r"(?:verification|security|authentication|confirmation|one[\s-]?time|login|sign[\s-]?in|"
    r"access|\d[\s-]?digit|six[\s-]?digit) (?:code|passcode)|\bpasscode\b|"
    r"\bcode (?:we|was|has been|is being) (?:sent|emailed|texted|mailed)|"
    r"\b(?:we|i)(?:'ve| have)? (?:just )?(?:sent|emailed|texted|mailed) (?:you )?"
    r"(?:an? )?(?:e-?mail|text|sms|message|code|link)|"
    r"\benter (?:the|your|a) (?:\d+[\s-]?digit )?(?:code|otp)\b|\bauthenticator\b|"
    r"\bone[\s-]?time (?:code|pass)",
    re.IGNORECASE,
)
#: Words that name a step of this kind but could also sit in page content: they need a
#: box to type in and a short page.
_STEP = re.compile(
    r"\b(?:2|two)[\s-]?(?:step|factor)\b|\b2fa\b|\bmfa\b|\botp\b|\bverif(?:y|ication)\b",
    re.IGNORECASE,
)
_SECURITY = re.compile(
    r"security (?:question|answer)s?|secret (?:question|answer)|"
    r"answer (?:your|the|these|this)(?: following)?(?: security)? questions?",
    re.IGNORECASE,
)
_ERROR = re.compile(
    r"\bbad (?:login|password|credentials)|"
    r"\b(?:invalid|incorrect|wrong|unrecogni[sz]ed)\b|"
    r"\b(?:locked|suspended|disabled|blocked|denied|expired)\b|try again|"
    r"\b(?:could|can)(?:'t| ?not) (?:sign|log)|\b(?:unable|failed) to (?:sign|log)|"
    r"\b(?:sign|log)[\s-]?in (?:failed|error|unsuccessful)|"
    r"\bnot (?:found|valid|recogni[sz]ed|correct)|\b(?:did not|doesn't|does not) match|"
    r"\berror\b",
    re.IGNORECASE,
)


class Page(NamedTuple):
    """What :func:`read` saw of the page: its words, its text boxes, a puzzle."""

    text: str
    inputs: int
    captcha: bool


async def read(tab: Tab) -> Page | None:
    """The top document, or ``None`` when it has no world to ask (it is navigating) or
    could not be read: what is asked here only classifies a page, so a read that fails
    leaves the answer the login already had."""
    try:
        top = (await login_form._frame_ids(tab))[0]
        result = await login_form._evaluate(tab, top, READ_JS, by_value=True)
    except Exception as error:  # noqa: BLE001  PERMANENT(a read that only classifies a page must never replace the answer the login already has)
        debug_logger.log_warning(
            "login_after", "read", f"the page was not read: {type(error).__name__}"
        )
        return None
    seen = None if result is None else result.value
    if not isinstance(seen, dict) or not isinstance(seen.get("text"), str):
        return None
    return Page(seen["text"], int(seen.get("inputs") or 0), seen.get("captcha") is True)


def classify(page: Page) -> str:
    """One of :data:`KINDS`, or ``""`` (see the module doc). A page that says the
    account is on hold or is waiting on a step (a method to choose, a link, an
    approval) is that whatever else it offers; the rest is read only when the page
    does not offer to sign out. A code or a security answer needs a box, and a page
    with one that says "we sent you an e-mail" is the code page, not the link one; a
    page that asks for one with no box is a ``step``."""
    text = page.text
    if _LIMITED.search(text):
        return "error"
    session = login_signout.SIGNING_OUT.search(text) is not None
    if not session and (page.captcha or _CAPTCHA.search(text)):
        return "captcha"
    boxed = "" if session or not page.inputs else _asks(page)
    if boxed:
        return boxed
    if _APPROVE.search(text):
        return "step"
    if session:  # a session says how to leave it
        return ""
    return _asks(page) or ("error" if _ERROR.search(text) else "")


def _asks(page: Page) -> str:
    """``security``, ``code`` or ``step`` for a page whose words ask for one of them,
    else ``""``."""
    text = page.text
    if _SECURITY.search(text):
        return "security" if page.inputs else "step"
    if _CODE.search(text) or (len(text) <= _SHORT_PAGE and _STEP.search(text)):
        return "code" if page.inputs else "step"
    return ""


def line(page: Page) -> str:
    """The first :data:`LINES` lines of the page that say what went wrong, as the page
    worded them (scrubbed and cut), or ``""``."""
    found: list[str] = []
    for one in page.text.splitlines():
        words = " ".join(one.split())
        if (
            words
            and len(words) <= LINE_CAP
            and (_ERROR.search(words) or _CAPTCHA.search(words))
        ):
            found.append(words)
            if len(found) == LINES:
                break
    return login_trace.page_text(" ".join(found), LINE_CAP) if found else ""


_SAYS = {
    "captcha": "the page after the password asks for a puzzle or captcha, which this "
    "tool does not solve; nothing further was typed or pressed",
    "error": "the page after the password shows no sign-in form but says it went wrong",
}


def answer(kind: str, page: Page) -> tuple[str, str]:
    """The ``(outcome, detail)`` of a page of ``kind`` that follows the password."""
    if kind == "code":
        return (
            "needs_totp",
            "the password was submitted and the page now asks for a code (one it "
            "sent by e-mail or text, or an authenticator's), which this tool cannot "
            "give",
        )
    if kind in ("security", "step"):
        return "needs_user", login_step.SECOND_STEP
    said = line(page)
    return "needs_user", _SAYS[kind] + (f' (the page says: "{said}")' if said else "")


class Reader:
    """Reads the page on each poll of the wait for the answer to the password, and
    answers once :data:`AGREE` reads in a row are one kind of page that needs a person
    (never ``error``, which only says why a page did not count as a session)."""

    def __init__(self, tab: Tab) -> None:
        self._tab = tab
        self._seen: tuple[str, str] | None = None
        self._agreed = 0

    async def poll(self, state: dict[str, bool]) -> tuple[str, str] | None:
        """The answer, or ``None`` (not yet, or no such page). A page that shows a
        field of the form is read by the caller's own checks, not here."""
        if any(state.get(kind) for kind in ("username", "password", "otp")):
            self._agreed = 0
            return None
        page = await read(self._tab)
        kind = classify(page) if page is not None else ""
        if page is None or kind not in ("captcha", "code", "security", "step"):
            self._agreed = 0
            return None
        result = answer(kind, page)
        self._agreed = self._agreed + 1 if result == self._seen else 1
        self._seen = result
        return result if self._agreed >= AGREE else None

    async def refine(self, said: tuple[str, str]) -> tuple[str, str]:
        """``said`` (``rejected``: the form came back) with what the page told: its
        words, or, for a page that only asks for a puzzle, ``needs_user`` instead of a
        freeze, since nothing says the password was refused."""
        if said[0] != "rejected":
            return said
        page = await read(self._tab)
        if page is None:
            return said
        if classify(page) == "captcha":
            return answer("captcha", page)
        text = line(page)
        return said[0], said[1] + (f' (the page says: "{text}")' if text else "")


async def landed(tab: Tab, url: str, typed_at: str) -> tuple[bool, str]:
    """``(may the page the login ended on stand for the session, what it said)``.

    It may when it is another place than the one the password was typed on
    (``typed_at``) and none of the pages that need a person or state an error
    (:func:`classify`); that its host is allowed and its form gone is the caller's to
    have checked. What it said is the page's own line, as ``' (the page says: "...")'``,
    when it states an error or a puzzle, else ``""``: a page that did not count as a
    session says why."""
    page = await read(tab)
    if page is None:
        return False, ""
    kind = classify(page)
    said = line(page) if kind in ("captcha", "error") else ""
    said = f' (the page says: "{said}")' if said else ""
    here = bool(typed_at) and not login_step.same_place(typed_at, url)
    # next to nothing on the page is no evidence of a session: in doubt, a person asks
    return here and not kind and len(page.text.split()) >= _MIN_WORDS, said
