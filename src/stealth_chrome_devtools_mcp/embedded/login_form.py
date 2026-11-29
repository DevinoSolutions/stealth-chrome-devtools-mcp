"""Page-side detection of a login form, for the vault's sealed login (T-19366).

``login_flow`` needs four answers about the sealed tab and nothing else: is a
username field showing, is a password field showing, is a one-time-code field
showing, and did a password field keep what was typed. This module asks them, in
the package's isolated world (:func:`page_natives.frame_world`) so the page's own
scripts cannot change an answer (a page that redefines ``HTMLInputElement`` or
``getComputedStyle`` is answered by the browser's originals), and hands back the
field itself for typing.

**Rules** (the design's §6), all about VISIBLE inputs. Visible means a non-zero
box, not ``display:none``, not ``visibility:hidden``, not ``disabled``: a hidden
decoy password field a page plants is not "the" password field.

* password: ``input[type=password]``;
* username: ``autocomplete`` containing ``username`` or ``email``, or
  ``type=email``, or (only when a password field is also showing) the text input
  that comes before it in the same form;
* one-time code: ``autocomplete=one-time-code``, or ``inputmode=numeric`` with a
  ``maxlength`` of 8 or less.

A one-time-code field is never also reported as the username.

**Finding the way to a form** (T-22231). A login that names only its site opens the
site's home page, and when no form is showing there it follows the likeliest sign-in
link or button. :func:`link_records` reads the visible links and buttons of the top
document (text, ``aria-label``, ``title`` and the browser-resolved ``href``, nothing
else), :func:`rank_links` orders them by how much they look like "sign in" (a few
languages; "sign out" and "sign in with Google" never count, "sign up" counts against),
and :func:`link_element` hands back the one to click. Which of them may be FOLLOWED is
the caller's host gate, passed in as ``allowed``.

**Where.** The top document and its DIRECT child frames, top first (a login widget
in one iframe is common; a frame inside a frame is not a login form a vault should
type into). A child frame that Chrome serves from another process answers nothing
here and reads as absent, which fails toward "unknown form" (``needs_user``).
:func:`clear_passwords` is the exception: it walks EVERY frame, because clearing
is the safe direction.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from typing import TYPE_CHECKING

from nodriver import cdp
from nodriver.core import element as nodriver_element
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import page_natives
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from collections.abc import Callable

    from nodriver import Tab
    from nodriver.core.element import Element

KINDS = ("username", "password")

#: What :func:`probe` answers, every one a boolean.
PROBE_KEYS = (
    "username",
    "password",
    "otp",
    "password_has_value",
    "error",
    "password_new",
    "password_multi",
    "username_hinted",
)

#: The longest :func:`wait_for_frame` waits for the page to produce a frame.
FRAME_WAIT_S = 2.0

#: The shared helpers every script below starts with. Everything is read through
#: the isolated world's own prototypes, and nothing leaves the page except booleans
#: and (for :func:`find_field`) one node reference.
_LIB_JS = """
const visible = (el) => {
    if (el.disabled) return false;
    if (el.getClientRects().length === 0) return false;
    const box = el.getBoundingClientRect();
    if (box.width <= 0 || box.height <= 0) return false;
    const style = getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden';
};
const inputs = Array.from(document.querySelectorAll('input')).filter(visible);
const autocomplete = (el) => (el.getAttribute('autocomplete') || '').toLowerCase();
const says = (el, token) => autocomplete(el).split(/\\s+/).includes(token);
const isOtp = (el) => {
    if (says(el, 'one-time-code')) return true;
    const mode = (el.getAttribute('inputmode') || '').toLowerCase();
    return mode === 'numeric' && el.maxLength > 0 && el.maxLength <= 8;
};
const passwords = inputs.filter((el) => el.type === 'password');
const otps = inputs.filter((el) => el.type !== 'password' && isOtp(el));
const textual = (el) => ['text', 'email', 'tel', 'search', ''].includes(el.type);
const named = (el) => /(^|\\s)(username|email)(\\s|$)/.test(autocomplete(el))
    || el.type === 'email';
