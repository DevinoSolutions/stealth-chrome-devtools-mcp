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
type into). A child frame that Chrome serves from another process (a cross-site
iframe is one, whatever ``--disable-features`` says: measured on Chrome 158) is not in
the tab's frame tree at all: it is a target of its own, so it is listed from
``Target.getTargets`` (its ``parentFrameId`` must be the top frame), attached to ONCE
(flattened, over the tab's own connection; the session is kept on the tab and detached
by :func:`clear_passwords`), and every read, evaluation and keystroke below reaches it
through that session. Keys need no session: after the field is focused in its own
frame Chrome routes the page's key events there (measured). No domain is enabled in
the session (nodriver hands a child session's events to the tab's handlers).
:func:`clear_passwords` walks EVERY frame, because clearing is the safe direction.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from typing import TYPE_CHECKING, NamedTuple, TypeVar

from nodriver import cdp
from nodriver.core import element as nodriver_element
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import login_signout, page_natives
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from nodriver import Tab
    from nodriver.core.element import Element

_T = TypeVar("_T")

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

#: The smallest box (CSS px, each way) of an input a person could use: a 1 px field is
#: a trap, never a field.
MIN_BOX_PX = 8

#: The shared helpers every script below starts with. Everything is read through
#: the isolated world's own prototypes, and nothing leaves the page except booleans
#: and (for :func:`find_field`) one node reference.
_LIB_JS = (
    "const MIN_BOX = "
    + str(MIN_BOX_PX)
    + ";"
    + """
const visible = (el) => {
    if (el.disabled) return false;
    if (el.getClientRects().length === 0) return false;
    const box = el.getBoundingClientRect();
    if (box.width <= 0 || box.height <= 0) return false;
    const style = getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden';
};
// Why a person could NOT use this input, or '' when one could (T-22231). A fraud
// vendor plants inputs a bot fills and a person never sees (a password box off the
// screen, at opacity 0, clipped to a point, behind another element): typing the real
// password into one flags the account and hands the password to the vendor. So an
// input counts only when it has a real box, is not hidden by any ancestor, can be
// scrolled into view and is not covered (the point at its centre hits it, a part of
// it or its label).
const why = (el) => {
    if (el.disabled) return 'disabled';
    if (el.getClientRects().length === 0) return 'no-box';
    const box = el.getBoundingClientRect();
    if (box.width <= 0 || box.height <= 0) return 'no-box';
    const own = getComputedStyle(el);
    if (own.display === 'none') return 'display';
    if (own.visibility !== 'visible') return 'visibility';
    if (box.width < MIN_BOX || box.height < MIN_BOX) return 'tiny';
    if (el.getAttribute('tabindex') === '-1') return 'tabindex';
    let [left, top, right, bottom] = [box.left, box.top, box.right, box.bottom];
    let fixed = false;
    for (let up = el; up; up = up.parentElement) {
        const style = up === el ? own : getComputedStyle(up);
        if (up.getAttribute('aria-hidden') === 'true' || up.inert) return 'aria-hidden';
        if (parseFloat(style.opacity) < 0.05) return 'opacity';
        if (style.position === 'fixed') fixed = true;
        if (/rect\\(\\s*0(px)?[ ,]+0(px)?[ ,]+0(px)?[ ,]+0(px)?\\s*\\)/.test(style.clip)
            || /inset\\(\\s*(5\\d|[6-9]\\d|100)(\\.\\d+)?%/.test(style.clipPath)) {
            return 'clipped';
        }
        const edge = up === document.body || up === document.documentElement;
        const clipX = style.overflowX !== 'visible';
        const clipY = style.overflowY !== 'visible';
        if (!edge && up !== el && (clipX || clipY)) {
            const at = up.getBoundingClientRect();
            if (clipX) {
                left = Math.max(left, at.left);
                right = Math.min(right, at.right);
            }
            if (clipY) {
                top = Math.max(top, at.top);
                bottom = Math.min(bottom, at.bottom);
            }
        }
    }
    if (right - left < MIN_BOX || bottom - top < MIN_BOX) return 'clipped';
    const [dx, dy] = fixed ? [0, 0] : [scrollX, scrollY];
    if (right + dx <= 0 || bottom + dy <= 0) return 'offscreen';
    if (fixed && (left >= innerWidth || top >= innerHeight)) return 'offscreen';
    // The positive direction (a decoy at left:5000px): past the end of the page, or
    // past the window when the page's root clips what lies there (overflow hidden/clip
    // on html is a root clip: nothing past the window can be scrolled to; on body it is
    // one only when html's own overflow is visible, which is when body's goes to the
    // viewport, else html scrolls and body clips only itself).
    if (!fixed) {
        const root = document.documentElement;
        const clips = (v) => v === 'hidden' || v === 'clip';
        const [html, body] = [getComputedStyle(root), getComputedStyle(document.body)];
        const rootX = clips(html.overflowX)
            || (html.overflowX === 'visible' && clips(body.overflowX));
        const rootY = clips(html.overflowY)
            || (html.overflowY === 'visible' && clips(body.overflowY));
        if (left + dx >= Math.max(root.scrollWidth, innerWidth)
            || top + dy >= Math.max(root.scrollHeight, innerHeight)) {
            return 'offscreen';
        }
        if ((rootX && left >= innerWidth) || (rootY && top >= innerHeight)) {
            return 'offscreen';
        }
    }
    const [x, y] = [(left + right) / 2, (top + bottom) / 2];
    if (x >= 0 && y >= 0 && x < innerWidth && y < innerHeight) {
        const hit = document.elementFromPoint(x, y);
        if (hit && hit !== el && !el.contains(hit)
            && !Array.from(el.labels || []).some((label) => label.contains(hit))) {
            return 'covered';
        }
    }
    return '';
};
const allInputs = Array.from(document.querySelectorAll('input'));
const inputs = allInputs.filter((el) => why(el) === '');
const autocomplete = (el) => (el.getAttribute('autocomplete') || '').toLowerCase();
const says = (el, token) => autocomplete(el).split(/\\s+/).includes(token);
const isOtp = (el) => {
    if (says(el, 'one-time-code')) return true;
    const mode = (el.getAttribute('inputmode') || '').toLowerCase();
    return mode === 'numeric' && el.maxLength > 0 && el.maxLength <= 8;
};
// Of several usable password fields the likelier real one first: one the page says
// is the current password, then one whose form has a submit button a person can see.
// THE one definition of "a control that submits its form" (the browser's own reading:
// a button whose type is submit, which an absent or unknown type is, or an input of
// type submit or image); the form's controls below and ``submitsForm`` all use it.
const isSubmit = (el) => el.localName === 'button' ? el.type === 'submit'
    : el.localName === 'input' && (el.type === 'submit' || el.type === 'image');
// The submit controls a form OWNS, in tree order (the first is the default button
// implicit submission clicks, so what Enter submits and where): a control's ``form``
// is its owner, whether it is nested in the form or tied to it by ``form=``, and is
// the OTHER form (or none) for a nested control that names one. ``form.elements``
// would leave out an ``<input type=image>``.
const submitters = (form) => Array.from(document.querySelectorAll('button, input'))
    .filter((el) => el.form === form && isSubmit(el));
const submits = (el) => !!el.form && submitters(el.form).some(visible);
const passwords = inputs.filter((el) => el.type === 'password').sort((a, b) =>
    (says(b, 'current-password') - says(a, 'current-password'))
    || (submits(b) - submits(a)));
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
)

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

#: What the inputs of one document are, for a person who needs to know why none was
#: used: ``{"total", "usable": {kind: n}, "hidden": {reason: n}}`` with kind one of
#: ``username``, ``password``, ``otp``, ``other`` (never a value, a name or an id), or
#: ``{"error": name}`` when the script itself failed. An input that is aria-hidden or
#: covered while a dialog (a consent banner, a modal) is open over the page and does
#: not hold it reads ``under-dialog``: the people who must act are told to close it.
#: Only the REPORT changes: such an input is still never typed into (``why``).
_SURVEY_JS = (
    "(() => { try {"
    + _LIB_JS
    + """
    const out = {total: 0, title: String(document.title || ''), usable: {}, hidden: {}};
    const dialogs = Array.from(document.querySelectorAll(
        '[role=dialog], [role=alertdialog], [aria-modal=true], dialog[open]'
    )).filter((d) => !d.hidden && getComputedStyle(d).display !== 'none'
        && getComputedStyle(d).visibility === 'visible');
    for (const el of allInputs) {
        if (el.type === 'hidden') continue;
        out.total += 1;
        let reason = why(el);
        if ((reason === 'aria-hidden' || reason === 'covered')
            && dialogs.some((d) => !d.contains(el))) {
            reason = 'under-dialog';
        }
        const kind = el.type === 'password' ? 'password'
            : isOtp(el) ? 'otp' : textual(el) ? 'username' : 'other';
        const bucket = reason === '' ? out.usable : out.hidden;
        const key = reason === '' ? kind : reason;
        bucket[key] = (bucket[key] || 0) + 1;
    }
    return out;
} catch (e) { return {error: String(e && e.name || 'error')}; } })()"""
)

#: The text of the errors a page is SHOWING (``errors()``), first three, as one string:
#: the page's own words, which the caller scrubs and cuts.
_ERROR_TEXT_JS = (
    "(() => {"
    + _LIB_JS
    + """
    return errors().slice(0, 3)
        .map((el) => (el.innerText || '').trim()).filter(Boolean).join(' | ');
})()"""
)

#: Sets every password input to ``''`` (visible or not), answers how many it found.
_CLEAR_JS = """(() => {
    const all = Array.from(document.querySelectorAll('input[type=password]'));
    for (const el of all) el.value = '';
    return all.length;
})()"""


#: Where the form around a field would send what is typed in it: the default
#: button's ``formaction`` when it has one (implicit submission, which is what Enter
#: does, clicks that button: the first submit control the form OWNS in tree order,
#: nested in it or tied to it by ``form=``; a disabled one included, since a page
#: that enables it would send there), else the form's own ``action``, both RESOLVED
#: against the document by the browser. ``null`` for a field in no form (a script
#: submits those).
_ACTION_JS = """const form = (target) => {
    if (!target || !target.form) return null;
    const fallback = submitters(target.form)[0];
    return fallback && fallback.hasAttribute('formaction')
        ? fallback.formAction : target.form.action;
};"""


#: The controls a person would press to reach a sign-in form, in document order, as the
#: browser's own isolated world sees them. ``reach`` is shared by both scripts below.
_REACH_JS = """
const reach = Array.from(document.querySelectorAll(
    'a[href], button, [role=button], [role=link], '
    + 'input[type=submit], input[type=button]'
)).filter((el) => why(el) === '').slice(0, 200);
const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
const textOf = (el) => clean(el.innerText || el.value);
// The control a press of ``el`` activates: ``el`` itself when it is a form control,
// else the nearest enclosing button, else the control a label points at, else ``el``
// (the browser does the same: a submit input inside a label is its own control).
const activated = (el) => {
    if (['button', 'input', 'select', 'textarea'].includes(el.localName)) return el;
    const button = el.closest('button');
    if (button) return button;
    const label = el.closest('label');
    return (label && label.control) || el;
};
// A form a person is meant to fill, or that the browser would turn back: it holds a
// password field, or an empty required one (the browser's own ``valueMissing``;
// ``checkValidity`` fires events). An optional email box alone does not count.
const wantsFilling = (form) => passwords.some((el) => el.form === form)
    || Array.from(form.elements).some(
        (el) => el.willValidate && el.validity.valueMissing);
