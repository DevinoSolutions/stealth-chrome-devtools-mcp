"""The one way to focus a held node, and the one question "does it hold the focus".

A key goes to whatever holds the page's focus, so a tool that sends keys to a node it
resolved earlier has to ask, before EACH key, whether that node is still the one that
will hear it. Two things answer it, and each is spelled once, here, for the sealed login
(:mod:`login_form_action`, T-24632) and the text tools (:mod:`text_entry`) alike:

* :func:`focus` is ``DOM.focus``, the browser's own command. ``Element.focus`` of
  nodriver calls ``node.focus()`` in the PAGE's world, where a page can replace the
  method (measured: ``field.focus = () => other.focus()`` sent every character after
  the third to ``other``), and where it does nothing at all for a node the page
  replaced (``replaceWith(clone)``: the old node still answers, and focusing it moves
  nothing).
* :data:`ASK_JS` / :data:`ASK_IN_HOST_JS` read, in the isolated world and through the
  interface (:mod:`page_natives`), whether the node is still in a document and the
  focused element of its own tree (its document, or the shadow root it is in). They
  answer :data:`GONE` for a node that left, so "the page replaced it" and "the page
  gave the focus to something else" are two answers, never one: a replaced field is
  not one that lost the focus, and the two get different sentences.

``ASK_IN_HOST_JS`` also counts the editing host: a node inside a ``contenteditable``
element is typed into through the host, which is what holds the focus (``DOM.focus``
of such a child answers "Element is not focusable" and the host keeps it), but only
while the caret (the selection's anchor) is inside that node: with the caret in a
sibling, the keys would land there, so the node is not held. The login asks the strict
form, where a field that is not itself the focused element is not held, whatever
contains it.

:func:`fingerprint` is what a successor is compared with (see ``text_entry.Entry``): a
page that replaces the field before the first key may have left a DIFFERENT element
matching the caller's selector, and only one that looks like the field is typed into.

This module is the home rather than ``element_resolution`` (next to
:func:`element_resolution.require_connected`, which it uses for its vocabulary) because
that module sits at its line budget; it takes :class:`ElementDisconnected` from there
and the one connectivity fragment from :mod:`click_target`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import click_target, page_natives
from stealth_chrome_devtools_mcp.embedded.element_resolution import ElementDisconnected

if TYPE_CHECKING:
    from nodriver import Element

#: What the read answers for a node that is no longer in a document. Never ``null``: a
#: script that threw reads as ``null`` for a node of another process.
GONE = "gone"

#: ``connected`` and ``held`` for ``field``, in a script that has ``native`` (the
#: login's own, or :data:`page_natives.WRAPPER_JS`'s). ``held`` is false for a node that
#: is not connected: it has no tree to hold a focus in. ``__HOST__`` is whether a node
#: inside the focused ``contenteditable`` host counts (see the module docstring).
_HELD = (
    "\n"
    + click_target.CONNECTIVITY_JS
    + """
const connected = connectivity(field) === "__YES__";
const caret = (node) => native(Selection, 'anchorNode').call(
    native(Document, 'getSelection').call(native(Node, 'ownerDocument').call(node)));
let held = false;
if (connected) {
    const root = native(Node, 'getRootNode').call(field);
    const kind = native(Node, 'nodeType').call(root) === 11 ? ShadowRoot : Document;
    const active = native(kind, 'activeElement').call(root);
    held = active === field || (__HOST__ && active !== null
        && native(HTMLElement, 'isContentEditable').call(field)
        && native(Node, 'contains').call(active, field)
        && native(Node, 'contains').call(field, caret(field)));
}"""
).replace("__YES__", click_target.CONNECTED_YES)

#: The strict form, for a script that goes on to ask something else of the field.
HELD_JS = _HELD.replace("__HOST__", "false")

#: ``(field) => held``, or :data:`GONE`: the question asked before every key.
ASK_JS = (
    "(field) => {"
    + page_natives.NATIVE_JS
    + HELD_JS
    + f"return connected ? held : '{GONE}'; }}"
)
ASK_IN_HOST_JS = ASK_JS.replace(HELD_JS, _HELD.replace("__HOST__", "true"))


#: ``(field) => string``: tag, ``type``, ``name`` and ``id`` of ``field``, through the
#: interface (:mod:`page_natives`), so a page cannot answer for it.
FINGERPRINT_JS = (
    "(field) => {"
    + page_natives.NATIVE_JS
    + """
