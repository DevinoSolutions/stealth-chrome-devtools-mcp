"""Is a password input after the password a REJECTION, or the next step? (jobbank)

``login_flow._outcome`` freezes a login when "the login form came back" after Enter on
the password. A password-TYPED input is not always that form: jobbank.gc.ca takes the
password and goes to ``/login/loginsecurityanswers``, whose one input (a security
answer) is password-typed. Frozen, a right password locks a person out of their own
login until they run ``stealthy login edit``.

The test is deliberately one-sided. A rejection needs the SAME form back, and the page
the password was typed on is the evidence of what "the same form" is:

* the same host and path (a query or a fragment may change: ``/login?error=1``) is the
  same form, and what it already needed (a new document, or a new error) still decides;
* ANOTHER path with an error newly showing is still a rejection (a site that answers a
  wrong password with ``/login/failed`` says so on that page);
* ANOTHER path with nothing wrong on it is a step this code cannot name (a security
  question, a code, a "new device" check): :func:`new_step`, which is never a freeze.

The conservative side: a site whose own rejection goes to another path and shows no
error text now reads ``needs_user`` once, instead of freezing. Nothing is lost by that:
nothing was submitted twice, and a person looks at the page.

A leaf: stdlib only, no secret, no page content.
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from stealth_chrome_devtools_mcp.embedded import login_evidence

#: The outcome's sentence. ``login_cause`` reads it (cause ``second_step``): it must
#: keep "another step", and say nothing a rule before it matches.
SECOND_STEP = (
    "the password was submitted and the site is now showing another step (a "
    "security question, a code or another check), not the sign-in form again; "
    "nothing was frozen, and the next step has to be done by a person"
)


def _place(url: str) -> tuple[str, str]:
    """``(host, path)`` of ``url``: what makes two pages the same form."""
    parts = urllib.parse.urlsplit(url)
    return (parts.hostname or "").lower(), parts.path.rstrip("/")


def new_step(typed_at: str, url: str, new_error: bool) -> bool:
    """Whether the password input at ``url`` is NOT clearly the form that was typed on
    (``typed_at``): another host or path, and no new error saying the password was
    wrong. ``typed_at`` empty (unknown) is never a new step."""
    return bool(typed_at) and _place(typed_at) != _place(url) and not new_error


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
