"""The login's host gate, applied to frames, and what it tells a person (T-22231).

``login_flow._type_into`` refuses to type unless the frame of the field, the page
around it and the form's action are all on the entry's hosts. That is the right answer
for a page that is wrong, and a poor one for the commonest right case: a sign-in page
whose top document holds no input and whose one iframe, on a sibling host, holds the
form. :func:`framed_elsewhere` is asked first. When the page around the form IS
allowed, the frame's host is not, and allowing it would be enough (``https``, the
default port), the outcome is ``needs_user`` naming the frame's host and the one
command that allows it. Nothing is typed and nothing is widened: the gate is never
something a page can talk the login out of, and ``stealthy login edit`` needs the
passphrase.

The same module records, for the trace (:mod:`login_trace`), what the gate saw and
decided and what each frame held: hosts, counts and kinds, never a value, a name or an
id. A host is the one thing a page chooses that reaches a person, so it is scrubbed and
cut like every recorded string.

The caller's own gate, URL reader and landing note arrive as a :class:`Gate` (this
module cannot import ``login_flow``, which calls it).

**Typing is checked too (T-24632).** The gate judges the page once, before the first
character. :func:`type_checked` then types with the field focused by ``DOM.focus`` and
checked, natively, to be the focused element of its tree before EACH character: a page
that replaces the field's own ``focus`` method, or takes the focus when it is given
back, would otherwise get the rest of the secret (measured: 15 of 18 characters reached
a field of another host's frame, or of the page itself). A field the page left (the
page, or its frame, navigated, or it replaced the field) is the same refusal, so a raw
protocol error never ends a login as ``error``. A ``keydown`` handler that moves the
focus to another field and gives it back (T-24804) passes that check, and Chrome
delivers the key's text to whatever holds the focus after ``keydown``: so the typing
also arms a watch (:mod:`element_focus`) that counts the trusted input events that reach
another element, read in the same script as the focus question, and one stops the typing
after at most one character; the login also needs the field itself to hear one such
event for every character, so a page that hides the other field's events from the
watch is refused instead of believed. One path stays open, named at
:func:`type_checked`: a timer in the instant between the check and a typed key
(T-24787), which costs at most the one character, and never reaches a button. Nothing
here re-reads the form's action per character; the check right before Enter reads it
from the field's current document, and :func:`press_enter` judges the Enter key itself
where it lands.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import TYPE_CHECKING, NamedTuple, NoReturn

from nodriver import cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_form,
    login_form_action,
    login_trace,
    page_natives,
    secret_clock,
    text_entry,
    vault_site,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nodriver import Tab
    from nodriver.core.element import Element

    Field = Element | login_form.RemoteField

    UrlIn = Callable[[Tab, cdp.page.FrameTree, str | None], Awaitable[str]]

_HOST_CAP = 60
_TITLE_CAP = 80
_HTTPS_PORT = 443


def origin_allowed(url: str, hosts: list[str]) -> bool:
    """Whether a password may be typed on ``url``: ``https`` on the default port
    and a host that is EXACTLY one of ``hosts`` (no suffix, no prefix, no userinfo
    trick, no other port: ``accounts.example.com:8443`` is another service). With
    the test variable, ``http://127.0.0.1`` on any port too."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:  # a port that is not a number or is out of range
        return False
    if not host or parts.username is not None or parts.password is not None:
        return False
    if parts.scheme == "https":
        return host in hosts and port in (None, _HTTPS_PORT)
    return (
        parts.scheme == "http"
        and host == vault_store.LOOPBACK_HOST
        and vault_store.loopback_allowed()
        and host in hosts
    )


class Gate(NamedTuple):
    """The login's host gate: the hosts a password may be typed on, the label (for the
    command a person is told to run), the reader of a frame's URL from the browser, the
    gate on a URL, the note of where the main frame landed and the ``site`` of a login
    that names only its site (``""`` for any other, whose hosts are exact; ``None``
    when unknown, so no host is named in a command)."""

    hosts: list[str]
    label: str
    url_in: UrlIn
    allowed: Callable[[str, list[str]], bool]
    land: Callable[[list[str], str], None]
    site: str | None = None


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


