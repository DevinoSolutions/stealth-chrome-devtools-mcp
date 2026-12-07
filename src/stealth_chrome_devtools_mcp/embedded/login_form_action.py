"""Where the form around a field sends what is typed in it (T-24770).

The sealed login asks this before it types into a field, and again right before it
presses Enter (after the username of a first step, and after the password), and refuses
when the answer is not a host the login allows. So the answer has to be the one the
browser acts on, and "I could not tell" must never read as "nowhere".

Enter in a field clicks the form's DEFAULT BUTTON: the first submit control, in tree
order, that the form OWNS (nested in it, or tied to it by ``form=``; a nested control
that names another form is that form's). That button's ``formaction`` is where the
request goes when it has one, else the form's ``action``; both are resolved by the
browser (an absent or empty one is the document's own address, a relative one is
resolved against ``<base href>``). A disabled default button sends nothing, but a page
that enables it would send there, so it is named all the same.

**The element asked about is the one that is typed into.** The answer is read from the
very field :func:`login_form.find_field` returned (its isolated-world handle), never
from a fresh pick of "the first password field": a page whose fields change order
between two picks (a blinking button changes which form ``passwords[0]`` is) would
otherwise have the gate judge one form and the keys go to another.

A form is a legacy object whose members a named field shadows (``<input name=action>``
makes ``form.action`` that input), so the action is read through the interface
(:data:`page_natives.NATIVE_JS`), never off the form. The three answers a page gives
are told apart: ``{"form": false}`` (the field is in no form: a script submits those),
``{"action": url}``, and anything else, which is not an answer
(:class:`FormActionUnreadableError`).

**What this does NOT stop.**

* It covers the FIRST request only. A ``307``/``308`` redirect from an allowed host to
  another host makes Chrome re-post the body there (measured in review); the
  destination after the first hop is not read.
* A script running on an allowed page can read what is typed, and can change the form
  after the check. The re-check right before Enter closes the window a page opens
  between the typing and the key (a button inserted by the first ``input`` event): the
  field is focused with ``DOM.focus`` (a page cannot replace it) and, in the same read
  as the action, checked to still be the focused element. A script can move the focus in
  the instant between that read and the key (they are two messages; a page timer that
  is late by tens of milliseconds did, 9 of 50 runs, T-24787), so the key itself is
  judged where it lands: :func:`watch` ``enter=True`` arms the Enter guard
  (:func:`enter_script`) right after the check: a trusted ``keydown`` Enter not
  addressed to the field, or arriving while it is not focused, and any ``submit`` that
  is not of the form that owned the field going where the check read, are cancelled
  before a button or the page hears them, and :func:`unwatch` says how many were. A page
  that changes the form's ``action``, its button's ``formaction`` or the field's form
  owner after the check is caught at the submit. It does not stop ``form.submit()``
  called by the page's own script (no ``submit`` event), nor a script of the allowed
  host acting as that host, which can read the typed text anyway: the vault only
  protects a password from being sent to a host it does not allow, not from the allowed
  site's own code.
* The typing itself is asked the focus half of that question before EVERY character
  (:func:`holds_focus` after :func:`focus`, T-24632): a page that replaced the field's
  ``focus`` method, or took the focus when it was given back, sent the characters after
  the third to a field of another host's frame or of its own page (measured), and now
  gets none. It is also asked where the PREVIOUS key's text went (T-24804, the watch of
  :mod:`element_focus`): Chrome delivers a key's text to whatever holds the focus after
  ``keydown``, so a ``keydown`` handler that moves the focus to another field of the
  SAME page and gives it back (on ``keyup`` or ``input``) passed the focus check, and
  the characters landed in the allowed page's own document (measured: 15 of 18). A
  trusted edit that reached another element now stops the typing at once, after at most
  one such character (:class:`KeyElsewhereError`). The login asks for more than the text
  tools do: every character must also raise a trusted ``beforeinput`` and ``input`` AT
  the field (:class:`KeyUnseenError`), so a page that stops the events of the other
  field ahead of the watch (a capturing listener on the same ``window``, registered
  earlier) is refused at the first key whose edit nobody heard, instead of being
  believed. One path stays open there: the instant between the read and a typed key
  (T-24787) lets the character reach another element, which the watch reports after
  it; for Enter it is closed (above).
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    click_target,
    element_focus,
    login_form,
    page_natives,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from nodriver.core.element import Element

#: ``destination(form, submitter)``: where a submit of ``form`` by ``submitter`` (a
#: control, or ``null``) goes: the control's ``formaction`` when it has one, else the
#: form's ``action``, read through the interface (a field named ``action`` shadows the
#: form's own). THE one spelling of it: the check before Enter asks it of the default
#: button, and the Enter guard of the watch asks it of the submitter that submitted.
_DESTINATION_JS = """const destination = (form, submitter) => submitter
    && submitter.hasAttribute('formaction')
    ? submitter.formAction : native(HTMLFormElement, 'action').call(form);"""

#: ``form(field)``: ``{"form": false}`` for a field in no form, ``{"action": url}``
#: otherwise.
_ACTION_JS = (
    _DESTINATION_JS
    + """
