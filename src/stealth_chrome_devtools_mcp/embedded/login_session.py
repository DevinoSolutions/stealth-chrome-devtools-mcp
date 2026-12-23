"""A site that is ALREADY signed in, answered before a sign-in link is followed.

amazon.ca, 2026-12-23: the profile was signed in and its home page greeted the person
("Hello, ... Account for ..."), yet the walk (:mod:`login_discover`) saw no form, ranked
that greeting as a way in ("account", score 20) and followed it, then followed "Login &
security", and ended on ``/ap/signin``, a password re-entry page. It typed there. A page
with no form is not a sign-in page, and it is not a signed-in one either: the walk can
only look for a way in, so something else has to ask the other question first.

:func:`already` asks it of the site's home page, and says yes only on POSITIVE evidence:

* a sign-out control that leads to one of the login's own hosts: an anchor to a logout
  path, or one whose own few words say so (:func:`login_signout.has_sign_out`), read
  from the WHOLE document (:func:`anchors`, then :func:`sign_outs`), because the very
  sites that need this tuck it into a menu that opens on a hover (Amazon's ``Sign Out``
  is in the DOM at all times and has no box until then, so the visible controls
  ``login_form.link_records`` reads never hold it);
* no usable field on the page;
* no "sign in" offer, among the visible controls AND among the anchors of the whole
  document that name themselves in a few words (:func:`login_form.offers_sign_in`): a
  signed-out header keeps "Sign in" and "Sign out" together in one closed menu, and the
  sign-out alone must not make it a session.

A page that merely shows an "Account" link has none of the first, so it is NOT signed
in: a signed-out site answers as before, and the walk goes on to find its form. Nothing
is typed, pressed or submitted here, a page that cannot be read says no, and the time
it takes comes out of the walk's budget (:func:`remaining`).

A leaf above :mod:`login_form` and :mod:`login_signout`: no secret, no page content (a
sentence, never a control's words).
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import (
    login_form,
    login_signout,
    page_natives,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from nodriver import Tab

    from stealth_chrome_devtools_mcp.embedded.login_discover import Ops

#: How long the home page is given to draw controls, and how many readings in a row
#: must agree before the answer is taken (a header still being drawn is not an answer).
WAIT_S = 6.0
POLL_S = 0.4
AGREE = 2
#: The least a walk is given when the look at the home page took nearly all its budget.
WALK_FLOOR_S = 5.0
#: What a signed-in answer says; ``login_cause`` reads the outcome, not this.
SIGNED_IN = (
    "the site's home page shows a signed-in session (a sign-out control, no sign-in "
    "form and no offer to sign in), so nothing was typed"
)

#: ``[{text, label, title, href}]``: every anchor with an ``href`` of the top document,
#: shown or not, as the isolated world's own prototypes answer for it (a page cannot
#: change what they say). Words are cut as ``login_form.LINKS_JS`` cuts them. An
#: expression, evaluated by ``login_form._evaluate`` like every other read of a page.
ANCHORS_JS = (
    "(() => {"
    + page_natives.NATIVE_JS
    + """