def command_address(url: str) -> str | None:
    """``scheme://host[:port]/path`` of ``url`` with the path percent-encoded and
    nothing else (no query, fragment or user-info), or ``None`` when it cannot be made
    shell-safe: this text is put in a command a person is told to run, so a query
    (``login_hint=...``, a state token) never goes in and no character outside
    ``[a-z0-9.-]``, ``%`` and ``/`` can."""
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not vault_site.SAFE_HOST.fullmatch(
        host
    ):
        return None
    # a path that is already percent-encoded keeps its escapes (%20 stays %20, not
    # %2520); a bare "%" that starts none is escaped, and the rest is quoted
    path = re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", parts.path or "/")
    path = urllib.parse.quote(path, safe="/%")
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{path}"


def _of_site(site: str | None, host: str) -> bool:
    """Whether a ready-made command may name ``host``: any host for a login with exact
    hosts (``site`` empty), only a host of the site for one that names only its site,
    none while the site is unknown (``None``)."""
    return site is not None and (not site or vault_site.host_in_site(host, site))


def _foreign(label: str, hosts: list[str], site: str | None) -> str:
    """What a person is told about a host of another domain than a site-only login's:
    no ready-made command (the product does not hand out one that admits another
    domain), that allowing it is the person's own decision, and the form of the
    command, with the host to name."""
    whose = f"it is not a host of {site}" if site else "this login's site is not known"
    return (
        f"{whose}, so no ready-made command is offered: allowing "
        "another domain's host is a decision for a person, who can run "
        f"`{vault_site.allow_command(label, hosts, vault_site.ANY_HOST)}` naming it"
    )


def not_allowed(
    label: str, hosts: list[str], host: str, site: str | None = None, step: str = ""
) -> tuple[str, str]:
    """The ``needs_user`` outcome of a login that met ``host``, a host this login does
    not allow: the sign-in a walk was taken to (:class:`login_discover.Blocked`), or,
    when ``step`` says so, the page the second step of a sign-in led to. Which host,
    where the password may be typed, that none was, and the command that allows it,
    unless the host is of another domain than ``site``'s (:func:`_foreign`)."""
    shown = _shown(host)
    what = f"the {step} is on" if step else "the sign-in is on"
    login_trace.note(gate=f"not {'typed' if step else 'visited'}: {what} {shown}")
    typed = "no password was typed" if step else "nothing was typed"
    head = (
        f"{what} {shown}, which this login does not allow (it may be typed on "
        f"{', '.join(hosts)} only), so {typed}; "
    )
    if not _of_site(site, host):
        return "needs_user", head + _foreign(label, hosts, site)
    return "needs_user", (
        head
        + "if that is this site's own sign-in host, a person can run "
        + login_cause.command(vault_site.allow_command(label, hosts, host))
    )


def moved_to(gate: Gate, url: str) -> tuple[str, str] | None:
    """The refusal for a sign-in whose second step led to ``url``, on a host this login
    does not allow; ``None`` when the host is one of its own (the page is then wrong
    some other way: not ``https``, or another port) and there is nothing to name."""
    host = _host(url)
    if not host or host in gate.hosts:
        return None
    return not_allowed(gate.label, gate.hosts, host, gate.site, "password step")


def _skipped(what: str, error: Exception) -> None:
    """A diagnostic that could not be read: the class of the failure, never its text."""
    debug_logger.log_warning(
        "login_frames",
        what,
        f"could not read the page for the trace ({type(error).__name__})",
    )


def _shown(host: str) -> str:
    return login_trace.page_text(host, _HOST_CAP) or "no host"


async def framed_elsewhere(
    tab: Tab, gate: Gate, state: dict[str, bool]
) -> tuple[str, str] | None:
    """The ``(outcome, detail)`` for a form that sits in a frame on a host the gate
    does not allow, or ``None`` (the form is in the page itself, or in an allowed
    frame, or the page around it is not allowed, or adding the host would not help:
    ``_type_into`` then says what is wrong)."""
    kind = "username" if state["username"] else "password" if state["password"] else ""
    found = await login_form.find_field(tab, kind) if kind else None
    if found is None:
        return None
    tree = await tab.send(cdp.page.get_frame_tree())
    top_url = await gate.url_in(tab, tree, None)
    gate.land(gate.hosts, top_url)
    if found[1] == str(tree.frame.id_) or not gate.allowed(top_url, gate.hosts):
        return None
    frame_url = await gate.url_in(tab, tree, found[1])
    host = _host(frame_url)
    if gate.allowed(frame_url, gate.hosts) or not gate.allowed(frame_url, [host]):
        return None
    login_trace.note(gate=f"not typed: the form is in a frame on {_shown(host)}")
    head = (
        f"the sign-in form is in a frame on {_shown(host)}, which this login does not "
        "allow, so nothing was typed; "
    )
    if not _of_site(gate.site, host):
        return "needs_user", head + _foreign(gate.label, gate.hosts, gate.site)
    caveat = "if that is this site's own host, " if gate.site else ""
    command = vault_site.allow_command(gate.label, gate.hosts, host)
    return "needs_user", (
        f"{head}{caveat}a person can allow it with " + login_cause.command(command)
    )