const form = (target) => {
    if (!target.form) return {form: false};
    return {action: destination(target.form, submitters(target.form)[0])};
};"""
)

#: What the sealed login adds to the watch for its Enter (T-24787), judged where the key
#: lands and where the submit goes, never by a look made before them: Enter goes to
#: whatever holds the focus when the browser processes it, and a page's timer, late by
#: tens of milliseconds, fired between the last check and the key (9 of 50 runs).
#:
#: * ``keydown``: a trusted Enter that is not addressed to ``field``, or arrives while
#:   ``field`` is not the focused element of its tree, is cancelled and counted.
#: * ``keypress`` (it is what presses a button): a trusted Enter whose target is outside
#:   the form that owns ``field`` is cancelled, NOT counted: the ``keydown`` before it
#:   passed, and a page whose own handler moved the focus harmlessly (to its own submit
#:   button, or away after it posted) is an honest page. A key that reaches a button of
#:   that form is the ``submit`` listener's.
#: * ``submit`` (any, trusted or not, while armed): resolves where it goes
#:   (``destination`` of the event's submitter) and cancels and counts it unless it is
#:   the form that owned ``field`` when the watch was armed AND goes to the ORIGIN the
#:   login checked (``__CHECKED__``: a URL, or ``null`` for a field in no form, whose
#:   every submit is cancelled). The origin, not the URL, because that is what the host
#:   gate compares (``login_frames.origin_allowed``: scheme, host and port): a page that
#:   appends a query or a token to its own action is not refused, and one that changes
#:   the destination to another origin is (stricter than the gate only for ANOTHER
#:   allowed host, never looser). So a changed ``action``, a changed or prepended
#:   ``formaction``, or a changed form owner is caught at the submit itself.
#: * A field in NO form: a key aimed at the field is its own page's and is left alone
#:   (its ``keypress`` handler may be what signs in); a ``keypress`` aimed anywhere else
#:   is cancelled, as no form of the field's can be pressed from there.
#:
#: **Not seen:** ``form.submit()`` called by page script fires no ``submit`` event; nor
#: does the submit hear a page's own ``onsubmit`` handler that changes ``action`` (the
#: guard runs first, in capture, and Chrome reads ``action`` after the event). Both are
#: the allowed host's own script, which can read the typed text anyway. ``submit`` is
#: not composed: a form inside a shadow root is never heard (discovery cannot reach one,
#: ``login_form`` ``querySelectorAll('input')``; shadow-DOM support must revisit this).
_ENTER_GUARD_JS = (
    _DESTINATION_JS
    + """
