"""The sealed login: guards, then username, password, outcome (T-19366).

:func:`run` is what the ``login`` tool calls. It signs a stored account in to a
site inside a tab only this backend may touch (:mod:`login_seal`) and returns an
OUTCOME, never a credential: ``logged_in``, ``already_logged_in``, ``needs_totp``,
``needs_user``, ``rejected`` or ``use_provider``.

**The sequence** (the design's §6), every step of which is a guard or a cleanup:

1. the entry exists and is not frozen; the browser passes :func:`launch_refusal`;
2. :func:`login_seal.begin`, then a backend-owned tab opened BEHIND the caller's
   (``background=True``), marked internal and sealed. It is never adopted by
   ``tab_binding``, so the network interceptor and dynamic hooks never arm it;
3. navigate to the entry's ``login_url`` and wait up to :data:`FIELD_WAIT_S` for a
   field (:mod:`login_form`); an entry with no ``login_url`` (T-22231) opens its site's
   home page and, unless that is a session (:mod:`login_session`), finds the form itself
   (:mod:`login_discover`), as does one that shows none;
4. before EACH field, re-read that frame's URL from the browser (not from page
   script) and require :func:`origin_allowed`; a page that fails it gets nothing
   typed and the call raises;
5. type with :func:`login_frames.type_checked` (real key events, the field checked
   before each; :func:`login_live.wait` first), :func:`login_frames.before_enter`
   (field focused again, form target re-read), Enter, wait :data:`OUTCOME_WAIT_S`;
6. in ``finally``, always: clear every password field, close the tab, drop the
   seal. A call cancelled mid-login still runs the cleanup to its end.

Every exit, success or refusal, appends one audit line (:func:`vault_store.audit`).

**Where the secret is.** In one ``reveal()`` call, passed straight to the key
presses. It is in no exception message, log call, return value or audit line, and
:mod:`secret_registry` masks it if one is ever written by mistake.

**Rejected means frozen.** A password field that comes back after submit (a new
document with the form again, or the same document with the field emptied) is a
rejected password: the entry is frozen (:func:`vault_store.freeze`) so no caller
retries it into an account lockout, until a person runs ``stealthy login edit``.
A username step that does not advance, or a password input alone on ANOTHER page with
no new error (:mod:`login_step`, which also holds the label), is ``needs_user``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, TypeVar, cast

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import (
    browser_trust,
    debug_port_guard,
    login_cause,
    login_discover,
    login_evidence,
    login_form,
    login_frames,
    login_freeze,
    login_home,
    login_launch,
    login_live,
    login_seal,
    login_session,
    login_settle,
    login_step,
    login_trace,
    secret_registry,
    tab_open,
    vault_site,
    vault_store,
    window_sizing,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.login_frames import origin_allowed
from stealth_chrome_devtools_mcp.embedded.tool_errors import (
    ToolError,
    instance_not_found,
)

if TYPE_CHECKING:
    from nodriver import Browser, Tab

    from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager

#: Flags that let a page, a resolver or a certificate be something it is not: with
#: any of them the "this is the host in ``hosts``" check proves nothing. Owned by
#: ``browser_trust``, which also reads the environment, the profile and policy.
FORBIDDEN_FLAGS = browser_trust.FORBIDDEN_FLAGS

FIELD_WAIT_S = 15.0
OUTCOME_WAIT_S = 15.0
RELOAD_WAIT_S = 8.0
#: The longest a whole login may take: finding the form (at most 50 s: a login URL's
#: waits and re-reads, 15 + 8 + 2 s, and the walk with ``login_session.already``'s look
#: inside it, ``FALLBACK_BUDGET_S`` 25 s or a site-only entry's ``SITE_BUDGET_S`` 45 s),
#: then typing it (a two-step login with every wait spent is about 70 s). 50 + 70 =
#: 120 s. A provider login (``login_provider_account``) types nothing: about 100 s.
LOGIN_BUDGET_S = 120.0
#: The longest the caller waits for the cleanup (clear, close, verify). The cleanup
#: itself is not cancelled: it ends the seal when it finishes.
CLEANUP_BUDGET_S = 30.0
#: The cleanup's own steps. One that runs out leaves the tab not known closed, which
#: stays sealed until Chrome says it's gone: a hung browser hides a tab, never shows it.
CLEAR_BUDGET_S = 10.0
CLOSE_BUDGET_S = 15.0
POLL_S = 0.4
#: The delay between key presses; a person's, so a page's key handlers behave.
KEY_DELAY_S = 0.03
#: Outside-the-login-hosts must be seen on this many polls in a row (redirect chains).
_STABLE_POLLS = 2
#: A rejection (and the freeze it causes) needs POSITIVE evidence, seen on this
#: many polls in a row AND for at least this long: the login form is back in a NEW
#: document, or the page shows an error it did not show before Enter. An emptied
#: password field is not evidence: a single-page app blanks it while its request is
#: still in flight and signs in seconds later.
_REJECT_POLLS = 3
_REJECT_SETTLE_S = 2.0

FROZEN_REFUSAL = (
    "this login was rejected earlier and is frozen so it is not retried into an "
    "account lockout; a person must run {command}"
)


def launch_refusal(options: object, cmdline: list[str]) -> str | None:
    """Why this browser may NOT be used to log in, or ``None``.

    A proxy, a host-resolver rule or a relaxed certificate check lets the page on
    the other end be a different host than its URL says, so the origin check below
    would pass a phishing page. Every spelling Chrome accepts counts (``--flag``,
    ``-flag``, ``/flag``, any case, ``=value``): see :mod:`browser_trust`."""
    return browser_trust.switch_refusal(options, cmdline)


_T = TypeVar("_T")

#: What ``run`` answers: outcome, label, detail, ``closed_devtools_windows`` (DevTools
#: windows the login closed) and its ``trace`` (:mod:`login_trace`, never a secret).
LoginResult = dict[str, object]


#: What the login is doing now, for the message of a login that ran out of its
#: budget (never a secret: a fixed phrase per step).
_STEP: contextvars.ContextVar[str] = contextvars.ContextVar(
    "login_step", default="starting"
)


def _at(step: str) -> None:
    _STEP.set(step)
    login_trace.at(step)


#: The host a sign-in form was FOUND on by the walk of :mod:`login_discover` (empty
#: when the entry's own ``login_url`` showed it): in the detail and the audit line.
_FORM_HOST: contextvars.ContextVar[str] = contextvars.ContextVar(
    "form_host", default=""
)


#: The longest sentence a login says, secrets taken out (:func:`login_trace.scrub`).
_SAID_CAP = 1500

#: The label of the login being run, for the command a person is told to type.
_LABEL: contextvars.ContextVar[str] = contextvars.ContextVar("login_label", default="")
#: Its site when it names only that, ``""`` when its hosts are exact, ``None`` while
#: unknown (a command is then offered for no host).
_SITE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "login_site", default=None
)


class LoginTimedOutError(ToolError):
    """The login ran out of :data:`LOGIN_BUDGET_S`. Audited as ``timed_out``."""


async def run(
    browser_manager: BrowserManager, instance_id: str, label: str, caller: str
) -> LoginResult:
    """Log ``label``'s account in to ``instance_id``'s browser. See the module
    docstring. Returns ``{"outcome", "label", "detail", "trace"}``; raises
    ``ToolError`` for a refusal (locked, unknown, frozen, a browser or a page that
    fails a guard), whose message ends with the trace as one line."""
    outcome, facts = "error", {}
    token = login_trace.start(label)
    try:
        result = await _run(browser_manager, instance_id, label, caller)
    except vault_store.VaultLocked:
        outcome = "locked"
        raise
    except ToolError as error:
        # A timeout is its own outcome: the submit may already have gone through, so
        # it is not a refusal, and nothing says the site rejected the password.
        outcome = "timed_out" if isinstance(error, LoginTimedOutError) else "refused"
        facts = _explain(error, outcome)
        raise
    else:
        outcome = str(result["outcome"])
        login_trace.finish(outcome)
        login_cause.attach(result, label)
        for key in ("detail", "next"):  # nothing a page chose leaves unscrubbed
            result[key] = login_trace.scrub(result[key], _SAID_CAP)
        facts = {key: str(result[key]) for key in ("cause", "next", "detail")}
        result.setdefault("trace", login_trace.snapshot())
        return result
    finally:
        vault_store.audit(
            label,
            instance_id,
            caller,
            outcome,
            host=_FORM_HOST.get() or None,
            trace=login_trace.end(token),
            facts=facts,
        )


def _explain(error: ToolError, outcome: str) -> dict[str, str]:
    """End a refusal's message with its fix and the trace as one line (when a step was
    taken); the cause, fix and sentence the audit line keeps. Once per error (a
    provider's login runs another through :func:`run`)."""
    if done := vars(error).get("login_facts"):
        return done
    login_trace.finish(outcome)
    say, label = login_trace.scrub(str(error), _SAID_CAP), _LABEL.get()
    cause = login_cause.of(outcome, say)
    facts = {"cause": cause, "next": login_cause.fix(cause, label, say), "detail": say}
    say += login_cause.tail(cause, label, say)
    line = login_trace.compact(login_trace.snapshot())
    error.args = (f"{say} [trace: {line}]" if line else say,)
    vars(error)["login_facts"] = facts
    return facts


async def _run(
    browser_manager: BrowserManager, instance_id: str, label: str, caller: str
) -> LoginResult:
    try:
        entry = vault_store.entry(label)
    except KeyError:
        raise ToolError(
            f"there is no stored login named {label!r}; "
            f"{login_cause.command('stealthy login list')} shows the stored ones"
        ) from None
    login_trace.know(
        username=entry.get("username"),
        password=entry.get("password"),
        show_username=entry.get("show_username") is True,
    )
    _FORM_HOST.set("")
    _LABEL.set(label)
    _SITE.set("" if entry.get("login_url") else str(entry.get("site") or ""))
    if entry["kind"] == "provider":
        return await _provider(browser_manager, instance_id, label, caller, entry)
    if entry.get("frozen"):
        command = login_cause.command(f"stealthy login edit {label}")
        raise ToolError(FROZEN_REFUSAL.format(command=command))
    if held := login_step.cooling(label):  # a step after the password awaits a person
        return _answer(label, "needs_user", held, 0)
    answer, windows, closed = await sealed(
        browser_manager, instance_id, lambda tab: _sealed_login(tab, entry)
    )
    login_step.note(label, *answer)
    result = _answer(label, answer[0], answer[1], windows)
    if not closed:
        result["detail"] = f"{result['detail']}{UNCLOSED_NOTE}"
    return result


async def sealed(
    browser_manager: BrowserManager,
    instance_id: str,
    work: Callable[[Tab], Awaitable[_T]],
) -> tuple[_T, int, bool]:
    """Run ``work(tab)`` in a tab of this backend's own, sealed (:mod:`login_seal`), in
    ``instance_id``'s browser: ``(its answer, the DevTools windows closed meanwhile,
    whether the tab is known closed)``. The ONE place a sealed tab is begun, guarded,
    bounded by :data:`LOGIN_BUDGET_S` and cleaned up, for a login and for a person's
    walk to a sign-in form (:mod:`login_pin`) alike; raises :class:`LoginTimedOutError`
    when the budget runs out."""
    data = await browser_manager.get_instance(instance_id)
    if not data:
        raise instance_not_found(instance_id)
    browser = data["browser"]
    await login_launch.check(data.get("options"), browser)
    login_seal.begin(instance_id, int(browser.config.port))
    tab = None
    timed_out = False
    answer: _T | None = None
    windows = 0
    closed_before = debug_port_guard.closed_windows(browser)
    try:
        # A guard that ends mid-login (its connection dropped, the browser lives)
        # cancels it, its cleanup clears what it typed, and the caller is told why.
        async with debug_port_guard.watch(browser):
            # A page wait has its own bound but a CDP call has none: one Chrome never
            # answers (a key event that opened a popup, a tab closed under a command)
            # would hold the login and its seal for ever. The whole login is bounded,
            # and the cleanup below still runs when it is.
            budget = asyncio.timeout(LOGIN_BUDGET_S)
            try:
                async with budget:
                    _at("opening its tab")
                    tab = await _open_sealed_tab(browser, instance_id)
                    answer = await work(tab)
            except TimeoutError:
                if not budget.expired():
                    raise
                # Said AFTER the cleanup, below, when what became of the tab is
                # known. No freeze: nothing says the site rejected the password.
                timed_out = True
            else:
                windows = debug_port_guard.closed_windows(browser) - closed_before
    finally:
        closed = await _finish(browser_manager, instance_id, tab)
    if timed_out:
        raise LoginTimedOutError(
            f"the login did not finish within {LOGIN_BUDGET_S:g} s (the browser "
            "stopped answering) and was stopped; whether the form was already "
            "submitted is not known, and nothing further was typed"
            f" (it was {_STEP.get()})"
            + ("; its tab is closed" if closed else UNCLOSED_NOTE)
        )
    return cast("_T", answer), windows, closed


def _answer(label: str, outcome: str, detail: str, windows: int) -> LoginResult:
    """The result of a login that ended with ``outcome``: the detail gains where the
    form was found, the freeze of a rejection, or where to read the steps."""
    if _FORM_HOST.get():
        detail += f" (the sign-in form was found on {_FORM_HOST.get()})"
    if outcome == "rejected":
        detail += login_freeze.note(label)
    return {
        "outcome": outcome,
        "label": label,
        "detail": detail,
        "closed_devtools_windows": windows,
    }


async def _open_sealed_tab(browser: Browser, instance_id: str) -> Tab:
    """Open the login's own tab and seal it, with no moment in which it exists and
    can be reached: every target that is not in the list read BEFORE the open is
    held sealed (:func:`login_seal.hold_new`) until the tab is sealed by id.

    Before it opens, the browser must be guarded and hold no inspector
    (:func:`debug_port_guard.verify_clean`). If the open is cancelled or fails
    after Chrome made the tab but before it was sealed by id, the tab is closed by
    a task that outlives the cancellation, and stays held until it is gone."""
    await debug_port_guard.verify_clean(browser)
    await tab_open.update_targets(browser)
    known = [str(getattr(t.target, "target_id", t)) for t in browser.tabs]
    hold = login_seal.hold_new(instance_id, known)
    try:
        tab = await tab_open.open_tab(browser, "about:blank", background=True)
        tab_open.mark_internal(browser, tab)
        login_seal.seal_tab(instance_id, str(tab.target.target_id))
        # Headed, a tab opened BEHIND the current one reads hidden and drops keys
        # (Chrome 158, measured): focus emulation (F-1011) fixes that. Never adopted
        # (``tab_binding``), so armed here, before its first navigation, and kept
        # clear of the site's service worker (its cache is writable by an agent).
        await window_sizing.enable_focus_emulation(tab)
        await tab_open.bypass_service_workers(tab)
    except BaseException:
        task = asyncio.ensure_future(_discard_strays(browser, instance_id, known, hold))
        _STRAYS.add(task)
        task.add_done_callback(_STRAYS.discard)
        raise
    login_seal.release_new(instance_id, hold)
    return tab


_STRAYS: set[asyncio.Task[None]] = set()
_STRAY_SCANS = 3


async def _discard_strays(
    browser: Browser, instance_id: str, known: list[str], hold: frozenset[str]
) -> None:
    """Close every tab that appeared since ``known`` was read (the login's own, that
    nothing holds yet), then end the hold. A tab that will not close is kept sealed."""
    stray: set[str] = set()
    try:
        for scan in range(_STRAY_SCANS):
            with contextlib.suppress(Exception):
                await tab_open.update_targets(browser)
                for tab in browser.tabs:
                    target = str(getattr(tab.target, "target_id", tab))
                    if target not in known:
                        stray.add(target)
                        await tab_open.send(
                            browser, cdp.target.close_target, tab.target.target_id
                        )
            if scan < _STRAY_SCANS - 1:
                await asyncio.sleep(_CLOSE_RETRY_S)
        for target in stray:
            with contextlib.suppress(Exception):
                if await _is_open(browser, target):
                    login_seal.keep(instance_id, target)
    finally:
        login_seal.release_new(instance_id, hold)


async def _provider(
    browser_manager: BrowserManager,
    instance_id: str,
    label: str,
    caller: str,
    entry: dict[str, object],
) -> LoginResult:
    if "via" not in entry:  # signed in at the provider by hand: no password to type
        from stealth_chrome_devtools_mcp.embedded import login_provider_account as acct

        return await acct.run(browser_manager, instance_id, label, entry)
    via = str(entry["via"])
    login_trace.note(via=via)
    try:
        inner = await run(browser_manager, instance_id, via, caller)
    finally:
        _LABEL.set(label)  # the inner login named itself
    signed_in = inner["outcome"] in ("logged_in", "already_logged_in")
    return {
        "outcome": "use_provider" if signed_in else inner["outcome"],
        "label": label,
        "detail": "the provider account is signed in; use the site's own sign-in-with "
        "button, then choose that account"
        if signed_in
        else inner["detail"],
        "closed_devtools_windows": inner.get("closed_devtools_windows", 0),
        "trace": inner.get("trace", []),
    }


#: Said when the login tab could not be closed (it stays sealed, hidden from tools).
UNCLOSED_NOTE = (
    "; the login's own tab could not be closed and stays hidden from every tool "
    "until Chrome closes it or the browser is closed"
)
_CLOSE_ATTEMPTS = 3
_CLOSE_RETRY_S = 0.3
#: Cleanups in flight: a task the loop holds weakly could be collected mid-close.
_CLEANUPS: set[asyncio.Task[bool]] = set()


async def _finish(
    browser_manager: BrowserManager, instance_id: str, tab: Tab | None
) -> bool:
    """Clean up, close the tab, and ONLY THEN end the seal; ``True`` when the tab
    is gone.

    It runs as a task of its own behind a shield. A cancellation of the login
    (anyio's scopes are level-triggered: every ``await`` in a cancelled scope
    raises again) therefore raises HERE at once, while the task keeps going and
    ends the seal itself after the close, so there is never a moment when the tab
    is open and the seal is down."""
    task = asyncio.ensure_future(_cleanup(browser_manager, instance_id, tab))
    _CLEANUPS.add(task)
    task.add_done_callback(_CLEANUPS.discard)
    try:
        async with asyncio.timeout(CLEANUP_BUDGET_S):
            return await asyncio.shield(task)
    except TimeoutError:
        # The task goes on behind the shield and ends the seal itself; until it
        # does, the tab stays sealed. The caller is told it is not known closed.
        _warn("_finish", f"the cleanup took over {CLEANUP_BUDGET_S:g} s; not waiting")
        return False


async def _cleanup(
    browser_manager: BrowserManager, instance_id: str, tab: Tab | None
) -> bool:
    """Clear, close and verify; then end the seal (keeping a tab that stayed open
    sealed). Each step is tried even if the one before failed."""
    closed = True
    target = str(tab.target.target_id) if tab is not None else None
    try:
        if tab is not None:
            closed = False  # until the close is read back from the browser
            try:
                async with asyncio.timeout(CLEAR_BUDGET_S):
                    await login_form.clear_passwords(tab)
            except Exception as error:  # noqa: BLE001  PERMANENT(cleanup runs every step; the tab is closed next)
                _warn("_cleanup", f"clearing failed ({type(error).__name__})")
            try:
                async with asyncio.timeout(CLOSE_BUDGET_S):
                    closed = await _close_tab(browser_manager, instance_id, tab)
            except TimeoutError:
                _warn("_cleanup", f"closing the tab took over {CLOSE_BUDGET_S:g} s")
    finally:
        login_seal.end(instance_id, None if closed else target)
    if not closed:
        _warn("_cleanup", "the login tab could not be closed; it stays sealed")
    return closed


async def _close_tab(
    browser_manager: BrowserManager, instance_id: str, tab: Tab
) -> bool:
    """Close ``tab`` and check it is gone, retrying: ``close_tab`` answers
    ``False`` both for "already gone" and for "Chrome refused", so the answer is
    read from the browser's own target list."""
    browser = await browser_manager.get_browser(instance_id)
    if browser is not None and tab_open.is_closed(browser):
        return True  # T-25399: this backend closed it, and its tab with it
    target = tab.target.target_id
    for attempt in range(_CLOSE_ATTEMPTS):
        try:
            await browser_manager.close_tab(instance_id, str(target))
            if browser is not None and not await _is_open(browser, str(target)):
                return True
            if browser is not None:
                await tab_open.send(browser, cdp.target.close_target, target)
                if not await _is_open(browser, str(target)):
                    return True
        except Exception as error:  # noqa: BLE001  PERMANENT(a failed close is retried, then reported by the caller)
            _warn("_close_tab", f"closing the tab failed ({type(error).__name__})")
        if attempt < _CLOSE_ATTEMPTS - 1:
            await asyncio.sleep(_CLOSE_RETRY_S)
    return False


def _warn(where: str, what: str) -> None:
    debug_logger.log_warning("login_flow", where, what)


async def _is_open(browser: Browser, target: str) -> bool:
    """Whether Chrome still lists ``target`` (read fresh, not from a cache)."""
    await tab_open.update_targets(browser)
    return tab_open.find(browser, target) is not None


# ---------------------------------------------------------------- page reads


def _frame_url(tree: cdp.page.FrameTree, frame_id: str | None) -> str:
    """The URL Chrome reports for ``frame_id`` (the main frame when ``None``).

    From the browser's frame tree, not from page script: a page cannot make
    ``location`` lie to this check. A page that failed to load reports its
    ``chrome-error://`` URL, which no host list admits."""
    stack = [tree]
    while stack:
        node = stack.pop()
        if frame_id is None or str(node.frame.id_) == frame_id:
            return str(node.frame.url or "")
        stack.extend(node.child_frames or [])
    return ""


async def _main(tab: Tab) -> tuple[str, str]:
    """``(URL, loader id)`` of the main frame: the loader id changes with every
    new document, which is how "the page reloaded" is told from "the page stayed"."""
    tree = await tab.send(cdp.page.get_frame_tree())
    url = _frame_url(tree, None)
    login_trace.page(url, tree.frame.loader_id)
    return url, str(tree.frame.loader_id)


Ready = Callable[[dict[str, bool], str], bool]


def land(hosts: list[str], url: str) -> None:
    """Tell a walk's gate where the main frame now is (``vault_site.DiscoveryHosts``,
    which a person's ``add`` and ``pin`` use and a login never does)."""
    if isinstance(hosts, vault_site.DiscoveryHosts):
        hosts.land(url)


async def _wait_for(
    tab: Tab,
    seconds: float,
    ready: Ready,
    hosts: list[str] | None = None,
    early: Callable[[Tab], Awaitable[bool]] | None = None,
) -> tuple[dict[str, bool], str]:
    """Poll ``(probe, main URL)`` until ``ready(probe, url)``, ``early(tab)`` or the
    time is up; the last reading either way. ``hosts`` is told where the page lands."""
    deadline = time.monotonic() + seconds
    while True:
        state = await login_form.probe(tab)
        login_trace.fields(state)
        url, _loader = await _main(tab)
        land(hosts or [], url)
        if ready(state, url) or time.monotonic() >= deadline:
            return state, url
        if early is not None and await early(tab):
            return state, url
        await asyncio.sleep(POLL_S)


# ---------------------------------------------------------------- the login


async def _navigate(tab: Tab, url: str) -> str | None:
    """Load ``url`` in the sealed tab: ``None``, or Chrome's own net error name
    (``net::ERR_...``, never page content) when it could not be loaded."""
    navigated = await tab.send(cdp.page.navigate(url))
    if len(navigated) > 2 and navigated[2]:  # noqa: PLR2004  PERMANENT(errorText of Page.navigate)
        return str(navigated[2])
    return None


def ops(
    tab: Tab, hosts: list[str], home: str = "", site: str = ""
) -> login_discover.Ops:
    """The tab, navigation, URL read, host gate and landing note the walk of
    :mod:`login_discover` uses (looked up at call time, so each stays one function)."""
    return login_discover.Ops(
        tab,
        lambda url: _navigate(tab, url),
        lambda: _main(tab),
        login_home.gate(hosts, home),
        lambda url: land(hosts, url),
        _at,
        site,
    )


def _edit(flags: str) -> str:
    """The command a person runs to change this login."""
    return login_cause.command(f"stealthy login edit {_LABEL.get() or 'LABEL'} {flags}")


def _no_form_found(site: str, why: str) -> tuple[str, str]:
    return (
        "needs_user",
        f"no sign-in form was found on {site} ({why}); a person can give the "
        f"sign-in page with {_edit('--login-url https://...')}",
    )


async def _find_form(
    tab: Tab, entry: dict[str, object], hosts: list[str]
) -> login_discover.Found | tuple[str, str]:
    """The page that shows the sign-in form, or the outcome that ends the login.

    Most specific first. An entry's own ``login_url`` is opened first, exactly as it
    always was. When it shows no form AND the root of that URL's own host may be typed
    on by the entry's host list (no entry is widened), that page is walked next
    (:func:`login_discover.discover`), so a sign-in page that moved is found again; if
    that finds nothing the login URL's own outcome stands. An entry with no
    ``login_url`` goes straight to the walk from its site's home page.

    One convention for "the page shows no form": the ``needs_user`` outcome, for both
    kinds of entry (a person must give the page). A ``ToolError`` is a refusal or a
    failure of the machinery, never a page that was merely not what was hoped."""
    login_url = entry.get("login_url")
    site = str(entry.get("site") or urllib.parse.urlsplit(str(login_url)).hostname)
    stopped: tuple[str, str] | None = None
    if login_url is not None:
        _at("loading the login page")
        error = await _navigate(tab, str(login_url))
        if error:
            return "needs_user", (
                f"the login page could not be loaded ({error}); a person can correct "
                f"it with {_edit('--login-url https://...')}"
            )
        _at("waiting for the login form")
        began = time.monotonic()
        state, url = await _wait_for(
            tab, FIELD_WAIT_S, login_form.strong_form, early=login_settle.empty
        )
        waited = time.monotonic() - began
        if not (_has_form(state, url) or _moved_on(url, hosts, str(login_url))):
            # A clean profile's FIRST visit to some sites (Newegg's SSO, measured) only
            # sets the cookie their page needs and shows an error page: load it again.
            _at("loading the login page again")
            if waited < FIELD_WAIT_S:  # the page settled empty: no need to wait it out
                login_trace.note(reload=login_settle.said(waited))
            if not await _navigate(tab, str(login_url)):
                more = max(RELOAD_WAIT_S, FIELD_WAIT_S - waited)
                state, url = await _wait_for(tab, more, login_form.strong_form)
        if _has_form(state, url):
            return login_discover.Found(state, url, str(login_url))
        stopped = await _no_form(tab, hosts, str(login_url), url)
        home = f"https://{urllib.parse.urlsplit(str(login_url)).hostname}/"
        if stopped[0] != "needs_user" or not origin_allowed(home, hosts):
            return stopped
        budget = login_discover.FALLBACK_BUDGET_S
    else:
        home, budget = f"https://{site}/", login_discover.SITE_BUDGET_S
    trusted = login_discover.trusted_hosts(site)  # + the hosts a person recorded
    if login_url is None:
        trusted |= frozenset(hosts)
    began = time.monotonic()
    signed, walk = await login_session.already(ops(tab, hosts, site=site), home)
    if signed:
        return "already_logged_in", signed  # a session: no sign-in link is followed
    budget = login_session.remaining(budget, began)  # the look is part of the walk
    found = await login_discover.discover(walk, home, trusted, budget)
    if isinstance(found, login_discover.Found):
        _FORM_HOST.set(urllib.parse.urlsplit(found.url).hostname or "")
        return found
    return stopped or _unfound(site, hosts, found)


def _unfound(
    site: str, hosts: list[str], found: login_discover.Blocked | str
) -> tuple[str, str]:
    """The outcome of a walk that reached no form: the host it was kept from (a host of
    the site this login does not allow), else why there was none."""
    if isinstance(found, login_discover.Blocked):
        return login_frames.not_allowed(_LABEL.get(), hosts, found.host, _SITE.get())
    return _no_form_found(site, found)


async def _sealed_login(tab: Tab, entry: dict[str, object]) -> tuple[str, str]:
    try:
        hosts = vault_site.hosts_of(entry)
    except vault_site.SiteError as exc:  # a vault edited by hand: nothing is typed
        raise ToolError(f"this login's site cannot limit a password: {exc}") from None
    found = await _find_form(tab, entry, hosts)
    if not isinstance(found, login_discover.Found):
        return found
    state, _url, form_url, home = found
    home = login_home.page(entry) or home  # a home_url wins: it is only ever read
    if state["otp"] and not (state["username"] or state["password"]):
        return _TOTP
    await login_frames.observe(tab, hosts, origin_allowed)
    if refusal := await _framed_elsewhere(tab, hosts, state):
        return refusal
    if state["username"]:
        field = await _type_into(tab, "username", entry["username"], hosts)
        if field is None:
            return "needs_user", "the username field did not take all of the typed text"
        if not state["password"]:
            _at("checking where the form sends the username, again")
            await login_frames.before_enter(tab, _gate(hosts), field, "username")
            stopped = await _after_username(tab, hosts, field)
            if stopped is not None:
                return stopped
    return await _password_step(tab, entry, hosts, form_url, home)


_TOTP = ("needs_totp", "a one-time code is being asked for")


async def url_in(tab: Tab, tree: cdp.page.FrameTree, frame_id: str | None) -> str:
    """The URL the browser reports for ``frame_id`` (the top frame when ``None``): its
    place in the tab's frame tree, or, for a frame another process serves, its own
    target (never page script)."""
    return _frame_url(tree, frame_id) or (
        await login_form.remote_frame_url(tab, frame_id) if frame_id else ""
    )


def _gate(hosts: list[str]) -> login_frames.Gate:
    """This module's host gate, label and URL readers (looked up at call time)."""
    return login_frames.Gate(
        hosts, _LABEL.get(), url_in, origin_allowed, land, _SITE.get()
    )


async def _framed_elsewhere(
    tab: Tab, hosts: list[str], state: dict[str, bool]
) -> tuple[str, str] | None:
    """:func:`login_frames.framed_elsewhere` with this module's gate and label."""
    return await login_frames.framed_elsewhere(tab, _gate(hosts), state)


def _has_form(state: dict[str, bool], _url: str) -> bool:
    return state["username"] or state["password"] or state["otp"]


async def _after_username(
    tab: Tab, hosts: list[str], field: login_frames.Field
) -> tuple[str, str] | None:
    """Enter after the username, then wait for the password step. ``None`` means
    it is showing; otherwise the outcome that ends the login."""
    _at("pressing Enter after the username")
    await login_frames.press_enter(tab, field, "username")
    _at("waiting for the password step")
    state, url = await _wait_for(
        tab,
        OUTCOME_WAIT_S,
        lambda s, u: s["password"] or s["otp"] or _left(u, hosts),
        hosts,
    )
    if state["password"]:
        return None
    if state["otp"]:
        return _TOTP
    if _left(url, hosts) and (gone := login_frames.moved_to(_gate(hosts), url)):
        return gone  # the password step is on a host this login does not allow
    return "needs_user", "the page did not ask for a password after the username"


_Baseline = login_step.Baseline


async def _password_step(
    tab: Tab,
    entry: dict[str, object],
    hosts: list[str],
    form_url: str,
    home: str | None = None,
) -> tuple[str, str]:
    field = await _type_into(tab, "password", entry["password"], hosts)
    _at("reading the form after the password was typed")
    typed = await login_form.probe(tab)
    if field is None or not typed["password_has_value"]:
        return "needs_user", "the password field did not take the typed text"
    url, before = await _main(tab)
    urls = login_evidence.urls_for(hosts, url)
    marks = await login_evidence.session_marks(tab, urls)
    baseline = _Baseline(urls, marks, form_url, bool(typed.get("error")), home, url)
    _at("checking where the form sends the password, again")
    await login_frames.before_enter(tab, _gate(hosts), field, "password")
    _at("pressing Enter after the password")
    await login_frames.press_enter(tab, field, "password")
    _at("waiting for the page's answer")
    answer = await _outcome(tab, hosts, before, baseline)
    if answer[0] not in ("logged_in", "already_logged_in"):
        _at("reading what the page shows")
        await login_frames.after_submit(tab)
    return answer


def _left(url: str, hosts: list[str]) -> bool:
    """Whether the page is on a real web host that is not one of ``hosts``."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme in ("http", "https") and not origin_allowed(url, hosts)


async def _no_form(
    tab: Tab, hosts: list[str], login_url: str, url: str
) -> tuple[str, str]:
    """No field showed up. A page that sent the browser on (off the login hosts,
    or to another path of them) and still shows no form, on two polls in a row, is
    a signed-in session (``already_logged_in``); anything else is an unknown form."""
    for attempt in range(_STABLE_POLLS):
        if not _moved_on(url, hosts, login_url) or any(
            (await login_form.probe(tab)).values()
        ):
            return "needs_user", await login_frames.no_field(tab, hosts, origin_allowed)
        if attempt < _STABLE_POLLS - 1:
            await asyncio.sleep(POLL_S)
            url, _loader = await _main(tab)
    return "already_logged_in", "the login page sent the browser on without a form"


def _moved_on(url: str, hosts: list[str], login_url: str) -> bool:
    if _left(url, hosts):
        return True
    here, there = urllib.parse.urlsplit(url), urllib.parse.urlsplit(login_url)
    return here.scheme in ("http", "https") and (
        here.hostname,
        here.path.rstrip("/"),
    ) != (there.hostname, there.path.rstrip("/"))


async def _type_into(
    tab: Tab, kind: str, text: object, hosts: list[str]
) -> login_frames.Field | None:
    """Type ``text`` into the visible ``kind`` field, after three checks, each read
    from the browser (never from page script): the field's own frame is on a login
    host, the TOP frame is too (a login host's page framed inside another site is
    not typed into), and the form around the field submits to a login host.

    The field (the very element the gate judged and the keys went to) when it then
    holds as many characters as were typed. A dropped key would otherwise submit a
    WRONG username or password, which the site rejects and the vault then FREEZES a
    good entry for; ``None`` ends the login as ``needs_user`` with nothing submitted."""
    _at(f"looking for the {kind} field")
    await debug_port_guard.verify_clean(tab.browser)
    found = await login_form.find_field(tab, kind)
    if found is None:
        raise ToolError(f"the {kind} field went away before it could be typed into")
    element, frame_id = found
    if why := await login_frames.type_gate(tab, _gate(hosts), element, frame_id):
        raise ToolError(why)
    value = text.reveal() if isinstance(text, secret_registry.Secret) else str(text)
    _at(f"waiting for the {kind} field's frame")
    await login_live.wait(tab, frame_id)
    _at(f"typing the {kind}")
    if kind == "username":
        login_trace.typed_username(value)
    await login_frames.type_checked(tab, element, value, KEY_DELAY_S, kind)
    _at(f"reading back the {kind}")
    return element if await login_frames.holds(tab, element, len(value), kind) else None


async def _snapshot(
    tab: Tab, hosts: list[str]
) -> tuple[dict[str, bool], str, str | None]:
    """``(probe, main URL, loader id)`` of ONE document, a form only counting in the
    page itself or a frame on the login's hosts: the loader id is read before
    and after the probe, and is ``None`` when they differ (a navigation committed
    between the reads, so the probe may describe the page that was just left)."""
    _url, first = await _main(tab)
    state = await login_form.probe(tab, allowed=lambda url: origin_allowed(url, hosts))
    login_trace.fields(state)
    url, second = await _main(tab)
    return state, url, second if first == second else None


async def _outcome(
    tab: Tab, hosts: list[str], before: str, baseline: _Baseline
) -> tuple[str, str]:
    """After the password's Enter: what did the page do?

    ``logged_in`` needs positive evidence (:func:`_verdict`). ``rejected`` (which
    freezes the entry) needs the login form back in a NEW document, or an error the
    page did not show before, on :data:`_REJECT_POLLS` polls in a row and for
    :data:`_REJECT_SETTLE_S`; an emptied field alone is ``needs_user`` at the end."""
    deadline = time.monotonic() + OUTCOME_WAIT_S
    settled = 0
    watch = login_step.Watch(_REJECT_POLLS, _REJECT_SETTLE_S)
    typed_at = baseline.at or baseline.login_url
    while True:
        state, url, loader = await _snapshot(tab, hosts)
        land(hosts, url)
        if loader is None:
            settled = 0
            watch.reset()
        else:
            reloaded = loader != before
            if state["otp"] and not state["password"]:
                return "needs_totp", "a one-time code is being asked for"
            if state["password"]:
                settled = 0
                if said := watch.read(typed_at, url, state, baseline.error, reloaded):
                    return said  # a step is never a freeze (:mod:`login_step`)
            elif state["username"] and reloaded:
                return "needs_user", "the page went back to its first step"
            elif _left(url, hosts) or reloaded:
                watch.reset()
                settled += 1
                if settled >= _STABLE_POLLS:
                    return await _verdict(tab, hosts, url, baseline)
            else:
                settled = 0
                watch.reset()
        if time.monotonic() >= deadline:
            return "needs_user", "the page gave no clear answer within the time limit"
        await asyncio.sleep(POLL_S)


async def _verdict(
    tab: Tab, hosts: list[str], url: str, baseline: _Baseline
) -> tuple[str, str]:
    """The page settled with no login form: ``logged_in`` only on evidence, and
    ``needs_user`` whenever the evidence is ambiguous.

    ONE rule for every kind of entry (:func:`_confirm`): the site's own home page,
    opened afresh, must stay on the entry's hosts, settle, and show no form and no
    "sign in". A cookie alone proves nothing (sites set one on every response, a
    "locked" page included), and neither does being sent to another page or host
    (a sign-in URL is redirected for reasons other than a session). What comes first
    is only a reason to ask: a cookie for the login hosts that is new or changed
    since before Enter, or the page leaving them (their cookies are not ours to
    read)."""
    left = _left(url, hosts)
    if not left:
        now = await login_evidence.session_marks(
            tab, login_evidence.urls_for(hosts, url) or baseline.urls
        )
        if not login_evidence.gained(baseline.marks, now):
            return (
                "needs_user",
                "the page changed after the password but gave no sign of a session "
                "(no cookie was set and it did not leave the login's hosts); look "
                "at it",
            )
    # a walked entry asks the page the walk started from; else the root of the host
    # the page is on, or of the login's own host when it left them
    home = baseline.home or login_home.root(baseline.login_url if left else url)
    seen = "" if left else await login_home.seen(tab, hosts, url)
    lead = "the page left the login's hosts" if left else "a cookie was set"
    return await _confirm(tab, hosts, home, lead, seen)


async def _confirm(
    tab: Tab,
    hosts: list[str],
    home: str,
    lead: str = "a cookie was set",
    seen: str = "",
) -> tuple[str, str]:
    """Was the sign-in taken? Ask ``home`` (:func:`login_discover.signed_in`): it must
    be on the entry's hosts, settle, and show neither a form nor a "sign in". Anything
    but that clear answer is ``needs_user`` with the reason, never a guessed
    ``logged_in``; it also names the command that points the entry at the page that
    does show the account (:func:`login_home.advice`, ``seen`` a page this run saw
    signing out)."""
    why = await login_discover.signed_in(ops(tab, hosts, home), home)
    if why is not None:
        detail = f"{lead}, but {why}; look at it"
        return "needs_user", login_home.advice(detail, _LABEL.get(), home, seen)
    return (
        "logged_in",
        "signed in (a session cookie, and the site's home page offers no sign-in)"
        if lead == "a cookie was set"
        else "signed in (the page left the login's hosts, and the site's home page "
        "offers no sign-in)",
    )