#: What a refusal before typing begins with; the clause after it says which check
#: failed.
ORIGIN_REFUSAL = (
    "the page is not on a host this login may be used on; nothing was typed"
)
#: The same before Enter, when the {kind} (username or password) is already typed
#: (``{did}``: what was done about it, :func:`_did`).
_ORIGIN_REFUSAL_AT_ENTER = "the page is not on a host this login may be used on; {did}"
#: What the trace says of a refusal at Enter (before typing it says "not typed").
_NOTE_AT_ENTER = "not submitted"
_UNREADABLE = (
    "the sign-in form could not be read to check where it sends what is typed, so {did}"
    "; try again, or watch it"
)
#: The page took the focus off the checked field after it was focused again: Enter
#: would go somewhere else, which the check cannot read. Cause ``form_unreadable``.
_FOCUS_MOVED = (
    "the sign-in form could not be read to check where it sends what is typed: the "
    "page moved the focus off the {kind} field, so {did}; try again, or watch it"
)


#: A trusted edit reached another element than the checked field (T-24804): the page
#: took a key's text away from it while the key was delivered and gave the focus back
#: before the check. Cause ``form_unreadable``; ``{typed}`` is how many characters were
#: out, or the last one, and never how many there were.
_KEY_ELSEWHERE = (
    "the sign-in form could not be read to check where it sends what is typed: the "
    "page took a typed key to another element than the {kind} field (it moved the "
    "focus while the key was delivered, after {typed}), so {did}; try again, or "
    "watch it"
)
#: A typed key raised no edit at the checked field (T-24804): the page cancelled it, or
#: its events were stopped before the check could hear them, so where it went cannot be
#: told. Cause ``form_unreadable``.
_KEY_UNSEEN = (
    "the sign-in form could not be read to check where it sends what is typed: a typed "
    "key raised no input at the {kind} field, so where it went could not be told "
    "(after {typed}), so {did}; try again, or watch it"
)
#: The page changed, after the last check, where Enter would go (T-24787): the focus was
#: not on the checked field when the key arrived, or the form's submit went to another
#: place than the one checked (its ``action``, its button's ``formaction``, the form the
#: field belongs to). The login cancelled its own Enter, the key or the form's submit,
#: in the page, so no button was pressed and no request went out BY THAT ENTER; it says
#: no more than that (a page's own script may have sent something of its own). Cause
#: ``form_unreadable``; the kind of field and nothing else.
_ENTER_ELSEWHERE = (
    "the sign-in form could not be read to check where it sends what is typed: the "
    "page changed where Enter would go after the check (the focus, or where the form "
    "sends), so the login cancelled its Enter before it submitted, and {did}; try "
    "again, or watch it"
)


def _unreadable(did: str, what: str = "the form's action could not be read") -> str:
    """The refusal for an action that cannot be read (never taken for "no form"):
    a sentence of its own, ``did`` saying what was and was not done."""
    login_trace.note(gate=f"{did}: {what}")
    return _UNREADABLE.format(did=did)


def _verdict(
    gate: Gate, action: str | None, head: str, noted: str = "not typed"
) -> str:
    """``""`` when the form sends to a login host or to none, else the refusal: ``head``
    and the clause for a host that is not one (``noted`` is how the trace opens its note
    of it)."""
    if action is not None and not gate.allowed(action, gate.hosts):
        return head + _refused(gate, "the form's action", action, noted)
    return ""


async def _action_refusal(gate: Gate, field: Field, head: str, did: str) -> str:
    """:func:`_verdict` of the action ``field``'s form has, or :func:`_unreadable`."""
    try:
        action = await login_form_action.form_action(field)
    except login_form_action.FormActionUnreadableError:
        return _unreadable(did)
    return _verdict(gate, action, head)