const originOf = (url) => {
    try { const o = new URL(url).origin; return o === 'null' ? null : o; }
    catch (error) { return null; }
};
const checked = originOf(__CHECKED__);
const formOf = (node) => {
    for (const kind of [HTMLButtonElement, HTMLInputElement]) {
        try { return native(kind, 'form').call(node); }
        catch (error) { /* the other kind */ }
    }
    return null;
};
const owner = formOf(field);
const within = (at) => landed(at) || (owner !== null
    && (native(Node, 'contains').call(owner, at) || formOf(at) === owner));
const cancel = (e) => {
    native(Event, 'preventDefault').call(e);
    native(Event, 'stopImmediatePropagation').call(e);
};
const guard = (e) => {
    if (!e.isTrusted || native(KeyboardEvent, 'key').call(e) !== 'Enter') return;
    const path = native(Event, 'composedPath').call(e);
    const at = path.length ? path[0] : native(Event, 'target').call(e);
    if (e.type === 'keypress') {
        if (!within(at)) cancel(e);
        return;
    }"""
    + element_focus.HELD_JS
    + """
    if (held && landed(at)) return;
    watch.blocked += 1;
    cancel(e);
};
const submitted = (e) => {
    const form = native(Event, 'target').call(e);
    let goes = null;
    try { goes = destination(form, native(SubmitEvent, 'submitter').call(e)); }
    catch (error) { goes = null; }
    if (form === owner && checked !== null && originOf(goes) === checked) return;
    watch.blocked += 1;
    cancel(e);
};
['keydown', 'keypress'].forEach((kind) => heard.push([kind, guard]));
heard.push(['submit', submitted]);"""
)

#: ``(field) => answer``, sent to the field's own world: the shared library, then ask.
_SCRIPT = "(field) => {" + login_form.LIB_JS + _ACTION_JS + "return form(field); }"

#: The same, and then, in the same script (after the read, so what ran in between
#: counts), whether ``field`` holds the focus (:data:`element_focus.HELD_JS`, the one
#: spelling of that question, shared with the text tools).
_FOCUS_JS = (
    "(field) => {"
    + login_form.LIB_JS
    + _ACTION_JS
    + """
const answer = form(field);"""
    + element_focus.HELD_JS
    + """
answer.focused = held;
return answer; }"""
)

#: ``(field) => bool``: the field's value emptied through the interface's own setter
#: (the page's world never sees it: an own ``value`` property a page defined on the
#: element is not consulted) and read back through the interface's own getter. ``true``
#: only for a field that is still in a document AND reads empty: a field the page
#: replaced is detached, and its replacement is not the node that was emptied.
_CLEAR_JS = (
    "(field) => {"
    + page_natives.NATIVE_JS
    + page_natives.SETTER_JS
    + click_target.CONNECTIVITY_JS
    + """
setter(HTMLInputElement, 'value').call(field, '');
return connectivity(field) === "__YES__"
    && native(HTMLInputElement, 'value').call(field) === '';
}"""
).replace("__YES__", click_target.CONNECTED_YES)


class FormActionUnreadableError(Exception):
    """The destination of a form could not be read as a URL: the field is gone, the
    frame has no world, or the page's answer is not a string. It is never "no form"."""


class FieldGoneError(FormActionUnreadableError):
    """The field is no longer in a document: the page replaced or removed it (a
    framework's re-render). Not a field that lost the focus, and not an unreadable
    one: its own sentence, the same cause."""


class KeyElsewhereError(Exception):
    """A trusted edit reached another element than the field: the page took a key's
    text away from it (T-24804). Not a read that failed, and not a field that left."""


class KeyUnseenError(Exception):
    """A typed key raised no trusted edit at the field (T-24804): the page cancelled it,
    or stopped its events ahead of the watch, or took the text where no listener hears
    it. The login cannot say where that key's text went, so it stops."""


#: What the disposal of the watch may take, in all: it runs while a refusal or a
#: cancellation is already on its way and must not hold it up.
UNWATCH_SECONDS = 2.0


