"""A sign-in form in a frame this login does not allow (T-22231).

``login_flow._type_into`` refuses to type unless the frame of the field, the page
around it and the form's action are all on the entry's hosts, and says only "not on a
host" (it must not describe a page it does not trust). That is the right answer for a
page that is wrong, and a poor one for the commonest right case: a sign-in page whose
top document holds no input and whose one iframe, on a sibling host, holds the form.
:func:`framed_elsewhere` is asked first. When the page around the form IS allowed, the
frame's host is not, and allowing it would be enough (``https``, the default port), the
outcome is ``needs_user`` naming the frame's host and the one command that allows it.
Nothing is typed and nothing is widened: the gate is never something a page can talk
the login out of, and ``stealthy login edit`` needs the passphrase.

The caller's own gate, URL reader and landing note are passed in (this module cannot
import ``login_flow``, which calls it).
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import login_form

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nodriver import Tab

    UrlIn = Callable[[Tab, cdp.page.FrameTree, str | None], Awaitable[str]]


def allow_command(
    label: str, entry: dict[str, object], hosts: list[str], top_url: str, host: str
) -> str:
    """The ONE command that lets ``entry`` be typed on ``host`` as well as where it
    may be now. ``--host`` REPLACES the allowed hosts, so the current ones are named
    too; a login with no sign-in page of its own is given the page it is on."""
    if entry.get("login_url") is None:
        top = urllib.parse.urlsplit(top_url).hostname or ""
        allowed, flags = [top, host], f'--login-url "{top_url}" '
    else:
        allowed, flags = [*hosts, host], ""
    names = " ".join(f"--host {name}" for name in dict.fromkeys(allowed))
    return f"stealthy login edit {label or 'LABEL'} {flags}{names}"


async def framed_elsewhere(  # noqa: PLR0913  PERMANENT(the caller's gate, label and readers arrive as arguments: this module cannot import its caller)
    tab: Tab,
    entry: dict[str, object],
    hosts: list[str],
    state: dict[str, bool],
    label: str,
    url_in: UrlIn,
    allowed: Callable[[str, list[str]], bool],
    land: Callable[[list[str], str], None],
) -> tuple[str, str] | None:
    """The ``(outcome, detail)`` for a form that sits in a frame on a host ``hosts``
    does not allow, or ``None`` (the form is in the page itself, or in an allowed
    frame, or the page around it is not allowed, or adding the host would not help:
    ``_type_into`` then says what is wrong)."""
    kind = "username" if state["username"] else "password" if state["password"] else ""
    found = await login_form.find_field(tab, kind) if kind else None
    if found is None:
        return None
    tree = await tab.send(cdp.page.get_frame_tree())
    top_url = await url_in(tab, tree, None)
    land(hosts, top_url)
    if found[1] == str(tree.frame.id_) or not allowed(top_url, hosts):
        return None
    frame_url = await url_in(tab, tree, found[1])
    host = urllib.parse.urlsplit(frame_url).hostname or ""
    if allowed(frame_url, hosts) or not allowed(frame_url, [host]):
        return None
    command = allow_command(label, entry, hosts, top_url, host)
    return (
        "needs_user",
        f"the sign-in form is in a frame on {host}, which this login does not "
        f"allow, so nothing was typed; a person can allow it with `{command}`",
    )