async def type_gate(tab: Tab, gate: Gate, field: Field, frame_id: str | None) -> str:
    """The three checks before ``field`` (the one :func:`login_form.find_field`
    returned, the very element typed into) is typed into, each read from the browser
    (never from page script): the field's own frame is on a login host, the TOP frame is
    too (a login host's page framed inside another site is not typed into), and the
    form around the field submits to a login host (a destination that cannot be read is
    refused, never read as "no form").

    ``""`` when all pass; otherwise the whole refusal: which check failed, on which
    host, and the command that would allow it when one would."""
    tree = await tab.send(cdp.page.get_frame_tree())
    top_url = await gate.url_in(tab, tree, None)
    gate.land(gate.hosts, top_url)
    frame_url = await gate.url_in(tab, tree, frame_id)
    checks = [("the form's frame", frame_url), ("the page around it", top_url)]
    for what, url in checks:
        if not gate.allowed(url, gate.hosts):
            return ORIGIN_REFUSAL + _refused(gate, what, url)
    if why := await _action_refusal(gate, field, ORIGIN_REFUSAL, "nothing was typed"):
        return why
    login_trace.note(
        gate="typing allowed",
        hosts={"page": _shown(_host(top_url)), "form": _shown(_host(frame_url))},
    )
    return ""


async def before_enter(
    tab: Tab, gate: Gate, field: Field, kind: str = "password"
) -> None:
    """Right before Enter submits what was typed into ``field`` (``kind``: the
    ``"username"`` of a first step or the ``"password"``): focus ``field`` again with
    ``DOM.focus`` (:func:`login_form_action.focus`, whichever process it is in; a page
    cannot replace it), then in ONE native read of that same field
    (:func:`login_form_action.read_form`) check where the form sends and, after it,
    whether the field still holds the focus. Enter goes to whatever has focus, so a
    page that moved it to a button of its own (from a focus handler, a microtask or a
    timer that fired by then) is caught here. Then the Enter guard is armed for the
    destination just read (:func:`_arm_enter`); :func:`press_enter` sends the key.

    Returns when the form still sends to a login host and the field holds the focus.
    Otherwise the typed text is cleared (:func:`_clear`) and the refusal raised, so
    nothing is submitted; it says "cleared" only when that is known (:func:`_did`). A
    field that is gone (the page navigated), a read that
    fails and a page that took the focus away are refused as an unreadable form (cause
    ``form_unreadable``: where Enter would send it could not be checked).

    It closes the window between the typing and the key (a script that adds a default
    button on the first ``input``). The few milliseconds between this check and the key
    are :func:`press_enter`'s (T-24787): the check cannot promise where the key lands or
    where the form then posts. Arming and disposal are one owned scope: a cancellation
    or failure while the guard is being armed disposes it here, and once armed it is
    :func:`press_enter`'s ``finally`` that disposes it (its callers await nothing in
    between, so no cancellation lands there; one that did would leave it armed in a tab
    the login closes). It does not stop a script of an allowed host, which can read the
    field anyway."""
    reason, clause = "", ""
    try:
        await login_form_action.focus(field)
        action, focused = await login_form_action.read_form(field)
        clause = _verdict(gate, action, "", _NOTE_AT_ENTER)
        reason = "origin" if clause else ("" if focused else "moved")
        if not reason:
            await _arm_enter(field, action)
    except login_form_action.FormActionUnreadableError:
        reason = "unreadable"
    if reason:
        did = _did(kind, await _clear(tab, field, kind), typed=False)
        _refuse(kind, reason, did, clause)


async def _arm_enter(field: Field, action: str | None) -> None:
    """Arm the Enter guard for a form checked to send to ``action``, as one owned scope:
    an arm that fails or is cancelled while it is in flight (the script may already have
    run in the page) disposes what it armed, so a guard is never left to swallow a later
    Enter."""
    try:
        await login_form_action.watch(field, enter=True, action=action)
    except BaseException:
        await login_form_action.unwatch(field)
        raise