// An explicit error the page is SHOWING: an alert with text, or a field marked
// invalid. It is what tells a rejected password from a page that merely blanked
// the field while its request is in flight.
const errors = () => Array.from(document.querySelectorAll(
    '[role=alert], [aria-live=assertive], [aria-invalid=true]'
)).filter((el) => visible(el) && (
    el.getAttribute('aria-invalid') === 'true' || (el.innerText || '').trim() !== ''
));
const usernames = () => {
    const direct = inputs.filter((el) => !isOtp(el) && textual(el) && named(el));
    if (direct.length) return direct;
    if (!passwords.length) return [];
    const password = passwords[0];
    const siblings = inputs.filter(
        (el) => el.form === password.form && !isOtp(el) && textual(el)
    );
    const before = siblings.filter(
        (el) => el.compareDocumentPosition(password) & 4 /* following */
    );
    return before.length ? [before[before.length - 1]] : [];
};
"""

#: Answers ``{"username", "password", "otp", "password_has_value", "error",
#: "password_new", "password_multi", "username_hinted"}``, all booleans. The last
#: three tell a sign-in form from a sign-up form and from a newsletter box: a password
#: field the page calls ``new-password``, two or more password fields (a confirmation),
#: and a field that says ``autocomplete=username``.
PROBE_JS = (
    "(() => {"
    + _LIB_JS
    + """
    return {
        username: usernames().length > 0,
        password: passwords.length > 0,
        otp: otps.length > 0,
        password_has_value: passwords.some((el) => el.value !== ''),
        error: errors().length > 0,
        password_new: passwords.some((el) => says(el, 'new-password')),
        password_multi: passwords.length >= 2,
        username_hinted: inputs.some(
            (el) => !isOtp(el) && textual(el) && says(el, 'username')
        ),
    };
})()"""
)

#: Sets every password input to ``''`` (visible or not), answers how many it found.
_CLEAR_JS = """(() => {
    const all = Array.from(document.querySelectorAll('input[type=password]'));
    for (const el of all) el.value = '';
    return all.length;
})()"""


#: Where the form around a field would send what is typed in it: the default
#: button's ``formaction`` when it has one (implicit submission uses that button),
#: else the form's own ``action``, both RESOLVED against the document by the
#: browser. ``null`` for a field in no form (a script submits those).
_ACTION_JS = """const form = (target) => {
    if (!target || !target.form) return null;
    const fallback = target.form.querySelector(
        'button:not([type]), button[type=submit], input[type=submit], input[type=image]'
    );
    return fallback && fallback.hasAttribute('formaction')
        ? fallback.formAction : target.form.action;
};"""


#: The controls a person would press to reach a sign-in form, in document order, as the
#: browser's own isolated world sees them. ``reach`` is shared by both scripts below.
_REACH_JS = """
const reach = Array.from(document.querySelectorAll(
    'a[href], button, [role=button], [role=link], '
    + 'input[type=submit], input[type=button]'
)).filter(visible).slice(0, 200);
const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
const textOf = (el) => clean(el.innerText || el.value);
"""

#: Answers a list of ``{"index", "text", "label", "title", "href"}``; ``href`` is the
#: resolved target of an anchor (an SVG ``<a>``'s too, read from its ``baseVal``; ``''``
#: when it cannot be resolved), ``null`` for anything else, which is pressed, not
#: followed.
LINKS_JS = (
    "(() => {"
    + _LIB_JS
    + _REACH_JS
    + """
    const target = (el) => {
        if (el.localName !== 'a') return null;
        if (typeof el.href === 'string') return el.href;
        try {
            return new URL(el.href.baseVal, el.baseURI).href;
        } catch (e) {
            return '';
        }
    };
    return reach.map((el, index) => ({
        index,
        text: textOf(el),
        label: clean(el.getAttribute('aria-label')),
        title: clean(el.getAttribute('title')),
        href: target(el),
    }));
})()"""
)


def _find_link_js(record: dict[str, object]) -> str:
    """The control a :data:`LINKS_JS` record described, or ``null`` when the page
    changed under it (the same index must still carry the same text)."""
    index, text = int(str(record["index"])), json.dumps(str(record["text"]))
    return (
        "(() => {"
        + _LIB_JS
        + _REACH_JS
        + f"const el = reach[{index}]; return el && textOf(el) === {text} ? el : null;"
        + "})()"
    )


def _find_js(kind: str) -> str:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    picked = "usernames()[0]" if kind == "username" else "passwords[0]"
    return "(() => {" + _LIB_JS + f"return {picked} || null; }})()"


def _frames(tree: cdp.page.FrameTree, *, everything: bool) -> list[cdp.page.FrameId]:
    """The main frame first, then its direct children; every frame when
    ``everything``."""
    ids = [tree.frame.id_]
    for child in tree.child_frames or []:
        ids.extend(_frames(child, everything=True) if everything else [child.frame.id_])
    return ids


async def _frame_ids(tab: Tab, *, everything: bool = False) -> list[cdp.page.FrameId]:
    return _frames(await tab.send(cdp.page.get_frame_tree()), everything=everything)


async def _world(
    tab: Tab, frame_id: cdp.page.FrameId
) -> cdp.runtime.ExecutionContextId | None:
    """The isolated world of ``frame_id``, or ``None`` when Chrome will not give
    one (the frame went away, or it lives in another process)."""
    try:
        return await page_natives.frame_world(tab, frame_id)
    except Exception as error:  # noqa: BLE001  PERMANENT(a frame that has gone or lives elsewhere reads as absent)
        debug_logger.log_debug(
            "login_form", "_world", f"no world for a frame: {type(error).__name__}"
        )
        return None


#: Chrome's answer to an evaluation in an execution context that no longer exists.
_NO_CONTEXT_CODE = -32000
_NO_CONTEXT_TEXT = "context with specified id"
#: Tries for one evaluation when its context vanishes under it, and the wait between.
CONTEXT_TRIES = 3
CONTEXT_RETRY_S = 0.1


def _context_vanished(error: ProtocolException) -> bool:
    return error.code == _NO_CONTEXT_CODE and _NO_CONTEXT_TEXT in (error.message or "")


async def _evaluate(
    tab: Tab, frame_id: cdp.page.FrameId, expression: str, *, by_value: bool
) -> cdp.runtime.RemoteObject | None:
    """Evaluate ``expression`` in the isolated world of ``frame_id``; ``None`` when
    the frame has no world, or the script threw.

    A page that navigates (a single-page login moving to its next step, a redirect)
    destroys the world between "get the world" and "evaluate in it": Chrome answers
    ``-32000 Cannot find context with specified id``, which nodriver raises. The
    world is asked for again, up to :data:`CONTEXT_TRIES` times, because the new
    document has a new one; a frame that still has none then reads as absent, the
    same as a frame that went away. Any other protocol error is raised."""
    for attempt in range(CONTEXT_TRIES):
        world = await _world(tab, frame_id)
        if world is None:
            return None
        try:
            result, thrown = await tab.send(
                cdp.runtime.evaluate(
                    expression,
                    context_id=world,
                    return_by_value=by_value,
                    user_gesture=False,
                )
            )
        except ProtocolException as error:
            if not _context_vanished(error):
                raise
            if attempt < CONTEXT_TRIES - 1:
                await asyncio.sleep(CONTEXT_RETRY_S)
            continue
        return None if thrown is not None else result
    return None


async def probe(tab: Tab, frame_id: str | None = None) -> dict[str, bool]:
    """What the sealed tab is showing: ``{"username", "password", "otp",
    "password_has_value"}``.

    With ``frame_id`` that one frame; without, the top document and its direct
    child frames together (a flag is true when any of them has it)."""
    frames = [cdp.page.FrameId(frame_id)] if frame_id else await _frame_ids(tab)
    answer = dict.fromkeys(PROBE_KEYS, False)
    for frame in frames:
        result = await _evaluate(tab, frame, PROBE_JS, by_value=True)
        if result is not None and isinstance(result.value, dict):
            for key in answer:
                answer[key] = answer[key] or result.value.get(key) is True
    return answer


async def find_field(tab: Tab, kind: str) -> tuple[Element, str] | None:
    """The visible ``kind`` (``"username"`` or ``"password"``) field as
    ``(element, frame_id)``, or ``None``. The top document first, then each
    direct child frame."""
    script = _find_js(kind)
    for frame in await _frame_ids(tab):
        result = await _evaluate(tab, frame, script, by_value=False)
        if result is None or result.object_id is None or result.subtype == "null":
            continue
        node = await tab.send(cdp.dom.describe_node(object_id=result.object_id))
        return nodriver_element.create(node, tab), str(frame)
    return None


async def link_records(tab: Tab) -> list[dict[str, object]]:
    """What the top document offers to press (see :data:`LINKS_JS`); empty when the
    page has no world to ask (it is navigating)."""
    top = (await _frame_ids(tab))[0]
    result = await _evaluate(tab, top, LINKS_JS, by_value=True)
    rows = None if result is None else result.value
    return (
        [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    )


async def link_element(tab: Tab, record: dict[str, object]) -> Element | None:
    """The control ``record`` (from :func:`link_records`) described, or ``None``."""
    top = (await _frame_ids(tab))[0]
    result = await _evaluate(tab, top, _find_link_js(record), by_value=False)
    if result is None or result.object_id is None or result.subtype == "null":
        return None
    node = await tab.send(cdp.dom.describe_node(object_id=result.object_id))
    return nodriver_element.create(node, tab)


_SIGN_IN = re.compile(
    r"\b(sign[\s-]?in|log[\s-]?in|logon|se connecter|connexion|identifiez-vous|"
    r"ouvrir une session|iniciar sesi[oó]n|inicia sesi[oó]n|acceder|ingresar|entrar|"
    r"iniciar sess[aã]o|anmelden|einloggen|anmeldung|accedi|accesso|inloggen|"
    r"aanmelden)\b",
    re.IGNORECASE,
)
_ACCOUNT = re.compile(r"\b(account|compte|cuenta|konto|conta)\b", re.IGNORECASE)
#: Never a way in: leaving, or signing in elsewhere (a button for another provider).
_SIGN_OUT = r"sign[\s-]?out|log[\s-]?out|d[ée]connexion|cerrar sesi[oó]n|abmelden"
_SIGNING_OUT = re.compile(_SIGN_OUT, re.IGNORECASE)
_NOT_A_WAY_IN = re.compile(
    _SIGN_OUT + r"|(sign|log)[\s-]?in (with|using)|continue (with|using)|"
    r"(avec|con|mit) (google|apple|facebook|microsoft|github)",
    re.IGNORECASE,
)
#: A way to join, not to enter: it lowers a score, it does not cancel a "sign in".
_JOIN = re.compile(
    r"sign[\s-]?up|register|create (an )?account|subscribe|newsletter|forgot|"
    r"inscri|cr[ée]er un compte|registrar|crear cuenta|registrieren",
    re.IGNORECASE,
)
_HREF_SIGN_IN = re.compile(
    r"sign[-_]?in|log[-_]?in|logon|connexion|/session/new", re.IGNORECASE
)
_HREF_ACCOUNT = re.compile(r"/accounts?\b|/auth\b", re.IGNORECASE)
_SHORT = 24
_SCORES = {
    "text": 100,
    "short": 10,
    "label": 90,
    "href": 60,
    "account": 20,
    "join": -40,
}


def _score(record: dict[str, object]) -> int:
    text, label, title = (
        str(record.get(field) or "") for field in ("text", "label", "title")
    )
    hint, everything = f"{label} {title}", f"{text} {label} {title}"
    if _NOT_A_WAY_IN.search(everything):
        return 0
    score = 0
    if _SIGN_IN.search(text):
        score += _SCORES["text"] + (_SCORES["short"] if len(text) <= _SHORT else 0)
    if _SIGN_IN.search(hint):
        score += _SCORES["label"]
    elif _ACCOUNT.search(everything):
        score += _SCORES["account"]
    href = str(record.get("href") or "")
    if _HREF_SIGN_IN.search(href):
        score += _SCORES["href"]
    elif _HREF_ACCOUNT.search(href):
        score += _SCORES["account"] // 2
    if score and _JOIN.search(everything):
        score += _SCORES["join"]
    return score


def offers_sign_in(records: list[dict[str, object]]) -> bool:
    """Whether any control of the page says "sign in" (:func:`link_records`): the
    question after a sign-in, where only a page that offers none may count as signed
    in. Wider than :func:`rank_links` on purpose, which leaves out "sign in with
    Google" (not a way to the form) and counts "Account" (a way, for a signed-in
    page too): here a "sign in" in ANY wording, with any target, is an offer; only
    a sign-out control is not. An icon with no words counts by where it leads."""
    for record in records:
        words = " ".join(
            str(record.get(field) or "") for field in ("text", "label", "title")
        )
        if _SIGN_IN.search(words) and not _SIGNING_OUT.search(words):
            return True
        if not words.strip() and _HREF_SIGN_IN.search(str(record.get("href") or "")):
            return True
    return False


def rank_links(
    records: list[dict[str, object]], allowed: Callable[[str], bool]
) -> list[dict[str, object]]:
    """The records that look like a way to a sign-in form, likeliest first (ties in
    document order). An anchor is kept only when its target passes ``allowed`` (the
    caller's host gate), and one whose target could not be resolved is dropped; a
    ``javascript:`` anchor has no target and is kept like a button, whose press is
    judged by where the tab then is."""

    def reachable(record: dict[str, object]) -> bool:
        href = record.get("href")
        if href is None:
            return True
        if not isinstance(href, str) or not href:
            return False
        return href.lower().startswith("javascript:") or allowed(href)

    scored = [(_score(record), record) for record in records if reachable(record)]
    ranked = sorted(
        (pair for pair in scored if pair[0] > 0),
        key=lambda pair: (-pair[0], int(str(pair[1].get("index", 0)))),
    )
    return [record for _points, record in ranked]


async def form_action(tab: Tab, kind: str, frame_id: str) -> str | None:
    """Where the form around the visible ``kind`` field of ``frame_id`` submits to,
    as an absolute URL the browser resolved, or ``None`` when that field is in no
    form (or is gone)."""
    picked = "usernames()[0]" if kind == "username" else "passwords[0]"
    script = "(() => {" + _LIB_JS + _ACTION_JS + f"return form({picked}); }})()"
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    result = await _evaluate(tab, cdp.page.FrameId(frame_id), script, by_value=True)
    value = None if result is None else result.value
    return value if isinstance(value, str) else None


async def wait_for_frame(tab: Tab, frame_id: str) -> None:
    """Return once ``frame_id`` has produced a frame (two animation frames), or after
    :data:`FRAME_WAIT_S`. Best effort: it never raises.

    The first key sent to a tab opened behind another one is dropped, even after
    its page already reads ``visible`` and focused (focus emulation): measured in a
    headed Chrome 158, the first character of the first field was lost in about
    one load in three, and never once a frame had been produced. A frame is the
    page's own sign that its widget is live. A page that never makes one (its
    window cannot paint) costs the bound and then fails toward "did not take the
    text" (:func:`holds`), never toward a wrong submit."""
    world = await _world(tab, cdp.page.FrameId(frame_id))
    if world is None:
        return
    script = (
        "new Promise((done) => requestAnimationFrame("
        "() => requestAnimationFrame(() => done(true))))"
    )
    with contextlib.suppress(Exception):
        async with asyncio.timeout(FRAME_WAIT_S):
            await tab.send(
                cdp.runtime.evaluate(
                    script, context_id=world, await_promise=True, user_gesture=False
                )
            )


async def holds(element: Element, length: int) -> bool:
    """Whether ``element`` holds exactly ``length`` characters (code points, as
    Python counts them). Answers a boolean: the text is never read out of the page,
    so a dropped key is caught without the value leaving it."""
    script = f"(e) => [...(e.value || '')].length === {int(length)}"
    return (await element.apply(script)) is True


async def clear_passwords(tab: Tab) -> None:
    """Set every password input of every frame to ``""``. Best effort per frame:
    a frame that has gone is skipped, which leaves nothing to clear in it."""
    for frame in await _frame_ids(tab, everything=True):
        try:
            await _evaluate(tab, frame, _CLEAR_JS, by_value=True)
        except Exception as error:  # noqa: BLE001  PERMANENT(clearing is best effort; the tab is closed next)
            debug_logger.log_debug(
                "login_form",
                "clear_passwords",
                f"a frame could not be cleared: {type(error).__name__}",
            )


__all__ = [
    "KINDS",
    "PROBE_JS",
    "PROBE_KEYS",
    "clear_passwords",
    "find_field",
    "form_action",
    "holds",
    "link_element",
    "link_records",
    "probe",
    "rank_links",
    "wait_for_frame",
]
