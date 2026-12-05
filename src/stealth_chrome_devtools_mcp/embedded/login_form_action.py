"""Where the form around a field sends what is typed in it (T-24770).

The sealed login asks this before it types a password, and refuses when the answer is
not a host the login allows. So the answer has to be the one the browser acts on, and
"I could not tell" must never read as "nowhere".

Enter in a field clicks the form's DEFAULT BUTTON: the first submit control, in tree
order, that the form OWNS (nested in it, or tied to it by ``form=``; a nested control
that names another form is that form's). That button's ``formaction`` is where the
request goes when it has one, else the form's ``action``; both are resolved by the
browser (an absent or empty one is the document's own address, a relative one is
resolved against ``<base href>``). A disabled default button sends nothing, but a page
that enables it would send there, so it is named all the same.

A form is a legacy object whose members a named field shadows (``<input name=action>``
makes ``form.action`` that input), so the action is read through the interface
(:data:`page_natives.NATIVE_JS`), never off the form. The three answers a page gives
are told apart: ``{"form": false}`` (the field is in no form: a script submits those),
``{"action": url}``, and anything else, which is not an answer
(:class:`FormActionUnreadableError`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import login_form

if TYPE_CHECKING:
    from nodriver import Tab

#: ``form(field)``: ``{"form": false}`` for a field in no form, ``{"action": url}``
#: otherwise, ``null`` for no field at all.
_ACTION_JS = """const form = (target) => {
    if (!target) return null;
    if (!target.form) return {form: false};
    const fallback = submitters(target.form)[0];
    return {action: fallback && fallback.hasAttribute('formaction')
        ? fallback.formAction : native(HTMLFormElement, 'action').call(target.form)};
};"""


class FormActionUnreadableError(Exception):
    """The destination of a form could not be read as a URL: the field is gone, the
    frame has no world, or the page's answer is not a string. It is never "no form"."""


async def form_action(tab: Tab, kind: str, frame_id: str) -> str | None:
    """Where the form around the visible ``kind`` field of ``frame_id`` submits to,
    as an absolute URL the browser resolved, or ``None`` when that field is in no
    form. Raises :class:`FormActionUnreadableError` when the answer is anything else,
    and ``ValueError`` for a ``kind`` that is not one of :data:`login_form.KINDS`."""
    if kind not in login_form.KINDS:
        raise ValueError(f"kind must be one of {login_form.KINDS}")
    picked = "usernames()[0]" if kind == "username" else "passwords[0]"
    script = (
        "(() => {" + login_form._LIB_JS + _ACTION_JS + f"return form({picked}); }})()"
    )
    result = await login_form._evaluate(
        tab, cdp.page.FrameId(frame_id), script, by_value=True
    )
    value = None if result is None else result.value
    if isinstance(value, dict):
        if value.get("form") is False:
            return None
        action = value.get("action")
        if isinstance(action, str) and action:
            return action
    raise FormActionUnreadableError