async def press_enter(tab: Tab, field: Field, kind: str = "password") -> None:
    """Press Enter, after :func:`before_enter`, and judge the key and its submit where
    they HAPPEN (T-24787). The check before them cannot promise where the key goes or
    where the form posts: Enter is dispatched as another message, and a page timer that
    is late by tens of milliseconds fires between the two (measured on the base: 9 of 50
    sealed logins on a 20 ms timer page moved the focus to a submit button of another
    host; the timers of the tab ran 37 to 990 ms after they were due, in bursts, one of
    them right after the check), and may as well change where the form posts. So
    :func:`before_enter` armed the one key watch with its Enter guard
    (:func:`login_form_action.enter_script`): a trusted ``keydown`` Enter not addressed
    to the field, or arriving while it is not focused, and any ``submit`` that is not of
    the form that owned the field going to the origin the login checked, is cancelled in
    the field's own world before a button or the page hears it, and counted. This
    disposes the watch (:func:`login_form_action.unwatch`, on every exit: a key send
    that fails after a cancelled key still has its count read and its text cleared)
    and, when it cancelled something, clears what was typed and raises the refusal
    (cause ``form_unreadable``; the sentence says that the login cancelled its Enter and
    no more).

    **What this does not stop** (each is open and named): ``form.submit()`` called by
    the page's own script fires no ``submit`` event, and a page's own ``onsubmit``
    handler that changes the form's ``action`` runs after the guard (it listens first,
    in capture) and before Chrome reads the action; a page script that stops the key's
    or the submit's events ahead of the guard (a capturing listener on the same
    ``window``, registered earlier, that calls ``stopImmediatePropagation``); a script
    of an allowed host, which can read the field anyway. A page that cannot be read
    after the key (it navigated) reads as nothing cancelled: a submit that was not
    cancelled went where the login checked. A page whose own ``keydown`` handler moves
    the focus or posts is not refused for that alone (the key reaches a button of the
    checked form, or none)."""
    cleared = False
    try:
        await text_entry.press_enter(tab)
    finally:
        # on every exit, a failed key send included: a key the guard cancelled before
        # that failure still has its count read and its text cleared
        stopped = await login_form_action.unwatch(field)
        if stopped:
            cleared = await _clear(tab, field, kind)
    if stopped:
        did = _did(kind, cleared, typed=False, nothing_submitted=False)
        _refuse(kind, "enter", did)


async def _clear(tab: Tab, field: Field, kind: str) -> bool:
    """Clear what was typed, and say whether it is known to be gone. The field typed
    into is emptied natively in its own world (:func:`login_form_action.clear`: the
    page cannot change what that does, whatever it did to the field's ``type`` or
    ``value``), then, for a password, every password field of every frame
    (:func:`login_form.clear_passwords`). ``True`` when the field is still in its page
    and read back empty, or when the page that held it is gone (what was typed went
    with it); ``False`` when that could not be confirmed (a field the page replaced:
    its replacement is not known to be empty). True is the moment of the clear only: a
    page can put the text back."""
    try:
        gone = await login_form_action.clear(field)
    except login_form_action.FormActionUnreadableError as error:
        gone = page_natives.departed(error.__cause__)
    if kind == "password":
        await login_form.clear_passwords(tab)
    return gone


class _FocusMovedError(Exception):
    """The page took the focus off the field that is being typed into."""


def _did(
    kind: str, cleared: bool, typed: bool = True, *, nothing_submitted: bool = True
) -> str:
    """THE sentence for what a refusal did about what was typed (``kind``: ``username``
    or ``password``; ``typed``: while typing, so only part of it was typed), never
    saying more than is known: cleared (as of the clear: the page can put it back) or
    not confirmed cleared. Nothing was submitted either way, unless
    ``nothing_submitted`` is false: a refusal that cancelled one key or one submit says
    so itself and does not say what it cannot know of the rest."""
    what = f"what had been typed of the {kind}" if typed else f"the {kind}"
    tail = " and nothing was submitted" if nothing_submitted else ""
    if cleared:
        return f"{what} was cleared (the page can put it back){tail}"
    return f"{what} could not be confirmed cleared{',' if tail else ''}{tail}"


#: The field was replaced or removed by the page (not a focus the page took).
_FIELD_GONE = (
    "the sign-in form could not be read to check where it sends what is typed: the "
    "page replaced or removed the {kind} field, so {did}; try again, or watch it"
)


def _refuse(kind: str, reason: str, did: str, detail: str = "") -> NoReturn:
    """Raise the refusal for ``reason``: ``origin`` (``detail`` is the clause naming the
    host), ``moved`` (the page took the focus), ``gone`` (the page replaced or removed
    the field), ``elsewhere`` / ``unseen`` (a typed key's text, T-24804), ``enter`` (the
    Enter key landed elsewhere, T-24787) or ``unreadable`` (``detail`` says what could
    not be read, for the trace). ``did`` is :func:`_did`: what was done about what was
    typed."""
    if reason == "origin":
        raise ToolError(_ORIGIN_REFUSAL_AT_ENTER.format(did=did) + detail)
    if reason == "moved":
        login_trace.note(gate=f"{did}: the page moved the focus off the field")
        raise ToolError(_FOCUS_MOVED.format(kind=kind, did=did))
    if reason == "gone":
        login_trace.note(gate=f"{did}: the page replaced or removed the field")
        raise ToolError(_FIELD_GONE.format(kind=kind, did=did))
    if reason == "elsewhere":
        login_trace.note(gate=f"{did}: the page took a typed key to another element")
        raise ToolError(_KEY_ELSEWHERE.format(kind=kind, did=did, typed=detail))
    if reason == "unseen":
        login_trace.note(gate=f"{did}: a typed key raised no input at the field")
        raise ToolError(_KEY_UNSEEN.format(kind=kind, did=did, typed=detail))
    if reason == "enter":
        login_trace.note(gate=f"{did}: the page changed where Enter would go")
        raise ToolError(_ENTER_ELSEWHERE.format(kind=kind, did=did))
    raise ToolError(_unreadable(did, detail or "the form's action could not be read"))


