"""Selector resolution that survives CDP document-node invalidation.

nodriver resolves a selector in two *non-atomic* CDP round-trips:
``DOM.getDocument`` returns the document root nodeId, then
``DOM.querySelector(root, selector)`` uses it (``Tab.select`` / ``Tab.find`` and
the raw ``DOM.querySelectorAll`` path both do this). When a
``DOM.documentUpdated`` fires between the two -- which any DOM mutation triggers
(a click that starts a fetch, a dynamic re-render, a clone target inside live
content) -- CDP invalidates the just-fetched nodeId and the second call raises
``ProtocolException: Could not find node with given id [code: -32000]``.

That error's defined meaning is "the nodeId is stale; re-fetch the document".
The correct handling is to re-resolve against a fresh document, which nodriver
does on the next call (it re-issues ``DOM.getDocument``). This module is the one
place selectors resolve through, so every selector-driven tool inherits the
recovery instead of surfacing an intermittent -32000 to callers -- and to real
users -- under DOM churn.

nodriver has a second, unrelated race with the same "retry clears it" shape, so
it recovers here too. ``Tab.select_all`` awaits the tab, and ``Tab.wait``
registers page-event handlers (``FrameStoppedLoading`` and friends) then drops
them in a ``finally`` via ``Connection.remove_handler``, whose cleanup is a bare
``del self.handlers[evt_dom]``. That delete removes the whole key rather than
just this handler, so when two ``wait``s overlap on one tab the second one's
cleanup finds the key gone and raises ``KeyError(<cdp event class>)``.

The recovery is keyed to those two exact signals and bounded: a genuinely
absent selector still surfaces as the normal not-found/timeout after the final
attempt, and any other ``ProtocolException`` -- or any ``KeyError`` not naming a
``nodriver.cdp`` event class -- propagates unchanged.

``recoverable_race`` is the one home for "is this exception one of those two".
Paths that resolve no selector ask it too rather than re-listing the signals:
``browser_manager.navigate`` reaches the handler-cleanup ``KeyError`` through
``Tab.get`` (which awaits the tab) and consults this function to decide whether
its own single stale-tab retry applies (F-824).

One document at a time: why resolving is serialised per tab (F-884)
-------------------------------------------------------------------
Retrying is the right handling for a race the page LOST. It is the wrong
handling for a race this module STARTS, and every resolution below starts one:
``DOM.getDocument`` does not merely read the document, it **resets this CDP
session's node-id bindings**. Measured on Chrome 152 -- a session's own
re-fetch kills the ids it just handed out, while a *second* connection to the
same target leaves them untouched, so the binding table is per CDP session,
which is per nodriver ``Connection``/``Tab`` object. Two overlapping
resolutions on one tab therefore always lose: A fetches the document, B fetches
it and resets the table, A's query uses an id that no longer exists.

That much the retry above could absorb. What it cannot absorb is nodriver's
handling of the resulting error. ``Tab.query_selector`` / ``query_selector_all``
answer a ``ProtocolException`` by sending ``DOM.disable()`` *before* re-raising,
and that send is itself a round trip that fails -- with ``-32000 "DOM agent
hasn't been enabled"`` -- once a sibling has already disabled the agent. The
failure REPLACES the stale-node error, so ``recoverable_race`` never sees the
marker it classifies on and the caller gets a bare -32000 instead of a retry.
Measured at three concurrent ``wait_for_element`` calls on one tab: every round
raised it, and at five concurrent, three of five did.

So the fix is not a wider marker list -- it is to stop generating the race.
``_document_lock`` gives each tab one ``asyncio.Lock``, held around exactly
ONE thing: nodriver's single-shot ``getDocument`` + query pair
(``Tab.query_selector`` / ``query_selector_all`` / ``find_element_by_text`` /
``find_elements_by_text``). The lock's scope is the tab OBJECT because the
state it guards is, and it is taken by every function here, so no
selector-resolving path can opt out.

The disable itself is not gone from the tree, and this module does not pretend
it is. ``find_elements_by_text`` -- the XPath path -- ends by sending
``dom.disable()`` bare, AFTER its answer is built, so a failure there discards a
resolution that SUCCEEDED. ``Tab.xpath`` swallows exactly that call and says so
in a comment; calling ``find_elements_by_text`` directly loses the swallow, so
:func:`_xpath_matches` re-makes it, named and bounded to one repeat. That is the
only tolerance for this error in the module: it is never a ``recoverable_race``.

The WAIT is this module's, and it happens outside the lock
-----------------------------------------------------------
nodriver's ``select``/``find``/``select_all``/``xpath`` bundle a poll loop into
the same call as the query. The first cut of this fix held the lock around
those, and the review measured what that costs through the real handlers: a
``wait_for_element`` with a ONE-second caller timeout held the tab's lock for
10.5 s (nodriver's default wait), a sibling ``query_elements`` that answered in
0.25 s answered in 10.56 s, and a waiter for ``#late`` starved the concurrent
click that would have CREATED ``#late`` -- ``True @ 1.08 s`` became
``False @ 10.71 s``, a wrong answer rather than a slow one. Four concurrent
absent-selector resolutions blew the tool's own 30 s ``_with_cdp_timeout``.

So the polling is done here, in ``_wait_for``: one locked single-shot query,
then -- with the lock released -- a ``_POLL_SECONDS`` sleep, bounded by the
caller's own deadline, and again. A concurrent action lands between polls; a
waiter never holds the tab hostage; a caller's ``timeout`` means what it says.
The defaults and the interval are nodriver's own, so a caller that passed no
timeout waits exactly as long as it did before. ``timeout=0`` is one query.

One default, both languages. nodriver waits 10 s in ``select``/``find``/
``select_all`` and 2.5 s in ``xpath``, for no stated reason; this module
advertises ONE contract for CSS and XPath (see the detection contract below)
and now spends ONE budget for both. The cost is named rather than hidden: a
genuinely absent XPath takes 10 s to answer "not found" where it used to take
2.5 s. A caller that wants less passes ``timeout``.

What that still costs, and what it does not:

* the lock is held for one CDP round trip pair at a time, so concurrent
  resolutions interleave at that granularity; a genuinely slow single query
  (a huge document) still delays a sibling by its own duration;
* it does NOT make a node id safe to hold across calls. ``query_selector_all``
  hands back raw ids and its caller owns them once the lock is released -- the
  cloner engine holds one across five further CDP calls, and a sibling
  resolution between any two of them still invalidates it. That exposure is
  named in ``audit/stage2/finding_F884_concurrent_dom_queries.md`` §6 and is
  not this lock's job;
* it is not re-entrant, and nothing here needs it to be: no function in this
  module calls another, so a resolution never nests inside a held lock.

CSS or XPath: the detection contract (F-831)
--------------------------------------------
Every selector-taking tool advertises "CSS selector or XPath", so choosing
between the two languages is part of resolving a selector and lives here, not
in a tool body. ``xpath_expression`` is THE one place that choice is made; it is
purely syntactic (it never inspects the page) and therefore deterministic:

* an explicit ``xpath=`` prefix (case-insensitive) is XPath, and the prefix is
  stripped before dispatch -- ``xpath=./tr[1]`` is how a caller asks for a form
  the unprefixed rules below deliberately do not claim;
* otherwise a selector whose first non-space character is ``/`` or ``(`` is
  XPath: ``//a``, ``/html/body``, ``(//div)[1]``. No CSS selector may begin with
  either character, so nothing is taken from CSS -- and ``//`` (all the deleted
  ``query_elements`` branch ever accepted) still lands here;
* everything else is CSS: ``#id``, ``.cls``, ``div > a``, ``a[href]``. Note
  ``.`` stays CSS -- ``.foo`` is a class selector far more often than a relative
  XPath, which is what the explicit prefix exists for.

Both XPath paths are ``DOM.performSearch``/``getSearchResults`` --
``find_elements_by_text`` for ``Element`` results (F-884; never ``Tab.xpath``,
whose bundled poll loop is the thing ``_wait_for`` owns) and the raw pair in
``_xpath_node_ids`` for node ids -- and both run inside the very same
``_resolve_with_recovery`` the CSS paths use: one lock, one retry loop, one
classifier, both languages.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import weakref
from typing import TYPE_CHECKING, TypeVar

from nodriver import cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    click_target,
    element_lineage,
    frame_scope,
    page_natives,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nodriver import Element, Tab
    from nodriver.cdp.dom import NodeId

_T = TypeVar("_T")


# Blink's blanket reply when a query reached the renderer and failed THERE
# (``ServerError("DOM Error while querying")``): a document swapped out mid-query
# and a selector its parser rejects both arrive as this one string (F-828).
_QUERY_FAILED = "DOM Error while querying"

# Exact CDP message fragments for a query the document invalidated underneath.
# Matched on message TEXT and never on the numeric code: nodriver only fills
# ``ProtocolException.code`` from the CDP error object, and the same failure
# arrives both ways -- STEALTH-CHROME-DEVTOOLS-MCP-23 carries -32000 while
# STEALTH-CHROME-DEVTOOLS-MCP-3F carries no code at all (F-828).
_STALE_NODE_MARKERS = (
    # The nodeId fetched by DOM.getDocument no longer exists when
    # DOM.querySelector[All] uses it.
    "Could not find node with given id",
    # The swapped document's form of the same race. The invalid selector that
    # shares the string is told apart before it gets here
    # (:func:`_reject_invalid_selector`).
    _QUERY_FAILED,
    # The TEXT path's form of the same race (T-10034, STEALTH-…-EQ): nodriver's
    # ``find_element_by_text`` is ``DOM.performSearch`` then
    # ``DOM.getSearchResults``, and a document reset between the two drops the
    # search session the second one names.
    "No search session with given id found",
)

# Package of the CDP event classes nodriver keys its handler table by. A KeyError
# carrying one of these classes is nodriver's own bookkeeping race, never a
# lookup miss in our code or a caller's.
_CDP_EVENT_PACKAGE = "nodriver.cdp"

# A DOM.documentUpdated burst settles within a few frames, so a small bounded
# number of re-resolves clears the race; past that the selector is treated as
# genuinely unresolvable and the stale-node error is surfaced to the caller.
_MAX_RESOLVES = 3
_SETTLE_SECONDS = 0.05

# The wait this module owns (F-884). Both numbers are nodriver's own, so a
# caller that passed no timeout waits exactly as long as it did when nodriver
# did the polling: ``Tab.select``/``find``/``select_all`` default to 10 s and
# sleep 0.5 s between tries. They are NOT env knobs -- a caller that wants a
# different bound passes ``timeout``.
_DEFAULT_WAIT_SECONDS = 10.0
_POLL_SECONDS = 0.5


# --- One document at a time, per tab (F-884) ---------------------------------
# Keyed by ``id(tab)`` and not by the tab itself because nodriver's
# ``Connection`` defines ``__eq__`` and no ``__hash__``, which makes every
# ``Tab`` unhashable -- it cannot key a dict, weak or otherwise. The finalizer
# is what makes the id safe: the entry is dropped when the tab is collected, so
# a recycled id can never be handed a dead tab's lock.
_DOCUMENT_LOCKS: dict[int, asyncio.Lock] = {}


def _document_lock(tab: Tab) -> asyncio.Lock:
    """THE one lock serialising ``DOM.getDocument`` + its query on ``tab``.

    See the module docstring for why the scope is the tab object: the node-id
    bindings this guards are per CDP session, and a session is per ``Tab``.
    """
    key = id(tab)
    lock = _DOCUMENT_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _DOCUMENT_LOCKS[key] = lock
        weakref.finalize(tab, _DOCUMENT_LOCKS.pop, key, None)
    return lock


# --- The XPath detection contract -------------------------------------------
# Explicit opt-in, honoured case-insensitively and stripped before dispatch.
_XPATH_PREFIX = "xpath="
# Characters no CSS selector may begin with, and every unprefixed XPath does:
# ``/`` opens an absolute or descendant path (``/html/body``, ``//a``) and ``(``
# opens a grouped one (``(//div)[1]``).
_XPATH_LEADING_CHARS = ("/", "(")


def xpath_expression(selector: str) -> str | None:
    """The XPath in ``selector``, or ``None`` when ``selector`` is CSS.

    THE one place that question is answered — see the module docstring for the
    contract. Deterministic and purely syntactic: it never touches the page.
    """
    candidate = selector.strip()
    if candidate[: len(_XPATH_PREFIX)].lower() == _XPATH_PREFIX:
        expression = candidate[len(_XPATH_PREFIX) :].strip()
        if not expression:
            raise ToolError(f"Selector {selector!r} carries no XPath expression")
        return expression
    if candidate[:1] in _XPATH_LEADING_CHARS:
        return candidate
    return None


def _is_stale_node_error(exc: ProtocolException) -> bool:
    message = str(exc)
    return any(marker in message for marker in _STALE_NODE_MARKERS)


def _is_disabled_agent_error(exc: ProtocolException) -> bool:
    """Whether ``exc`` is Chrome refusing a command because DOM is not enabled.

    Deliberately NOT a member of ``_STALE_NODE_MARKERS`` and deliberately not
    consulted by :func:`recoverable_race`: this is the MASKING error F-884
    removed the cause of, and classifying it as a recoverable race would put
    the pre-fix behaviour back by the other door — a re-resolve driven by an
    error that says nothing about whether the query itself raced. Its one
    reader is :func:`_xpath_matches`, at the one call in this module that can
    still emit it. Both wordings Chrome uses are matched (``hasn't been
    enabled`` from ``DOM.disable``, ``is not enabled`` from the search path);
    the phrasing is Chrome's and not closed, so the subject is the stable half.
    """
    return "DOM agent" in str(exc)


def _raced_cdp_event(exc: KeyError) -> str | None:
    """Name of the CDP event class in a nodriver handler-cleanup ``KeyError``.

    ``None`` for every other ``KeyError`` — a missing dict key raised anywhere
    else is a real defect and must not be retried or reworded.
    """
    if not exc.args:
        return None
    key = exc.args[0]
    if not isinstance(key, type):
        return None
    module = getattr(key, "__module__", "") or ""
    if module != _CDP_EVENT_PACKAGE and not module.startswith(f"{_CDP_EVENT_PACKAGE}."):
        return None
    return key.__name__


def recoverable_race(exc: BaseException) -> str | None:
    """Describe ``exc`` if it is one of the two known nodriver races, else ``None``.

    THE one place that question is answered. It takes any exception (not just the
    two types this module catches) because the same races surface on paths that
    resolve no selector at all: ``Tab.get`` awaits the tab, so
    ``browser_manager.navigate`` hits the identical handler-cleanup ``KeyError``
    and asks this function rather than listing the signals a second time (F-824).
    """
    if isinstance(exc, ProtocolException):
        if _is_stale_node_error(exc):
            return "document node invalidated mid-resolve"
        return None
    if isinstance(exc, KeyError):
        event = _raced_cdp_event(exc)
        if event is not None:
            return f"transient nodriver event-handler race ({event})"
    return None


class ElementDisconnected(ProtocolException):
    """The PAGE's own answer that a held element has left: ``isConnected`` false.

    Chrome only says so (:func:`page_natives.departed`) once the node is
    gone from its node table. A node the page removed but a script still
    references -- the old button of a container whose ``innerHTML`` was just
    replaced -- keeps resolving, so a read through it SUCCEEDS and answers for
    an element no longer in any document: no client rects, empty computed
    style. Measured, headed real Chrome, a ``#b`` re-rendered every 25 ms: 14 of
    15 ``click_element`` calls read that as "not rendered", answered with the
    synthetic ``el.click()`` on the removed node and reported success, while a
    capture-phase listener on the document counted zero ``mousedown`` and zero
    ``click``. A read that sees ``isConnected`` false raises this, and
    :func:`detached_element` answers it exactly as it answers Chrome's reply --
    the same departure, said by the page instead of by the protocol. A
    ``ProtocolException`` so that it rides :func:`_recover`'s one ``except``.
    """


def detached_element(exc: BaseException | None) -> str | None:
    """Describe ``exc`` if it says a HELD element has left the document, else ``None``.

    THE one place that question is answered (T-10034). Matched on Chrome's
    message text for the reason :data:`_STALE_NODE_MARKERS` is, or on the
    page's own ``isConnected`` answer (:class:`ElementDisconnected`). ``None``
    for every other exception, including the resolution races above.
    """
    if isinstance(exc, ElementDisconnected):
        return "element left the document"
    if page_natives.departed(exc):
        return "element left the document"
    return None


def _invalid_selector(selector: str) -> str:
    return (
        f"Invalid CSS selector {selector!r}: Chrome's selector parser rejects it. "
        "Pseudo-classes such as :has-text() and :contains() are Playwright and "
        "jQuery syntax, not CSS; to match on text, use an XPath such as "
        "//button[contains(normalize-space(.), 'Continue')]"
    )


async def _reject_invalid_selector(
    tab: Tab, selector: str, exc: ProtocolException
) -> None:
    """Raise a ``ToolError`` when *exc* is Chrome refusing *selector* as CSS.

    A swapped document and an invalid selector both arrive as
    :data:`_QUERY_FAILED` (STEALTH-…-FS, -ED, -FP), so on that reply the page's
    own parser is asked (:func:`page_natives.selector_parses`). A selector it
    rejects is the caller's error and is said once, as a ``ToolError`` no
    re-resolve retries. One it accepts, or a question that could not be asked,
    returns, and the caller re-raises *exc* to the race handling unchanged.

    Called from the ``except`` of each CSS query rather than wrapping it, so
    every other failure keeps the query's own frame as its innermost frame, and
    with it its Sentry fingerprint (``tool_error_fingerprint.frame_name``).
    """
    if _QUERY_FAILED not in str(exc):
        return
    try:
        parses = await page_natives.selector_parses(tab, selector)
    except (ProtocolException, ToolError):
        return
    if not parses:
        raise ToolError(_invalid_selector(selector)) from exc


async def _resolve_with_recovery(
    tab: Tab, what: str, resolve: Callable[[], Awaitable[_T]]
) -> _T:
    """Run ``resolve`` under ``tab``'s document lock, re-running it on either race.

    ``resolve`` must build a *fresh* awaitable on each call so the retry lands on
    a freshly fetched document nodeId, and must be a SINGLE-SHOT query — the
    waiting is :func:`_wait_for`'s and happens outside the lock (F-884).

    The lock is taken per ATTEMPT rather than around the whole loop, so the
    settle sleep in :func:`_recover` never holds it — a tab whose document is
    churning must still let a sibling in between two of its own tries.
    """

    async def locked() -> _T:
        async with _document_lock(tab):
            return await resolve()

    return await _recover(what, locked, recoverable_race)


async def retry_detached(
    what: str,
    attempt: Callable[[float], Awaitable[_T]],
    timeout: float,  # noqa: ASYNC109  PERMANENT(one deadline across the re-runs)
    *,
    same_element: bool = True,
) -> _T:
    """Run ``attempt``, re-running it while the element it holds has left the page.

    For work that RESOLVES an element and then uses it, where the element can
    be removed or replaced between the two (T-10034, STEALTH-…-ER):
    ``attempt`` must resolve afresh on every call, so a re-run aims at the
    element the page holds NOW. Same bound, same settle and same warning as the
    resolution races, because it is the same loop (:func:`_recover`); only the
    question asked of the failure differs (:func:`detached_element`). On the
    last attempt the detached error itself is raised, for the caller to word.

    ONE deadline: ``timeout`` (seconds) is fixed when this is called and each
    attempt is handed what is LEFT of it, to pass to its resolution — so the
    re-runs' RESOLUTIONS never add up to more than the caller asked for. What
    an attempt does after its resolution (a click's post-scroll wait) and the
    settle between attempts are not bounded by that deadline; the time they
    take is counted against it, so it shortens what the next resolution is
    handed.

    ``same_element`` (T-24648): a re-run's resolution may not land on an element
    that was already on the page when the attempt before it resolved
    (``element_lineage``, applied by :func:`resolve_element`).
    ``type_text`` opts out: it gates its successor itself (``text_entry``'s
    ``known`` nodes and ``look``).

    No document lock here: ``attempt`` resolves through this module, which
    takes it per query, and the lock is not re-entrant.

    ``attempt`` may raise a detached error only while it has sent the page
    nothing: re-running a read is always safe, re-running an input that may
    have been delivered acts twice. Once input may be out it must raise
    something else (``dom_handler`` raises a ``ToolError``), which is never
    re-run.
    """
    deadline = _now() + timeout

    async def run() -> _T:
        return await attempt(max(0.0, deadline - _now()))

    with element_lineage.run(same_element=same_element):
        return await _recover(what, run, detached_element)


#: How long an element the page replaced may take to have a successor matching
#: its selector: a re-render lands within a frame or two, a navigation in seconds.
REFIND_SECONDS = 2.0


async def act_on_current(  # noqa: PLR0913  PERMANENT(one message per outcome)
    tab: Tab,
    selector: str,
    act: Callable[[Element], Awaitable[_T]],
    *,
    noun: str,
    verb: str,
    timeout: float | None = None,  # noqa: ASYNC109  PERMANENT(one deadline across the re-runs)
    locate: Callable[
        [float, Callable[..., Awaitable[Element | None]], str],
        Awaitable[frame_scope.Located],
    ]
    | None = None,
) -> _T:
    """``act`` on the element ``selector`` names NOW, re-run while it has left.

    T-23749, for the tools that resolve a control and then write to it or read
    it (``select_option``, ``upload_file``, ``get_element_state``): an attempt
    is :func:`resolve_element` then ``act(element)``, re-run by
    :func:`retry_detached` -- same bound, settle and warning as ``click`` -- so a
    re-render between the two lands the act on the successor. ``timeout``
    (seconds, ``None`` for the default wait) is the one deadline for every
    resolution.

    ``act`` raises a departure (Chrome's reply, or :func:`require_connected` for
    a node the page removed but Chrome still resolves) ONLY before it has sent
    anything that would be sent twice, or when sending it again is harmless; a
    ``ToolError`` is an answer, never re-run. No match is ``"{noun} not found:
    {selector}"``; leaving on every attempt is a ``ToolError`` saying so before
    anything was *verb*.

    ``locate`` (``frame_reach.Locator``) finds the element in the page or in a frame
    in place of the page-only resolution: it is called with the budget, this module's
    ``resolve_element`` and ``noun``, answers where the element is (``.element``,
    ``.tab``, ``.scope``), and ``act`` runs with resolutions scoped to that frame.
    """
    deadline = _DEFAULT_WAIT_SECONDS if timeout is None else timeout

    async def attempt(budget: float) -> _T:
        if locate is not None:
            at = await locate(budget, resolve_element, noun)
            with frame_scope.within(at.tab, at.scope):
                return await act(at.element)
        element = await resolve_element(tab, selector, timeout=budget)
        if not element:
            raise ToolError(f"{noun} not found: {selector}")
        return await act(element)

    try:
        return await retry_detached(f"act on {selector!r}", attempt, deadline)
    except Exception as exc:
        if detached_element(exc) is None:
            raise
        raise ToolError(
            f"'{selector}' left the page after it was resolved, before anything "
            f"was {verb}; query it again once the page settles"
        ) from exc


async def _recover(
    what: str,
    run: Callable[[], Awaitable[_T]],
    classify: Callable[[BaseException], str | None],
) -> _T:
    """THE one bounded re-run loop: ``run`` again while ``classify`` names the failure.

    At most :data:`_MAX_RESOLVES` attempts, a growing :data:`_SETTLE_SECONDS`
    pause between them, a warning per re-run. Anything ``classify`` does not
    name propagates unchanged on the spot.
    """
    attempt = 0
    while True:
        try:
            return await run()
        except (ProtocolException, KeyError) as exc:
            race = classify(exc)
            if race is None:
                raise
            attempt += 1
            if attempt >= _MAX_RESOLVES:
                if isinstance(exc, KeyError):
                    # str(KeyError(cls)) is just the class repr, which tells a
                    # caller nothing — name the condition instead.
                    raise ToolError(
                        f"{race} while resolving {what}; re-resolved {attempt} "
                        f"times without clearing it"
                    ) from exc
                raise
            debug_logger.log_warning(
                "element_resolution",
                "_recover",
                f"{race} ({what}); re-resolving on a fresh document "
                f"(attempt {attempt}/{_MAX_RESOLVES})",
                context={"what": what, "attempt": attempt},
            )
            # Let the documentUpdated burst (or the handler-table churn) settle
            # before re-resolving. Through the seam below like every other wait
            # here, so "one timing seam" is true of this module and a test can
            # zero it without patching ``asyncio`` itself.
            await _sleep(_SETTLE_SECONDS * attempt)


async def _wait_for(
    tab: Tab,
    what: str,
    query: Callable[[], Awaitable[_T]],
    timeout: float | None,  # noqa: ASYNC109  plan_M4ph1
) -> _T:
    """Poll ``query`` until it finds something, or the caller's deadline passes.

    THE one home for "wait for this selector to appear" (F-884). ``query`` is a
    SINGLE-SHOT locked resolution; the sleep between tries happens with the lock
    RELEASED, which is the whole point — nodriver's ``select``/``find``/
    ``select_all`` bundle their own poll loop into the same call as the query,
    and holding the lock across that froze every other DOM operation on the tab
    for nodriver's default 10 s no matter what the caller asked for. Measured on
    real Chrome before this loop existed: a ``wait_for_element`` given a ONE
    second timeout held the lock 10.5 s, a sibling ``query_elements`` went from
    0.25 s to 10.56 s, and a waiter for an element a concurrent click would
    have created answered ``False`` because it starved that click.

    ``timeout`` is in seconds, ``None`` means nodriver's default (so a caller
    that passed nothing waits exactly as long as it always did) and ``0`` means
    exactly one query. A falsy answer (``None``, ``[]``) is "not yet"; the last
    one is returned when the deadline passes, so a genuine zero-match still
    surfaces as the empty answer callers already expect rather than a raise.
    """
    return await poll(lambda: _resolve_with_recovery(tab, what, query), timeout)


async def poll(
    probe: Callable[[], Awaitable[_T]],
    timeout: float | None,  # noqa: ASYNC109  plan_M4ph1
) -> _T:
    """THE wait loop: ``probe`` until it answers something, or the deadline passes.

    :func:`_wait_for`'s body, public for a caller whose one probe spans more than a
    tab's own document (``frame_reach``: the page, then its frames) and so cannot be
    a single locked query. The deadline, the first-try-then-sleep order and the
    "last falsy answer comes back" rule are the same, because it is the same loop.
    """
    budget = _DEFAULT_WAIT_SECONDS if timeout is None else timeout
    deadline = _now() + budget
    while True:
        found = await probe()
        if found:
            return found
        if _now() >= deadline:
            return found
        await _sleep(_POLL_SECONDS)


async def _xpath_matches(tab: Tab, expression: str) -> list[Element]:
    """ONE ``DOM.performSearch`` XPath query — no waiting, one ``dom.disable``.

    ``Tab.xpath`` is not used: it wraps ``find_all`` in its own poll loop (the
    thing :func:`_wait_for` now owns), so under the lock it would still burn a
    caller's budget in one indivisible call. ``find_elements_by_text`` is what
    ``Tab.xpath`` is built on anyway (``DOM.performSearch`` takes an XPath), and
    :func:`_xpath_node_ids` has always used the same pair directly.

    What dropping ``Tab.xpath`` does NOT shed is the ``dom.disable()``. Measured
    on Chrome 152, this path's CDP traffic is ``getDocument, performSearch,
    getSearchResults, discardSearchResults, disable`` — the disable is
    nodriver's own LAST statement, sent bare, with the finished ``items`` list
    already built. Only the ``dom.enable()`` prologue is shed, and with it the
    ``try/except ProtocolException: pass`` that ``Tab.xpath`` wraps its
    ``finally``-disable in, commenting that the call "sometimes raises" that dom
    is not enabled. (It raises for ``Tab.xpath`` because ``find_all`` reaches
    ``find_elements_by_text``, which disables the agent, and the ``finally``
    then disables it a SECOND time.) Uncaught here, a failing disable would
    replace a resolution that had already SUCCEEDED with a bare -32000 — the
    exact shape of error-masking F-884 exists to remove.

    So the swallow is re-made here, narrowly and named, and it is a re-run
    rather than a ``pass``: the answer nodriver was about to return is gone with
    the exception, and the search is an idempotent read whose own
    ``getDocument`` re-enables the agent, so one repeat recovers it. Bounded to
    ONE repeat — a second failure is not a race any more — and keyed to the
    disabled-agent wording alone, so every other ``ProtocolException`` (the
    stale-node marker included) still reaches :func:`_resolve_with_recovery`
    unchanged. Under the document lock this is believed unreachable on our own
    paths: nothing between the ``getDocument`` that enables the agent and the
    disable can disable it. It is caught because "believed unreachable" is not a
    reason to let a finished answer be discarded, not because it was measured.

    ``Tab.xpath`` is typed ``List[Optional[Element]]``; no caller of this module
    should have to defend against a ``None`` inside a match list, so the
    placeholders nodriver leaves for nodes it could not build are dropped here.
    """
    if (frame := frame_scope.current(tab)) is not None:
        return await frame_scope.xpath(tab, expression, frame)
    try:
        matches = await tab.find_elements_by_text(expression)
    except ProtocolException as exc:
        if not _is_disabled_agent_error(exc):
            raise
        debug_logger.log_warning(
            "element_resolution",
            "_xpath_matches",
            "nodriver's trailing dom.disable() failed on a completed XPath "
            "search; repeating the search once",
            context={"expression": expression},
        )
        matches = await tab.find_elements_by_text(expression)
    return [match for match in matches if match is not None]


async def _xpath_node_ids(tab: Tab, expression: str) -> list[NodeId]:
    """``DOM.performSearch`` + ``DOM.getSearchResults`` — CDP's XPath node query.

    This is the same pair nodriver's own ``Tab.xpath`` is built on, used
    directly here because this path owes its caller raw node ids rather than
    ``Element`` wrappers.
    """
    await tab.send(cdp.dom.get_document())
    search_id, count = await tab.send(cdp.dom.perform_search(expression, True))
    try:
        if not count:
            return []
        return list(await tab.send(cdp.dom.get_search_results(search_id, 0, count)))
    finally:
        # A search-result set is per-document bookkeeping: once the document it
        # was taken against is gone, discarding it fails and there is nothing
        # left to leak. Never let that mask the query's own outcome.
        with contextlib.suppress(ProtocolException):
            await tab.send(cdp.dom.discard_search_results(search_id))


async def require_connected(element: Element) -> None:
    """Raise :class:`ElementDisconnected` if the page says *element* has left.

    ONE :func:`page_natives.run` of :data:`click_target.CONNECTED_JS` (T-10284),
    read by :func:`click_target.connectivity`: only the page's own ``no`` is a
    departure.
    A read that did not succeed -- a getter that threw, a value that is no
    token -- raises ``ToolError`` instead. It is not "gone" (a connected node
    whose getter throws would be dropped from a listing, silently) and not
    "connected" (a node the page removed would be acted on).
    """
    answer = await page_natives.run(element, click_target.CONNECTED_JS)
    if not click_target.connectivity(answer, "the element"):
        raise ElementDisconnected("the element is no longer in its document")


async def require_connected_or(element: Element, failure: Exception) -> None:
    """:func:`require_connected`, where only a DEPARTURE replaces *failure*.

    For a caller that already holds an error of its own and asks whether the node
    has left: a departure is raised (to be re-resolved), and a connectivity read
    that fails for any other reason leaves *failure*, unchanged, as the answer.
    """
    try:
        await require_connected(element)
    except Exception as exc:
        if detached_element(exc) is not None:
            raise
        raise failure from None


async def refresh_element(
    tab: Tab, element: Element | None, *, read_connectivity: bool = True
) -> bool:
    """``Element.update()`` under ``tab``'s document lock (F-884), then ``isConnected``.

    Answers whether the element is still in the document: ``False`` ONLY when
    Chrome says it has left (:func:`detached_element`, T-10034 STEALTH-…-EP) or
    the page says so itself, ``True`` otherwise. The page removing or replacing
    an element between its resolution and this read is a page race, not a
    failure of the read, so it is an answer and not a raise; what to do with an
    element that is gone is the caller's decision (``query_elements`` drops it,
    ``get_element_state`` refuses). Every other error still propagates.

    ``update`` alone cannot say so for a node the page REMOVED but still
    references: it re-resolves by backend node id and that succeeds for a
    detached node (T-10284, measured on a list whose items are replaced every
    25 ms). Such a node lists as visible (its computed style is empty, so
    ``display !== 'none'`` holds) with no bounding box, and a state read of it
    fails at ``get_position``. So the answer also reads ``isConnected`` off the
    node (:func:`require_connected`, the script ``click_target`` builds its own
    reads from) and classifies the page's ``no`` through the same
    :func:`detached_element` as Chrome's reply. A read that FAILED is not an
    answer about the element and raises ``ToolError`` (see
    :func:`click_target.connectivity`). One extra read per element, outside the
    document lock: it resolves no node id.

    ``update`` reads as "re-read this element" and is nothing of the kind: it
    sends ``DOM.getDocument`` and re-resolves the node against the answer, so
    it resets the very per-session node-id table every resolution above depends
    on. Called outside the lock it invalidates a concurrent resolution's node
    id exactly as a second resolution would — and ``query_elements`` called it
    once per returned element, so ONE listing of twenty elements reset the
    table twenty times while a sibling was mid-query. That is why this is the
    one home for it and why no caller may reach ``element.update()`` directly.

    ``read_connectivity=False`` skips that read, for the one caller whose NEXT
    read is :func:`node_is_visible`: :data:`VISIBLE_JS` is gated on the same
    connectivity token and answers ``no`` for a node that is not in a document, so
    asking twice would send the five commands of a read twice per listed row
    (``query_elements(visible_only=True)``, T-10284).

    Deliberately NOT inside ``_resolve_with_recovery``: a stale node here means
    the element the caller already holds is gone from the document, which is an
    answer about that element, not a race worth re-running — and a retry loop
    around a per-element call would triple the cost of every listing.

    Tolerates an ``element`` that has no ``update`` (a rediscovered target
    yields a raw ``Connection``-backed node, F-771) and a ``None``, so the two
    call sites are one line each rather than one line and a guard; there is
    nothing to refresh, so nothing has left, and the answer is ``True``.
    """
    if element is None or not hasattr(element, "update"):
        return True
    async with _document_lock(tab):
        try:
            await element.update()
        except ProtocolException as exc:
            if detached_element(exc) is None:
                raise
            return False
    if not read_connectivity:
        return True
    try:
        await require_connected(element)
    except ProtocolException as exc:
        if detached_element(exc) is None:
            raise
        return False
    return True


#: THE visibility read -- ``query_elements(visible_only=True)`` and
#: ``wait_for_element(visible=True)`` both ask it. A node the page
#: removed but still references has an EMPTY computed style, so the three style
#: tests alone pass for it and it listed as visible (T-10284); it is asked
#: whether it is in a document first, through ``click_target``'s one
#: connectivity read. It answers a boolean only for a node that is in a
#: document; otherwise it answers the connectivity TOKEN, which
#: :func:`node_is_visible` reads: ``no`` is "not visible", a failed read raises.
#: Lives here with :func:`refresh_element`, the other reader of a held node.
VISIBLE_JS = """(elem) => {
    __CONNECTIVITY__
    const state = connectivity(elem);
    if (state !== "__YES__") return state;
    var style = window.getComputedStyle(elem);
    return style.display !== 'none' &&
           style.visibility !== 'hidden' &&
           style.opacity !== '0';
}""".replace("__CONNECTIVITY__", click_target.CONNECTIVITY_JS).replace(
    "__YES__", click_target.CONNECTED_YES
)


async def node_is_visible(element: Element, what: str) -> bool:
    """THE reader of :data:`VISIBLE_JS`: visible, or not, and never a guess.

    A boolean is the page's answer for a node in a document. A node the page
    removed (``no``), or that Chrome says has left (:func:`detached_element`,
    which includes a navigation between the two commands of the read), is not
    visible. A read that FAILED -- the script threw, a command failed for any
    other reason, the answer is neither a boolean nor a connectivity token -- is
    ``page_natives.run``'s or :func:`click_target.connectivity`'s ``ToolError``:
    it is neither "not visible" (``wait_for_element`` would time out and say
    ``False``) nor visible, so no caller may absorb it.
    """
    try:
        answer = await page_natives.run(element, VISIBLE_JS)
    except ProtocolException as exc:
        if detached_element(exc) is None:
            raise
        return False
    if isinstance(answer, bool):
        return answer
    click_target.connectivity(answer, what)
    return False


async def resolve_element(
    tab: Tab,
    selector: str,
    timeout: float | None = None,  # noqa: ASYNC109  plan_M4ph1
) -> Element | None:
    """The first element matching ``selector``, waiting for it to appear.

    An XPath ``selector`` (see :func:`xpath_expression`) resolves through
    ``DOM.performSearch`` instead and yields its first match. ``timeout`` is in
    seconds for both; ``None`` keeps nodriver's 10 s default and ``0`` is a
    single query. Each try is one LOCKED single-shot query and the waiting
    happens between them with the lock released (F-884) — never
    ``tab.select``, whose bundled poll loop would hold the tab for its whole
    default no matter what the caller asked for.

    Inside :func:`retry_detached` a re-run's answer is also checked to be the
    page's successor of the element the attempt before it resolved
    (``element_lineage``). The queries stay nested in THIS function: their
    qualnames (``resolve_element.<locals>._do``) are what error fingerprints
    name, so they do not move.
    """
    expression = xpath_expression(selector)
    if expression is not None:

        async def _do_xpath() -> Element | None:
            matches = await _xpath_matches(tab, expression)
            return matches[0] if matches else None

        found = await _wait_for(tab, f"xpath {expression!r}", _do_xpath, timeout)
    else:

        async def _do() -> Element | None:
            try:
                if (frame := frame_scope.current(tab)) is not None:
                    return await frame_scope.query_selector(tab, selector, frame)
                return await tab.query_selector(selector)
            except ProtocolException as exc:
                await _reject_invalid_selector(tab, selector, exc)
                raise

        found = await _wait_for(tab, f"select {selector!r}", _do, timeout)
    if found is not None:
        element_lineage.keep(selector, found)
    return found


async def resolve_by_text(
    tab: Tab,
    text: str,
    best_match: bool = True,
    timeout: float | None = None,  # noqa: ASYNC109  plan_M4ph1
) -> Element | None:
    """The element containing ``text``, waiting for it to appear.

    ``tab.find_element_by_text`` is the single-shot form of ``tab.find``; the
    wait is :func:`_wait_for`'s, outside the lock (F-884).
    """

    async def _do() -> Element | None:
        return await tab.find_element_by_text(text, best_match)

    found = await _wait_for(tab, f"find {text!r}", _do, timeout)
    if found is not None:
        element_lineage.keep(f"text {text!r}", found)
    return found


async def resolve_elements(
    tab: Tab,
    selector: str,
    timeout: float | None = None,  # noqa: ASYNC109  plan_M4ph1
) -> list[Element]:
    """Every element matching ``selector``, waiting for the first to appear.

    The multi-``Element`` counterpart to :func:`resolve_element`: returns the
    full match list of live ``Element`` objects (with ``.attrs``/``.text_all``/
    ``.get_position()``), or an empty list on a genuine zero-match. A -32000
    stale-node race re-resolves against a fresh document; a persistent one
    surfaces after ``_MAX_RESOLVES`` exactly like the single-element path.

    ``tab.query_selector_all`` is the single-shot form of ``tab.select_all``,
    so the wait is :func:`_wait_for`'s and happens outside the lock (F-884).
    That also retires the second race this module used to recover from on this
    path: ``select_all`` reached nodriver's handler-cleanup ``KeyError`` only
    because it awaited the tab between its own tries, and it no longer does.
    An XPath ``selector`` resolves through ``DOM.performSearch``.

    ``timeout`` means exactly what it means on :func:`resolve_element` and
    :func:`resolve_by_text` -- same units, same ``None``, same ``0`` -- because
    it is the same value handed to the same :func:`_wait_for`. It could not be
    offered before F-884: the wait was ``select_all``'s, bundled into the query,
    and this module had no budget to spend. There is no second contract to keep
    in step and no second place a caller's deadline is honoured, so the
    parameter is the one home's, not a parallel path.
    """
    expression = xpath_expression(selector)
    if expression is not None:

        async def _do_xpath() -> list[Element]:
            return await _xpath_matches(tab, expression)

        return await _wait_for(tab, f"xpath {expression!r}", _do_xpath, timeout)

    async def _do() -> list[Element]:
        # nodriver answers a missing content_document with a bare ``return``,
        # so ``None`` is possible where the annotation says list.
        try:
            if (frame := frame_scope.current(tab)) is not None:
                return await frame_scope.query_selector_all(tab, selector, frame)
            found = await tab.query_selector_all(selector)
        except ProtocolException as exc:
            await _reject_invalid_selector(tab, selector, exc)
            raise
        return found or []

    return await _wait_for(tab, f"select_all {selector!r}", _do, timeout)


async def query_selector_all(tab: Tab, selector: str) -> list[NodeId]:
    """``DOM.getDocument`` + ``DOM.querySelectorAll`` with stale-document recovery.

    Returns the raw node-id list. Both CDP calls run inside the recovery, so a
    -32000 on either triggers a full fresh re-resolve. An XPath ``selector``
    runs ``DOM.performSearch`` + ``DOM.getSearchResults`` instead, under the
    same recovery.
    """
    expression = xpath_expression(selector)
    if expression is not None:

        async def _do_xpath() -> list[NodeId]:
            return await _xpath_node_ids(tab, expression)

        return await _resolve_with_recovery(tab, f"xpath {expression!r}", _do_xpath)

    async def _do() -> list[NodeId]:
        doc = await tab.send(cdp.dom.get_document())
        try:
            return await tab.send(cdp.dom.query_selector_all(doc.node_id, selector))
        except ProtocolException as exc:
            await _reject_invalid_selector(tab, selector, exc)
            raise

    return await _resolve_with_recovery(tab, f"query_selector_all {selector!r}", _do)


# --- The one timing seam (the ``scroll_position``/``scheduling_lag`` pattern) --
# Module functions, not imports at the call site, so a test can replace them
# without a running clock and without patching ``asyncio`` itself.


def _now() -> float:
    return time.monotonic()


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)