async def _ask(field: Element | login_form.RemoteField, script: str) -> object:
    """``script`` (``"(field) => ..."``) run on ``field`` in its own isolated world: its
    value. A field that is gone, a frame with no world and a script that threw all
    raise :class:`FormActionUnreadableError`."""
    try:
        if isinstance(field, login_form.RemoteField):
            return await field.apply(script)
        return await page_natives.run(field, script)
    except (page_natives.ReadError, ProtocolException) as error:
        raise FormActionUnreadableError from error


async def focus(field: Element | login_form.RemoteField) -> None:
    """Focus ``field`` with ``DOM.focus``, the browser's own command: no script of the
    page can replace it (``Element.focus`` of nodriver calls ``field.focus()`` in the
    PAGE's world, where a page can). It is how :class:`login_form.RemoteField` was
    always focused, now the one way for both. A field that is gone raises
    :class:`FormActionUnreadableError`, as a read of it does."""
    try:
        if isinstance(field, login_form.RemoteField):
            await field.focus()
        else:
            await element_focus.focus(field)
    except (page_natives.ReadError, ProtocolException) as error:
        raise FormActionUnreadableError from error


def enter_script(action: str | None) -> str:
    """The watch of :data:`element_focus.ARM_JS` with the Enter guard
    (:data:`_ENTER_GUARD_JS`), for a form the login checked to send to ``action`` (an
    absolute URL, ``None`` for a field in no form): the destination is the one the login
    read, not one read when the guard is armed."""
    return element_focus.armed(
        _ENTER_GUARD_JS.replace("__CHECKED__", json.dumps(action))
    )


async def watch(
    field: Element | login_form.RemoteField,
    *,
    enter: bool = False,
    action: str | None = None,
) -> None:
    """Arm the key watch (:data:`element_focus.ARM_JS`) in ``field``'s own world, before
    the first key. ``enter`` arms it with the Enter guard (:func:`enter_script`):
    ``action`` is where the login checked the form to send, and :func:`unwatch` says how
    many keys and submits the guard cancelled. Raises :class:`FormActionUnreadableError`
    as a read does."""
    script = enter_script(action) if enter else element_focus.ARM_JS
    if await _ask(field, script) is not True:
        raise FormActionUnreadableError


async def _unwatch(field: Element | login_form.RemoteField) -> int:
    """The disposal itself: bounded, and it never raises, so that what it runs beside (a
    refusal, a cancellation) is the exception the caller sees. How many keys the
    watch's Enter guard cancelled; ``0`` when that could not be read."""
    try:
        async with asyncio.timeout(UNWATCH_SECONDS):
            answer = await _ask(field, element_focus.DISARM_JS)
    except Exception as error:  # noqa: BLE001  PERMANENT(a disposal that fails must not replace the refusal or cancellation it runs beside; logged)
        debug_logger.log_debug(
            "login_form_action",
            "unwatch",
            f"key watch not disposed: {type(error.__cause__ or error).__name__}",
        )
        return 0
    return answer if isinstance(answer, int) and not isinstance(answer, bool) else 0


async def unwatch(field: Element | login_form.RemoteField) -> int:
    """Dispose the watch; best effort, for a page that is gone has nothing to dispose
    and the next arm replaces what is left. Called from a ``finally``, so it is bounded
    (:data:`UNWATCH_SECONDS`), never raises, and runs to its end when the task is
    cancelled: the cancellation is waited out for the bound and then re-raised.

    Answers how many keys the watch's Enter guard cancelled (:func:`watch`
    ``enter=True``): ``0`` for a watch without it, and for a page that cannot say (one
    that navigated away: an Enter that was cancelled leaves the page where it was)."""
    work = asyncio.ensure_future(_unwatch(field))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.wait({work}, timeout=UNWATCH_SECONDS)
        raise