async def _stop(
    tab: Tab, field: Field, kind: str, reason: str, detail: str = ""
) -> NoReturn:
    """End a typing that was stopped: clear (:func:`_clear`) and raise the refusal
    (:func:`_refuse`), saying with :func:`_did` only what is known."""
    _refuse(kind, reason, _did(kind, await _clear(tab, field, kind)), detail)


@secret_clock.untimed
async def type_checked(
    tab: Tab, field: Field, text: str, delay: float, kind: str = "password"
) -> None:
    """Type ``text`` into ``field`` (the one :func:`type_gate` judged), and before EACH
    character focus it with ``DOM.focus`` (:func:`login_form_action.focus`, which no
    script of the page can replace, where ``Element.focus`` of nodriver runs in the
    page's world) and ask, natively, whether it is still connected and the focused
    element of its tree (:func:`login_form_action.holds_focus`). Any doubt stops the
    typing before the next key, with the cause ``form_unreadable``: a field the page
    replaced or removed (its own sentence), a field whose document is gone (the page, or
    its frame, navigated: the read of the held node fails), a read that fails and a page
    that took the focus away. What was typed is cleared (:func:`_clear`) and the refusal
    says so only when that is confirmed (:func:`_did`).

    **Where each key's text went (T-24804).** The same read also says whether a trusted
    edit reached another element than ``field`` since the one before
    (:func:`login_form_action.watch`, armed before the first key and read once more
    after the last): Chrome delivers a key's text to whatever holds the focus after
    ``keydown``, so a handler that moves the focus to another field of the page and
    gives it back on ``keyup`` passed every focus check (measured on the base, headless
    Chrome on Windows, 3 of 3 runs: 15 of 18 characters landed in the page's own other
    field and the login ended ``needs_user`` / ``typing_failed``). Now it stops after at
    most one character, clears what was typed and ends as a refusal with the cause
    ``form_unreadable``, whose sentence says a typed key went to another element and how
    many characters were out (never how many there are: the password's length is not in
    any sentence, trace line or audit detail). The login also requires that EVERY key
    raised one trusted edit at the field, in the same read: a key that raised none (a
    ``keydown`` the page cancelled, events stopped ahead of the watch, text taken where
    no listener hears it) ends the typing the same way, with its own sentence, since
    nothing can say where that key's text went. That closes a page that hides the other
    field's events from the watch; the text tools do not ask it (their keys without an
    event are legitimate: Enter, a full field).

    **Its time is not shown (T-25002).** Typing takes time in proportion to the text
    (about 46 ms a character), which a caller could read as the secret's length from any
    two step times either side of it, so this runs on a stopped :mod:`secret_clock`.

    **What this does not stop** (each is open and named):

    * a page that moves the focus in the instant between the check and the key (two
      messages to the browser): the character goes to the element that took the focus,
      the watch says so after it (above), and the typing stops there; the Enter key does
      not have this limit (:func:`press_enter`, T-24787);
    * a page that moves the focus away and back and also makes the field's edit audible
      to the watch while hiding the other field's (the field heard the key AND the other
      field took it: one key raises one edit, so a page cannot do both for one key; a
      key the page re-dispatches to the field itself carries ``isTrusted`` false);
    * a script of an allowed host, which can read the field anyway.

    The host is judged once, by :func:`type_gate`; typing does not read it again. The
    check right before Enter (:func:`before_enter`) reads the form from the field's
    current document."""

    typed = 0

    async def before_key(_field: object) -> None:
        nonlocal typed
        try:
            await login_form_action.focus(field)
        except login_form_action.FormActionUnreadableError:
            # a node that left the page cannot be focused: say which of the two it is
            await login_form_action.holds_focus(field)
            raise
        if not await login_form_action.holds_focus(field, after_key=typed > 0):
            raise _FocusMovedError
        typed += 1

    def out() -> str:
        """How many characters were out, never how many there are."""
        return "the last character" if typed == len(text) else f"{typed} typed"

    reason = what = ""
    try:
        try:
            await login_form_action.watch(field)
            await text_entry.type_characters(
                tab, field, text, delay, before_key=before_key
            )
            if typed:
                await login_form_action.landed(field)
        except login_form_action.FieldGoneError:
            reason = "gone"
        except login_form_action.FormActionUnreadableError:
            reason = "unreadable"
            what = "the field could not be read while it was typed into"
        except _FocusMovedError:
            reason = "moved"
        except login_form_action.KeyElsewhereError:
            reason, what = "elsewhere", out()
        except login_form_action.KeyUnseenError:
            reason, what = "unseen", out()
    finally:
        await login_form_action.unwatch(field)
    if reason:
        await _stop(tab, field, kind, reason, what)


