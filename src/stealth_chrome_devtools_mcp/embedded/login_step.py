"""Is a password input after the password a REJECTION, or the next step? (jobbank)

``login_flow._outcome`` freezes a login when "the login form came back" after Enter on
the password. A password-TYPED input is not always that form: jobbank.gc.ca takes the
password and goes to ``/login/loginsecurityanswers``, whose one input (a security
answer) is password-typed. Frozen, a right password locks a person out of their own
login until they run ``stealthy login edit``.

The test is deliberately one-sided. A rejection needs the SAME form back, and the page
the password was typed on is the evidence of what "the same form" is:

* a page that shows a USERNAME field is the full sign-in form, on whatever path (a site
  re-renders it from ``/sessions``, ``/login?failed=1``, Keycloak's
  ``login-actions/authenticate``): a rejection, as it always was;
* the same host and path (a query, a fragment or ``;params`` may change, and a leading
  ``www.`` is the same host) is the same form, and what it already needed (a new
  document, or a new error) still decides;
* ANOTHER path with an error newly showing is still a rejection (a site that answers a
  wrong password with ``/login/failed`` says so on that page);
* ANOTHER path with a password input only and nothing wrong on it is a step this code
  cannot name (a security question, a code, a "new device" check): :func:`new_step`,
  which is never a freeze. In the same document the path must stay changed for
  :data:`SAME_DOCUMENT_SETTLE_S` first: a single-page app moves its path while its
  request is still in flight and the password box is still showing.

The conservative side: a site whose own rejection goes to another path, shows only a
password input and no new error reads ``needs_user`` instead of freezing. That cannot be
told from a second step, so it is BOUNDED instead of decided: the label is held for
:data:`HOLD_S` (:func:`note`, :func:`cooling`), in memory only, and a ``login`` of it in
that time loads nothing and types nothing. Nothing is frozen and the vault entry is not
touched: jobbank asks its question on every sign-in, and freezing it is the defect this
module exists to prevent. "Nothing was submitted twice" therefore holds for ONE call;
across calls it holds for the hold.

A leaf: stdlib and :mod:`login_evidence`, no secret, no page content.
"""

from __future__ import annotations

import math
import time
import urllib.parse
from typing import TYPE_CHECKING, NamedTuple

from stealth_chrome_devtools_mcp.embedded import login_evidence

if TYPE_CHECKING:
    from collections.abc import Callable

#: The outcome's sentence. ``login_cause`` reads it (cause ``second_step``): it must
#: keep "now showing another step", and say nothing a rule before it matches. It says
#: "may": the site's page cannot tell a taken password from one it is asking for again.
SECOND_STEP = (
    "the password was submitted and the site may have taken it: it is now showing "
    "another step (a security question, a code or another check), not the sign-in "
    "form again; nothing was frozen, and the next step has to be done by a person"
)

#: How long the path must stay changed, in the SAME document (a single-page app),
#: before the page is called another step. A new document needs only the rejection's
#: own settle.
SAME_DOCUMENT_SETTLE_S = 8.0

#: How long a label that ended at a second step is not tried again, and what is said.
HOLD_S = 15 * 60.0
HELD = (
    "the last login of this label ended at a step after the password (the site may "
    "have taken it and was now showing another step, which a person has to do), so "
    "nothing was loaded or typed this time, to keep the password from being submitted "
    "again; this label may be tried again in {wait}"
)

#: The clock the hold reads (a test sets it).
clock: Callable[[], float] = time.monotonic
#: label -> ``clock()`` when its hold ends. In memory: a backend restart clears it.
_HELD: dict[str, float] = {}
_SIGNED_IN = ("logged_in", "already_logged_in")


def _place(url: str) -> tuple[str, str]:
    """``(host, path)`` of ``url``: what makes two pages the same form. A leading
    ``www.`` and the ``;params`` of a path segment (``;jsessionid=...``) are not
    another place; a URL that cannot be parsed is its own place."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url, ""
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = "/".join(seg.split(";", 1)[0] for seg in parts.path.split("/"))
    return host, path.rstrip("/")


def same_place(one: str, other: str) -> bool:
    """Whether two addresses are the same host and path (:func:`_place`)."""
    return _place(one) == _place(other)


def new_step(typed_at: str, url: str, shows_username: bool, new_error: bool) -> bool:
    """Whether the password input at ``url`` is NOT clearly the form that was typed on
    (``typed_at``): another host or path, no username field (that is the full sign-in
    form, wherever it is) and no new error saying the password was wrong. ``typed_at``
    empty (unknown) is never a new step."""
    return (
        bool(typed_at)
        and not shows_username
        and not new_error
        and _place(typed_at) != _place(url)
    )


class Watch:
    """What a password input after Enter has shown, poll by poll, until it is a verdict:
    a rejection (the form back in a new document, or a new error) or a second step
    (:func:`new_step`). Each needs ``polls`` readings in a row for ``settle_s``; a step
    that stays in the same document needs :data:`SAME_DOCUMENT_SETTLE_S`."""

    def __init__(self, polls: int, settle_s: float) -> None:
        self._rejection = login_evidence.Rejection(polls, settle_s)
        self._fresh = login_evidence.Rejection(polls, settle_s)
        self._moved = login_evidence.Rejection(polls, SAME_DOCUMENT_SETTLE_S)

    def reset(self) -> None:
        for held in (self._rejection, self._fresh, self._moved):
            held.reset()

    def read(
        self,
        typed_at: str,
        url: str,
        state: dict[str, bool],
        error_before: bool,
        reloaded: bool,
    ) -> tuple[str, str] | None:
        """The ``(outcome, detail)`` this poll of a password input makes certain, or
        ``None`` (not yet)."""
        new_error = bool(state.get("error")) and not error_before
        step = new_step(typed_at, url, bool(state.get("username")), new_error)
        if self._fresh.confirmed(step and reloaded) or self._moved.confirmed(
            step and not reloaded
        ):
            return "needs_user", SECOND_STEP
        if self._rejection.confirmed(not step and (reloaded or new_error)):
            return (
                "rejected",
                "the login form came back after the attempt"
                + ("" if reloaded else " with an error showing"),
            )
        return None


def note(label: str, outcome: str, detail: str) -> None:
    """Record how a login of ``label`` ended: a second step starts the hold, a sign-in
    ends it, anything else (the hold's own answer included) leaves it as it is."""
    if outcome in _SIGNED_IN:
        _HELD.pop(label, None)
    elif outcome == "needs_user" and detail == SECOND_STEP:
        _HELD[label] = clock() + HOLD_S


def cooling(label: str) -> str | None:
    """What to answer instead of logging ``label`` in while it is held (the cause is
    ``second_step``), or ``None`` when it may be tried."""
    left = _HELD.get(label, 0.0) - clock()
    if left <= 0:
        _HELD.pop(label, None)
        return None
    minutes = math.ceil(left / 60)
    return HELD.format(wait=f"{minutes} minute{'' if minutes == 1 else 's'}")


def forget_all() -> None:
    """End every hold (a test's clean slate; a backend restart does the same)."""
    _HELD.clear()


class Baseline(NamedTuple):
    """What the page looked like just before Enter on the password."""

    urls: list[str]
    marks: frozenset[login_evidence.Mark]
    login_url: str
    error: bool
    #: Where the walk to the form started, or ``None`` for an entry's own login URL:
    #: it decides which page a later visit asks whether the sign-in took.
    home: str | None = None
    #: The page the password was typed on (``""``: ``login_url`` stands for it).
    at: str = ""
