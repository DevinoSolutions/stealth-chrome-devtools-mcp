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
"""

from __future__ import annotations

import re
import urllib.parse
from typing import TYPE_CHECKING, NamedTuple

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_form,
    login_trace,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nodriver import Tab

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
    gate on a URL and the note of where the main frame landed."""

    hosts: list[str]
    label: str
    url_in: UrlIn
    allowed: Callable[[str, list[str]], bool]
    land: Callable[[list[str], str], None]


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


_SAFE_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")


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
    if parts.scheme not in ("http", "https") or not _SAFE_HOST.fullmatch(host):
        return None
    # a path that is already percent-encoded keeps its escapes (%20 stays %20, not
    # %2520); a bare "%" that starts none is escaped, and the rest is quoted
    path = re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", parts.path or "/")
    path = urllib.parse.quote(path, safe="/%")
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{path}"


def allow_command(label: str, hosts: list[str], host: str) -> str:
    """The ONE command that lets the login be typed on ``host`` as well as where it
    may be now. ``--host`` REPLACES the allowed hosts, so the current ones are named
    too (a site-only login's are its site, ``www.`` and what a person recorded). Every
    piece is checked shell-safe first (:data:`_SAFE_HOST`; a label is a vault label):
    a page that is not gets the bare command, which a person completes at a
    terminal."""
    named = f"stealthy login edit {label or 'LABEL'}"
    allowed = [*hosts, host]
    if not all(_SAFE_HOST.fullmatch(name) for name in allowed):
        return named
    names = " ".join(f"--host {name}" for name in dict.fromkeys(allowed))
    return f"{named} {names}"


def not_allowed(label: str, hosts: list[str], host: str) -> tuple[str, str]:
    """The ``needs_user`` outcome of a walk to the sign-in form that met ``host``, a
    host of the site this login does not allow (:class:`login_discover.Blocked`): which
    host, where the password may be typed, that nothing was, and the command that
    allows it."""
    login_trace.note(gate=f"not visited: the sign-in is on {_shown(host)}")
    return (
        "needs_user",
        f"the sign-in is on {_shown(host)}, which this login does not allow (it may be "
        f"typed on {', '.join(hosts)} only), so nothing was typed; if that is this "
        "site's own sign-in host, a person can run "
        + login_cause.command(allow_command(label, hosts, host)),
    )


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
    command = allow_command(gate.label, gate.hosts, host)
    login_trace.note(gate=f"not typed: the form is in a frame on {_shown(host)}")
    return (
        "needs_user",
        f"the sign-in form is in a frame on {_shown(host)}, which this login does not "
        "allow, so nothing was typed; a person can allow it with "
        + login_cause.command(command),
    )


async def type_gate(tab: Tab, gate: Gate, kind: str, frame_id: str | None) -> str:
    """The three checks before a ``kind`` field is typed into, each read from the
    browser (never from page script): the field's own frame is on a login host, the TOP
    frame is too (a login host's page framed inside another site is not typed into),
    and the form around the field submits to a login host.

    ``""`` when all pass; otherwise a clause for the refusal that says which check
    failed, on which host, and the command that would allow it when one would."""
    tree = await tab.send(cdp.page.get_frame_tree())
    top_url = await gate.url_in(tab, tree, None)
    gate.land(gate.hosts, top_url)
    frame_url = await gate.url_in(tab, tree, frame_id)
    checks = [("the form's frame", frame_url), ("the page around it", top_url)]
    for what, url in checks:
        if not gate.allowed(url, gate.hosts):
            return _refused(gate, what, url)
    action = await login_form.form_action(tab, kind, frame_id)
    if action is not None and not gate.allowed(action, gate.hosts):
        return _refused(gate, "the form's action", action)
    login_trace.note(
        gate="typing allowed",
        hosts={"page": _shown(_host(top_url)), "form": _shown(_host(frame_url))},
    )
    return ""


def _refused(gate: Gate, what: str, url: str) -> str:
    host = _host(url)
    login_trace.note(gate=f"not typed: {what} is on {_shown(host)}")
    clause = f": {what} is on {_shown(host)}"
    if host and gate.allowed(url, [host]):
        command = allow_command(gate.label, gate.hosts, host)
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