async def holds(tab: Tab, field: Field, length: int, kind: str = "password") -> bool:
    """:func:`login_form.holds` of what was typed (``length`` characters): whether the
    field holds that many. A field that went away between the last key and this read
    (the page moved on) is refused like one that went away while typing."""
    try:
        return await login_form.holds(field, length)
    except (ProtocolException, page_natives.ReadError):
        await _stop(
            tab,
            field,
            kind,
            "unreadable",
            "the field could not be read after it was typed",
        )


#: The username as the field now holds it, compared by what was typed and not by how the
#: page lays it out: letters and digits only, folded (NFKC, lower case). A masked field
#: re-groups a phone number as it is typed (``5195550123`` shows ``519 555 0123``), so
#: it holds more characters than were typed and every one of them is there.
_SAME_LETTERS = (
    "(e) => { const keep = (s) => [...String(s || '').normalize('NFKC').toLowerCase()]"
    ".filter((c) => /[\\p{L}\\p{N}]/u.test(c)).join(''); const want = keep(%s); "
    "return want !== '' && keep(e.value) === want; }"
)


#: What a phone-like username is made of: the only kind a masked field re-groups. Any
#: other username (``first.last@x.com``) keeps the exact count, since a dropped ``.``,
#: ``+``, ``-`` or ``_`` would otherwise read back as another account's address.
_PHONE_LIKE = re.compile(r"[\d\s()+.-]+")


async def holds_typed(
    tab: Tab, field: Field, text: str, kind: str = "password"
) -> bool:
    """Whether ``field`` holds what was typed into it: :func:`holds` (as many
    characters as were typed) and, for a PHONE-LIKE USERNAME only (digits, spaces and
    ``()-+.``), also the same letters and digits in the same order when the page
    re-formatted them (a masked phone number). The answer is a boolean computed in the
    page; a password is only ever counted, never compared, so this adds no read of one.
    A dropped or a wrong key is still refused: the letters and digits then differ."""
    if await holds(tab, field, len(text), kind):
        return True
    if kind != "username" or not _PHONE_LIKE.fullmatch(text):
        return False
    try:
        return await field.apply(_SAME_LETTERS % json.dumps(text)) is True
    except (ProtocolException, page_natives.ReadError):
        return False


def _refused(gate: Gate, what: str, url: str, noted: str = "not typed") -> str:
    host = _host(url)
    login_trace.note(gate=f"{noted}: {what} is on {_shown(host)}")
    clause = f": {what} is on {_shown(host)}"
    if host and gate.allowed(url, [host]):
        if not _of_site(gate.site, host):
            return f"{clause}; " + _foreign(gate.label, gate.hosts, gate.site)
        command = vault_site.allow_command(gate.label, gate.hosts, host)
        clause += "; if that is this site's own host, a person can run "
        clause += login_cause.command(command)
    return clause


def _facts(
    frame: login_form.FrameSurvey,
    hosts: list[str],
    allowed: Callable[[str, list[str]], bool],
) -> dict[str, object]:
    answer = frame.answer or {}
    facts: dict[str, object] = {
        "frame": "page" if frame.top else "frame",
        "host": _shown(_host(frame.url)),
        "url": login_trace.clean_url(frame.url),
        "allowed": bool(allowed(frame.url, hosts)),
    }
    if timing := login_trace.since_load():
        facts["after_load_ms"], facts["readings"] = timing
    if not frame.world:
        return {**facts, "readable": False}
    if "error" in answer:
        return {**facts, "failed": login_trace.page_text(answer["error"], _TITLE_CAP)}
    return {
        **facts,
        "title": login_trace.page_text(answer.get("title", ""), _TITLE_CAP),
        "inputs": answer.get("total", 0),
        "usable": answer.get("usable") or {},
        "hidden": answer.get("hidden") or {},
    }