const get = (name) => native(Element, 'getAttribute').call(field, name);
return [native(Element, 'tagName').call(field), get('type'), get('name'),
    get('id')].join('\\u0001');
}"""
)


async def fingerprint(element: Element) -> str:
    """What ``element`` looks like to the caller's selector: tag, ``type``, ``name``,
    ``id``. Read from a node that may already have left its document (the attributes
    stay readable), so it is never a connectivity answer."""
    answer = await page_natives.run(element, FINGERPRINT_JS)
    if not isinstance(answer, str):
        raise page_natives.ReadError(
            "the page could not describe the element: it answered with "
            f"{type(answer).__name__}"
        )
    return answer


#: ``(any node) => bool``: nothing that takes typed text holds the focus: the focused
#: element of the document (followed into open shadow roots) is none, or is not an
#: input, textarea, select, frame or editing host. A heading or a link that a submit
#: focused is not one; the body is not one. Through the interface; asked of a node
#: that is still in the document, after the field left.
NO_EDITOR_JS = (
    "(node) => {"
    + page_natives.NATIVE_JS
    + """
const doc = native(Node, 'ownerDocument').call(node);
let active = native(Document, 'activeElement').call(doc);
const editors = ['INPUT', 'TEXTAREA', 'SELECT', 'IFRAME', 'FRAME', 'OBJECT', 'EMBED'];
while (active !== null) {
    const inner = native(Element, 'shadowRoot').call(active);
    const next = inner === null ? null
        : native(ShadowRoot, 'activeElement').call(inner);
    if (next === null) break;
    active = next;
}
return active === null
    || !(editors.includes(native(Element, 'tagName').call(active))
        || native(HTMLElement, 'isContentEditable').call(active));
}"""
)

#: ``(field) => bool``: whether ``field`` is editable content (inside an editing host).
EDITABLE_JS = (
    "(field) => {"
    + page_natives.NATIVE_JS
    + "\nreturn native(HTMLElement, 'isContentEditable').call(field); }"
)


async def no_editor_focused(element: Element) -> bool:
    """Whether nothing that takes typed text holds the page's focus
    (:data:`NO_EDITOR_JS`), asked through ``element``, a node in the document."""
    answer = await page_natives.run(element, NO_EDITOR_JS)
    if not isinstance(answer, bool):
        raise page_natives.ReadError(
            "the page could not say what holds the focus: it answered "
            f"with {type(answer).__name__}"
        )
    return answer


async def editable(element: Element) -> bool:
    """Whether ``element`` is editable content; ``False`` when it cannot be asked."""
    try:
        return await page_natives.run(element, EDITABLE_JS) is True
    except page_natives.ReadError:
        return False


async def focus(element: Element) -> None:
    """``DOM.focus`` of ``element``: the browser's command, which no script of the page
    can replace. A node that left raises Chrome's own reply (``ProtocolException``),
    and one that cannot take the focus raises "Element is not focusable"."""
    await element.tab.send(cdp.dom.focus(backend_node_id=element.backend_node_id))


async def holds(element: Element) -> bool:
    """Whether ``element`` is the focused element of its tree, or sits inside the
    focused editing host (:data:`ASK_IN_HOST_JS`). Raises :class:`ElementDisconnected`
    for a node the page removed or replaced; a read that fails (a reply that is no
    boolean, a script that threw) is :class:`page_natives.ReadError`, never "held"."""
    answer = await page_natives.run(element, ASK_IN_HOST_JS)
    if answer == GONE:
        raise ElementDisconnected("the element is no longer in its document")
    if not isinstance(answer, bool):
        raise page_natives.ReadError(
            "the page could not say whether the element holds the focus: it answered "
            f"with {type(answer).__name__}"
        )
    return answer
