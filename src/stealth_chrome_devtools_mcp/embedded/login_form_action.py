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
  between the typing and the key (a button inserted by the first ``input`` event), not
  a page that waits for the key itself, and not a script of the allowed host acting as
  that host: the vault only protects a password from being sent to a host it does not
  allow, not from the allowed site's own code.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import login_form, page_natives

if TYPE_CHECKING:
    from nodriver.core.element import Element

#: ``form(field)``: ``{"form": false}`` for a field in no form, ``{"action": url}``
#: otherwise.
_ACTION_JS = """const form = (target) => {
    if (!target.form) return {form: false};
    const fallback = submitters(target.form)[0];
    return {action: fallback && fallback.hasAttribute('formaction')
        ? fallback.formAction : native(HTMLFormElement, 'action').call(target.form)};
};"""

#: ``(field) => answer``, sent to the field's own world: the shared library, then ask.
_SCRIPT = "(field) => {" + login_form.LIB_JS + _ACTION_JS + "return form(field); }"


class FormActionUnreadableError(Exception):
    """The destination of a form could not be read as a URL: the field is gone, the
    frame has no world, or the page's answer is not a string. It is never "no form"."""


async def form_action(field: Element | login_form.RemoteField) -> str | None:
    """Where the form around ``field`` (what :func:`login_form.find_field` returned)
    submits to, as an absolute URL the browser resolved, or ``None`` when the page
    says that field is in no form. Raises :class:`FormActionUnreadableError` when the
    answer is anything else (a field that is gone, a script that threw, a reply that
    is not a URL)."""
    try:
        if isinstance(field, login_form.RemoteField):
            value = await field.apply(_SCRIPT)
        else:
            value = await page_natives.run(field, _SCRIPT)
    except (page_natives.ReadError, ProtocolException) as error:
        raise FormActionUnreadableError from error
    if isinstance(value, dict):
        if value.get("form") is False:
            return None
        action = value.get("action")
        if isinstance(action, str) and action:
            return action
    raise FormActionUnreadableError