def _counts(found: object) -> str:
    return ", ".join(
        f"{count} {name}"
        for name, count in sorted(found.items())  # type: ignore[attr-defined]
    )


def _describe(facts: dict[str, object]) -> str:
    """One document as a person reads it: where, its title, how long after it loaded
    and after how many readings it was looked at, then what its inputs were."""
    kind = "the page" if facts["frame"] == "page" else "a frame"
    where = (
        f"{kind} at {facts['url']}"
        if facts.get("url")
        else f"{kind} on {facts['host']}"
    )
    if facts["frame"] != "page" and not facts["allowed"]:
        where += " (a host this login does not allow)"
    # A frame on a host the login does not allow is named by its host alone: its
    # title is a stranger's words (N3), so it is never carried into the detail.
    shown = facts.get("title") and (facts["frame"] == "page" or facts["allowed"])
    bits = [f"titled {facts['title']!r}"] if shown else []
    if "after_load_ms" in facts:
        secs = int(facts["after_load_ms"]) / 1000  # type: ignore[call-overload]
        bits.append(f"read {secs:.1f} s after it loaded, reading {facts['readings']}")
    if bits:
        where += f" ({'; '.join(bits)})"
    if facts.get("readable") is False:
        return f"{where}: it could not be read"
    if "failed" in facts:
        return f"{where}: reading it failed ({facts['failed']})"
    text = f"{where}: {facts['inputs']} input(s)"
    if usable := facts["usable"]:
        text += f"; usable: {_counts(usable)}"
    if hidden := facts["hidden"]:
        text += f"; not usable: {_counts(hidden)}"
    return text


async def observe(
    tab: Tab, hosts: list[str], allowed: Callable[[str, list[str]], bool]
) -> list[dict[str, object]]:
    """What the page and its frames held (:func:`_facts` of each), noted in the trace.
    Empty when the tab cannot say: a diagnostic never replaces what it explains."""
    try:
        frames = await login_form.survey(tab)
    except Exception as error:  # noqa: BLE001  PERMANENT(a diagnostic never replaces the answer it explains)
        _skipped("observe", error)
        return []
    facts = [_facts(frame, hosts, allowed) for frame in frames]
    login_trace.note(frames=facts)
    return facts


def _under_a_dialog(facts: list[dict[str, object]]) -> bool:
    """Whether inputs sit under an open dialog and none is usable anywhere."""
    under = False
    for one in facts:
        hidden = one.get("hidden")
        under = under or (isinstance(hidden, dict) and "under-dialog" in hidden)
    return under and not any(one.get("usable") for one in facts)


async def no_field(
    tab: Tab, hosts: list[str], allowed: Callable[[str, list[str]], bool]
) -> str:
    """The detail of "no form was found": the sentence, then (looked at: ...) what the
    page and its frames held (a host and counts only, never a value, a name or an id).
    The sentence alone when the tab cannot say."""
    sentence = "no username or password field was found on the page"
    facts = await observe(tab, hosts, allowed)
    if not facts:
        return sentence
    if _under_a_dialog(facts):
        sentence = (
            "a dialog is open over the page and covers its login form: close it "
            "(a cookie or consent banner?), then run the login again"
        )
    elif any(one["frame"] == "page" and one.get("usable") for one in facts):
        # The page was already the login URL and held an input a person could use, so
        # another URL is not what helps: a person watching it is.
        sentence += (
            "; the page has an input a person could use but none this login can tell "
            "for a sign-in form, so a person can watch it with "
            + login_cause.command(
                f"stealthy login try {login_trace.label() or 'LABEL'} --watch"
            )
        )
    return f"{sentence} (looked at: {'; '.join(_describe(one) for one in facts)})"


async def after_submit(tab: Tab) -> None:
    """Note the error or alert text the page shows after the submit: the page's own
    words, scrubbed of the username and password and cut to
    :data:`login_trace.ERROR_CAP` (a page that echoes what was typed is redacted)."""
    try:
        text = await login_form.error_text(tab)
    except Exception as error:  # noqa: BLE001  PERMANENT(a diagnostic never replaces the answer it explains)
        _skipped("after_submit", error)
        return
    if text:
        login_trace.note(error=login_trace.page_text(text, login_trace.ERROR_CAP))