const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
const attr = native(Element, 'getAttribute');
const text = native(Node, 'textContent');
const href = native(HTMLAnchorElement, 'href');
return Array.from(document.querySelectorAll('a[href]')).slice(0, 1000).map((el) => ({
    text: clean(text.call(el)),
    label: clean(attr.call(el, 'aria-label')),
    title: clean(attr.call(el, 'title')),
    href: href.call(el),
}));
})()"""
)


async def anchors(tab: Tab) -> list[dict[str, object]]:
    """Every anchor of the top document, visible or not (:data:`ANCHORS_JS`), read as
    every page is read here: through ``login_form._evaluate``, which asks for the world
    again when the page navigates between getting it and the call (Chrome -32000
    "context with specified id"). ``[]`` when the page has no world to ask or answers
    with anything else."""
    tree = await tab.send(cdp.page.get_frame_tree())
    result = await login_form._evaluate(tab, tree.frame.id_, ANCHORS_JS, by_value=True)
    rows = None if result is None else result.value
    return (
        [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    )


def sign_outs(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """The ``rows`` (:func:`anchors`) that are a sign-out control
    (:func:`login_signout.has_sign_out` of each)."""
    return [row for row in rows if login_signout.has_sign_out([row])]


def signed(
    state: dict[str, bool],
    records: list[dict[str, object]],
    outs: list[dict[str, object]],
    allowed: Callable[[str], bool],
    everything: Sequence[dict[str, object]] = (),
) -> bool:
    """Whether one reading of the page is a signed-in one (the module doc): no usable
    field, a sign-out control of the login's hosts, and no offer to sign in. The
    sign-out controls count for the offer test too, as they do after a sign-in
    (``login_form.offers_sign_in``): a "Switch Accounts" link to ``/ap/signin`` on a
    page that has a way out is no way in. ``everything`` (:func:`anchors`) adds the
    hidden anchors that name themselves in a few words: a closed menu's "Sign in"."""
    if any(state.get(kind) for kind in ("username", "password", "otp")):
        return False
    # stricter than after a sign-in: here the way out must lead to the login's own hosts
    ours = [one for one in outs if allowed(str(one.get("href") or ""))]
    hidden = [one for one in everything if login_signout.is_control(one)]
    return login_signout.has_sign_out(ours, allowed) and not login_form.offers_sign_in(
        [*records, *ours, *hidden], allowed
    )


def remaining(budget: float, began: float) -> float:
    """What is left of a walk's ``budget`` after :func:`already` took its time since
    ``began`` (``time.monotonic()``): the walk and the look at the home page share one
    budget, so a slow home page cannot push the login past its limit. Never under
    :data:`WALK_FLOOR_S`."""
    return max(budget - (time.monotonic() - began), WALK_FLOOR_S)


def _loaded(ops: Ops, home: str) -> Ops:
    """``ops`` whose first navigation to ``home`` is not made: the page is already
    there, read, so the walk that follows starts from it instead of loading it twice."""
    skipped = [False]

    async def navigate(url: str) -> str | None:
        if url == home and not skipped[0]:
            skipped[0] = True
            return None
        return await ops.navigate(url)

    return ops._replace(navigate=navigate)


async def already(ops: Ops, home: str) -> tuple[str | None, Ops]:
    """``(SIGNED_IN, ops)`` when the site's ``home`` page shows a session, else
    ``(None, the ops to walk with)``: not signed in, not on the login's hosts, or not
    readable. It loads ``home`` and reads it and does nothing else to it, and the ops
    it hands back do not load ``home`` a second time."""
    ops.at("checking whether the site already shows a signed-in session")
    if await ops.navigate(home):
        return None, ops
    walk = _loaded(ops, home)
    deadline = time.monotonic() + WAIT_S
    agreed = unsigned = 0
    while True:
        url, _loader = await ops.main()
        ops.land(url)
        if not ops.allowed(url):
            return None, walk
        state = await login_form.probe(ops.tab)
        records = await login_form.link_records(ops.tab)
        rows = await anchors(ops.tab)
        outs = sign_outs(rows)
        if (await ops.main())[0] != url:  # changed under the read: read it again
            agreed = unsigned = 0
        elif signed(state, records, outs, ops.allowed, rows):
            agreed, unsigned = agreed + 1, 0
            if agreed >= AGREE:
                return SIGNED_IN, walk
        elif records or any(state.get(k) for k in ("username", "password", "otp")):
            agreed, unsigned = 0, unsigned + 1  # drawn, no session: the walk's to do
            if unsigned >= AGREE:
                return None, walk
        else:
            agreed = unsigned = 0
        if time.monotonic() >= deadline:
            return None, walk
        await asyncio.sleep(POLL_S)