async def _read(field: Element | login_form.RemoteField) -> element_focus.Reading:
    """:data:`element_focus.ASK_JS` of ``field``: whether it holds the focus, and the
    watch's count of edits that reached another element since the last read. Raises
    :class:`FieldGoneError` for a field that is no longer connected, and
    :class:`FormActionUnreadableError` for a document that is gone, a frame with no
    world and an answer that is neither: never "focused"."""
    try:
        answer = element_focus.reading(await _ask(field, element_focus.ASK_JS))
    except page_natives.ReadError as error:
        raise FormActionUnreadableError from error
    if answer is None:
        raise FieldGoneError
    return answer


async def holds_focus(
    field: Element | login_form.RemoteField, *, after_key: bool = False
) -> bool:
    """Whether ``field`` is the focused element of its own tree, read in its isolated
    world through the interface (:data:`element_focus.ASK_JS`, the question the text
    tools ask too): the one question asked before EVERY key the login types
    (:func:`login_frames.type_checked`), so it reads nothing else (not the form's
    action). Raises :class:`FieldGoneError` for a field that is no longer connected
    (replaced or removed by the page), :class:`FormActionUnreadableError` as
    :func:`_read` does, and, for a field that holds the focus,
    :class:`KeyElsewhereError` when the watch says the previous key's text reached
    another element. ``after_key`` says a key was sent since the last read: a field that
    holds the focus must then also have heard a trusted ``beforeinput`` and ``input``
    (:class:`KeyUnseenError` when it did not)."""
    answer = await _read(field)
    if answer.held and answer.outside:
        raise KeyElsewhereError
    if answer.held and after_key and not answer.whole:
        raise KeyUnseenError
    return answer.held


async def landed(field: Element | login_form.RemoteField) -> None:
    """After the last key (one was sent): raises :class:`KeyElsewhereError` when it (or
    an earlier one) reached another element, and :class:`KeyUnseenError` when the field
    did not hear both halves of an edit for it. Nothing is asked of the focus: what
    holds it after the last key is :func:`login_frames.before_enter`'s question."""
    answer = await _read(field)
    if answer.outside:
        raise KeyElsewhereError
    if not answer.whole:
        raise KeyUnseenError


async def clear(field: Element | login_form.RemoteField) -> bool:
    """Empty ``field`` through the interface's own setter in its isolated world
    (:data:`_CLEAR_JS`), whatever the page did to it (a changed ``type``, a ``value``
    property of its own): whether it is still in its page AND reads empty (a field the
    page replaced is detached: its replacement is not the node emptied). Raises
    :class:`FormActionUnreadableError` as a read does, so a field that is gone says so
    rather than "cleared"."""
    answer = await _ask(field, _CLEAR_JS)
    if not isinstance(answer, bool):
        raise FormActionUnreadableError
    return answer


def _action_of(value: object) -> str | None:
    """The destination in the page's answer: a URL, or ``None`` for a field in no form.
    Anything else is not an answer (:class:`FormActionUnreadableError`)."""
    if isinstance(value, dict):
        if value.get("form") is False:
            return None
        action = value.get("action")
        if isinstance(action, str) and action:
            return action
    raise FormActionUnreadableError


async def form_action(field: Element | login_form.RemoteField) -> str | None:
    """Where the form around ``field`` (what :func:`login_form.find_field` returned)
    submits to, as an absolute URL the browser resolved, or ``None`` when the page
    says that field is in no form. Raises :class:`FormActionUnreadableError` when the
    answer is anything else (a field that is gone, a script that threw, a reply that
    is not a URL)."""
    return _action_of(await _ask(field, _SCRIPT))


async def read_form(
    field: Element | login_form.RemoteField,
) -> tuple[str | None, bool]:
    """:func:`form_action` and, read after it in the same script, whether ``field`` is
    still the focused element of its tree, so that Enter goes to it. Raises
    :class:`FormActionUnreadableError` as :func:`form_action` does, and for an answer
    that does not say whether the field holds the focus."""
    value = await _ask(field, _FOCUS_JS)
    action = _action_of(value)
    focused = value.get("focused") if isinstance(value, dict) else None
    if not isinstance(focused, bool):
        raise FormActionUnreadableError
    return action, focused