// Pressing ``el`` would submit such a form (T-24029): the activated control submits
// (``isSubmit``), in the form by nesting or by form=. An anchor with an href activates
// itself, never the button or label around it. A form with nothing to fill (a button
// used as a link, a page-wide form with only optional boxes) is a way to the sign-in
// form like any other control.
const submitsForm = (el) => {
    if (el.localName === 'a' && el.hasAttribute('href')) return false;
    const control = activated(el);
    return !!control.form && isSubmit(control) && wantsFilling(control.form);
};
"""

#: Answers a list of ``{"index", "text", "label", "title", "href", "submits"}``;
#: ``submits`` is true for a control that submits a form (never ranked, never pressed:
#: :func:`rank_links`, :func:`link_element`; still an offer to sign in for
#: :func:`offers_sign_in`); ``href`` is the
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
        submits: submitsForm(el),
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
        + f"const el = reach[{index}]; "
        + f"return el && !submitsForm(el) && textOf(el) === {text} ? el : null;"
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


#: The attribute of a tab that holds ``{frame id: session id}`` for the child frames
#: Chrome serves from another process (a nodriver ``Tab`` cannot be a dict key).
_SESSIONS = "_login_frame_sessions"


def _sessions(tab: Tab) -> dict[str, str]:
    held = getattr(tab, _SESSIONS, None)
    if not isinstance(held, dict):
        held = {}
        with contextlib.suppress(AttributeError):  # a tab that takes no attribute
            setattr(tab, _SESSIONS, held)  # then each ask attaches again
    return held


def session_of(tab: Tab, frame_id: str) -> str | None:
    """The session of ``frame_id`` when another process serves it, else ``None``."""
    return _sessions(tab).get(str(frame_id))


async def _remote_frames(tab: Tab, main: cdp.page.FrameId) -> list[cdp.page.FrameId]:
    """The direct child frames of ``main`` that live in another process, each
    attached to (once). A frame that cannot be attached to reads as absent."""
    held = _sessions(tab)
    try:
        targets = await tab.send(cdp.target.get_targets())
    except Exception as error:  # noqa: BLE001  PERMANENT(a browser that will not list targets has no other-process frame to read)
        debug_logger.log_debug(
            "login_form", "_remote_frames", f"no target list: {type(error).__name__}"
        )
        return []
    live = [
        str(info.target_id)
        for info in targets
        if info.type_ == "iframe" and str(info.parent_frame_id) == str(main)
    ]
    for gone in set(held) - set(live):
        del held[gone]
    frames = []
    for target in live:
        if target not in held:
            try:
                held[target] = str(
                    await tab.send(
                        cdp.target.attach_to_target(
                            cdp.target.TargetID(target), flatten=True
                        )
                    )
                )
            except Exception as error:  # noqa: BLE001  PERMANENT(a frame that will not be attached to reads as absent)
                debug_logger.log_debug(
                    "login_form",
                    "_remote_frames",
                    f"a frame was not attached to: {type(error).__name__}",
                )
                continue
        frames.append(cdp.page.FrameId(target))
    return frames


async def _frame_ids(tab: Tab, *, everything: bool = False) -> list[cdp.page.FrameId]:
    """The frames of the tab, then the direct children Chrome serves from another
    process (:func:`session_of` is not ``None`` for those)."""
    tree = await tab.send(cdp.page.get_frame_tree())
    return [
        *_frames(tree, everything=everything),
        *await _remote_frames(tab, tree.frame.id_),
    ]


async def frame_count(tab: Tab) -> int:
    """How many direct child frames the top document has (a frame of another process
    counts)."""
    return len(await _frame_ids(tab)) - 1


async def remote_frame_url(tab: Tab, frame_id: str) -> str:
    """The URL Chrome reports for ``frame_id`` when it lives in another process (a
    target's own URL, never page script), or ``""``."""
    for info in await tab.send(cdp.target.get_targets()):
        if str(info.target_id) == str(frame_id):
            return str(info.url or "")
    return ""


async def _world(
    tab: Tab, frame_id: cdp.page.FrameId
) -> cdp.runtime.ExecutionContextId | None:
    """The isolated world of ``frame_id``, or ``None`` when Chrome will not give
    one (the frame went away, or it lives in another process)."""
    try:
        return await page_natives.frame_world(
            tab, frame_id, session_of(tab, str(frame_id))
        )
    except Exception as error:  # noqa: BLE001  PERMANENT(a frame that has gone reads as absent)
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


#: Chrome's answer to a command sent in a session whose frame has gone.
_NO_SESSION_CODE = -32001


def _session_gone(error: ProtocolException, session: str | None) -> bool:
    return session is not None and error.code == _NO_SESSION_CODE


async def _send(
    tab: Tab,
    command: Generator[dict[str, object], dict[str, object], _T],
    session: str | None,
) -> _T:
    """``command`` on ``tab``, or on the flattened ``session`` of one of its frames
    that lives in another process (sent over ``tab``'s own connection)."""
    if session is None:
        return await tab.send(command)
    return await tab.send(command, sessionId=session)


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
            result, thrown = await _send(
                tab,
                cdp.runtime.evaluate(
                    expression,
                    context_id=world,
                    return_by_value=by_value,
                    user_gesture=False,
                ),
                session_of(tab, str(frame_id)),
            )
        except ProtocolException as error:
            if _session_gone(error, session_of(tab, str(frame_id))):
                return None
            if not _context_vanished(error):
                raise
            if attempt < CONTEXT_TRIES - 1:
                await asyncio.sleep(CONTEXT_RETRY_S)
            continue
        return None if thrown is not None else result
    return None


async def _allowed_frames(
    tab: Tab, allowed: Callable[[str], bool]
) -> list[cdp.page.FrameId]:
    """The top document, and the child frames whose URL (the browser's, never page
    script) passes ``allowed``."""
    tree = await tab.send(cdp.page.get_frame_tree())
    urls = {
        str(child.frame.id_): str(child.frame.url or "")
        for child in tree.child_frames or []
    }
    kept = []
    for frame in await _frame_ids(tab):
        name = str(frame)
        if name == str(tree.frame.id_) or allowed(
            urls.get(name) or await remote_frame_url(tab, name)
        ):
            kept.append(frame)
    return kept


async def probe(
    tab: Tab,
    frame_id: str | None = None,
    allowed: Callable[[str], bool] | None = None,
) -> dict[str, bool]:
    """What the sealed tab is showing: ``{"username", "password", "otp",
    "password_has_value"}``.

    With ``frame_id`` that one frame; without, the top document and its direct
    child frames together (a flag is true when any of them has it). With ``allowed``
    only the child frames whose URL passes it count: a form in a third party's frame
    (a widget, an ad) is not "the login form came back"."""
    if frame_id:
        frames = [cdp.page.FrameId(frame_id)]
    elif allowed is not None:
        frames = await _allowed_frames(tab, allowed)
    else:
        frames = await _frame_ids(tab)
    answer = dict.fromkeys(PROBE_KEYS, False)
    for frame in frames:
        result = await _evaluate(tab, frame, PROBE_JS, by_value=True)
        if result is not None and isinstance(result.value, dict):
            for key in answer:
                answer[key] = answer[key] or result.value.get(key) is True
    return answer


class FrameSurvey(NamedTuple):
    """What one frame held when no form was found: ``url`` (the browser's, never page
    script), ``top`` (the page itself, not a child frame), ``world`` (whether it could
    be read at all) and ``answer`` (:data:`_SURVEY_JS`'s, ``None`` without a world)."""

    url: str
    top: bool
    world: bool
    answer: dict[str, object] | None


async def survey(tab: Tab) -> list[FrameSurvey]:
    """The top document and its direct child frames, each with what its inputs were
    (:data:`_SURVEY_JS`): the answer to "why was no form found"."""
    tree = await tab.send(cdp.page.get_frame_tree())
    urls = {str(tree.frame.id_): str(tree.frame.url or "")}
    for child in tree.child_frames or []:
        urls[str(child.frame.id_)] = str(child.frame.url or "")
    found = []
    for frame in await _frame_ids(tab):
        name = str(frame)
        url = urls.get(name) or await remote_frame_url(tab, name)
        result = await _evaluate(tab, frame, _SURVEY_JS, by_value=True)
        answer = result.value if result is not None else None
        found.append(
            FrameSurvey(
                url,
                name == str(tree.frame.id_),
                result is not None,
                answer if isinstance(answer, dict) else None,
            )
        )
    return found


async def error_text(tab: Tab) -> str:
    """The visible error or alert text of the page and its frames (the page's own
    words; the caller scrubs it), or ``""``."""
    found = []
    for frame in await _frame_ids(tab):
        result = await _evaluate(tab, frame, _ERROR_TEXT_JS, by_value=True)
        if result is not None and isinstance(result.value, str) and result.value:
            found.append(result.value)
    return " | ".join(found)


def score(record: dict[str, object]) -> int:
    """How much a control looks like a way to a sign-in form (:func:`rank_links`)."""
    return _score(record)


async def find_field(tab: Tab, kind: str) -> tuple[Element, str] | None:
    """The visible ``kind`` (``"username"`` or ``"password"``) field as
    ``(element, frame_id)``, or ``None``. The top document first, then each
    direct child frame (the ones of another process last)."""
    script = _find_js(kind)
    for frame in await _frame_ids(tab):
        result = await _evaluate(tab, frame, script, by_value=False)
        if result is None or result.object_id is None or result.subtype == "null":
            continue
        session = session_of(tab, str(frame))
        if session is not None:
            return RemoteField(tab, session, result.object_id), str(frame)
        node = await tab.send(cdp.dom.describe_node(object_id=result.object_id))
        return nodriver_element.create(node, tab), str(frame)
    return None


class RemoteField:
    """The two things the login does to a field, for one in a frame of another
    process: ``focus()`` it and ``apply()`` a page-side comparison to it. Both run in
    the frame's own session; the keys themselves go through the tab
    (:func:`text_entry.type_characters`), which Chrome routes to the focused frame."""

    def __init__(
        self, tab: Tab, session: str, object_id: cdp.runtime.RemoteObjectId
    ) -> None:
        self._tab, self._session, self._object_id = tab, session, object_id

    async def focus(self) -> None:
        """``DOM.focus`` in the frame's session: the field's own ``focus()`` does not
        take in a sandboxed frame (measured: ``activeElement`` stays on the body and
        the keys that follow are lost), and this does."""
        await _send(self._tab, cdp.dom.focus(object_id=self._object_id), self._session)

    async def apply(self, script: str) -> object:
        """``script`` is ``"(e) => ..."``, as :meth:`Element.apply` takes it."""
        answer, thrown = await _send(
            self._tab,
            cdp.runtime.call_function_on(
                f"function() {{ return ({script})(this); }}",
                object_id=self._object_id,
                return_by_value=True,
                silent=True,
                user_gesture=False,
            ),
            self._session,
        )
        return None if thrown is not None else answer.value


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
_NOT_A_WAY_IN = re.compile(
    login_signout.SIGN_OUT + r"|(sign|log)[\s-]?in (with|using)|continue (with|using)|"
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


def offers_sign_in(
    records: list[dict[str, object]], allowed: Callable[[str], bool] | None = None
) -> bool:
    """Whether any control of the page says "sign in" (:func:`link_records`): the
    question after a sign-in, where only a page that offers none may count as signed
    in. Wider than :func:`rank_links` on purpose, which leaves out "sign in with
    Google" (not a way to the form) and counts "Account" (a way, for a signed-in
    page too): here a "sign in" in ANY wording, with any target, is an offer; only
    a sign-out control is not. A control counts by where it leads too, whatever
    its words say ("ログイン" -> /login), unless the page has a sign-out control
    (``login_signout.has_sign_out``, given ``allowed``): a signed-in page, whose
    "Switch Accounts" -> /ap/signin is not a way in."""
    rows = _rows(records)
    signed_in = login_signout.has_sign_out(records, allowed)
    for words, href in rows:
        if _SIGN_IN.search(words) and not login_signout.SIGNING_OUT.search(words):
            return True
        if not signed_in and _HREF_SIGN_IN.search(href):
            return True
    return False


def _rows(records: list[dict[str, object]]) -> list[tuple[str, str]]:
    return [
        (
            " ".join(str(r.get(f) or "") for f in ("text", "label", "title")),
            str(r.get("href") or ""),
        )
        for r in records
    ]


def rank_links(
    records: list[dict[str, object]], allowed: Callable[[str], bool]
) -> list[dict[str, object]]:
    """The records that look like a way to a sign-in form, likeliest first (ties in
    document order). An anchor is kept only when its target passes ``allowed`` (the
    caller's host gate), and one whose target could not be resolved is dropped; a
    ``javascript:`` anchor has no target and is kept like a button, whose press is
    judged by where the tab then is. A record marked ``submits`` is never
    one, whatever it says (T-24029): pressing it (its enclosing button, or the control
    its label points at) would submit a form that holds a password or a username/email
    field or an empty required one, so the fields go as they are (``LINKS_JS``). A
    submit control of any other form (a button used as a link) is ranked as usual."""

    def reachable(record: dict[str, object]) -> bool:
        if record.get("submits") is True:  # pressing it submits a form, whoever's words
            return False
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
            await _send(
                tab,
                cdp.runtime.evaluate(
                    script, context_id=world, await_promise=True, user_gesture=False
                ),
                session_of(tab, frame_id),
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
    await _detach_all(tab)


async def _detach_all(tab: Tab) -> None:
    """Detach every session :func:`_remote_frames` attached (best effort: the tab is
    closed next, and a session dies with its target)."""
    held = _sessions(tab)
    for frame, session in list(held.items()):
        del held[frame]
        with contextlib.suppress(Exception):
            await tab.send(
                cdp.target.detach_from_target(session_id=cdp.target.SessionID(session))
            )


__all__ = [
    "KINDS",
    "PROBE_JS",
    "PROBE_KEYS",
    "FrameSurvey",
    "RemoteField",
    "clear_passwords",
    "error_text",
    "find_field",
    "form_action",
    "frame_count",
    "holds",
    "link_element",
    "link_records",
    "probe",
    "rank_links",
    "remote_frame_url",
    "score",
    "session_of",
    "survey",
    "wait_for_frame",
]
