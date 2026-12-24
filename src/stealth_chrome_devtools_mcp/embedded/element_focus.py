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

``ASK_IN_HOST_JS`` also counts the editing host: a node that is itself editable content
(not an ``input`` or a ``textarea``) inside a ``contenteditable`` element is typed into
through the host, which is what holds the focus (``DOM.focus`` of such a child answers
"Element is not focusable" and the host keeps it), but only while the caret (the
selection's anchor) is inside that node: with the caret in a sibling, the keys would
land there, so the node is not held. The login asks the strict form, where a field
that is not itself the focused element is not held, whatever contains it.

**Where a key's text went (T-24804).** Holding the focus BEFORE a key says nothing about
where the key's text lands: Chrome delivers it to whatever holds the focus AFTER
``keydown``, so a page whose ``keydown`` focuses another field and whose ``keyup`` or
``input`` gives the focus back passes every check and takes every character. So the
typing arms a WATCH (:data:`ARM_JS`) before the first key: a capturing ``beforeinput`` /
``input`` listener on the ``window`` of the field's frame, in the isolated world (a page
cannot reach it, replace what it calls, or see it), that counts the TRUSTED events (the
ones Chrome raised for a key, never one a script dispatched) whose real target
(``composedPath()[0]``) is not the field: the field, the host of the closed shadow root
the field is in, or, for a field that is itself editable content (not an ``input`` or a
``textarea``, whose text only ever lands in itself), the editing host it is typed into
are the field. An ``input`` inside a ``contenteditable`` element is not typed into
through that element: an edit at the element is another target. The count is read
in the same script as the held-focus question (:data:`ASK_JS`, :data:`ASK_IN_HOST_JS`),
which also clears it, so the question asked before every key costs no extra round trip
and says what the PREVIOUS key did. The rule for keys that raise no event is one line:
an event at another target is a failure and the absence of an event is never one (Enter
in an input, Tab, a key a page cancels on ``keydown``, an arrow). The absence is what
the held-focus question and the read-back after the keys judge, as before. What it
cannot see is a page that stops the event before the watch hears it (a capturing
listener on the same ``window``, registered earlier, that calls
``stopImmediatePropagation``): that page is the field's own site, which can read the
field anyway. The text tools keep that limit. The sealed login does not: it needs
``Reading.whole`` for every key (the field itself heard a ``beforeinput`` AND an
``input``), so a key whose events nobody at the field heard is a refusal, not a pass; a
page that stops EVERY event gets refused at the second key, which is the price (such a
page also never runs its own input handlers).

**A field the page blurred (T-25326).** A page that blurs the field on ``input`` and
focuses it again from ``setTimeout(0)`` has the focus back a few milliseconds after
the key, so a question asked right after a key (``delay_ms=0``) can find the body
holding it. :func:`returns` waits for the SAME node to hold the focus again,
:data:`RETURN_SECONDS` at most, by reading only. Measured (headless Chrome on
Windows, 50 calls of 18 keys, ``delay_ms=0``): that page's timer ran 9 ms after the
key at the median and 17.8 ms at the most (856 timers), and the wait took 11 ms at
the median and 27 ms at the most. The 2 s bound is 110 times the slowest timer and
twice the late timers of T-24787 (up to about 1 s on a loaded runner; macOS is not
measured): a longer bound only lengthens the refusal of a page that does not give the
focus back, and the wait of a page that gives it back late on every key, per key.
The wait is for a focus that went NOWHERE only: the document's focused element is its
body or its document element, which is what a plain ``blur()`` leaves (measured on that
page). Another element holding it (an input, a button, an editing host, an iframe) is
refused at once, as it was before the wait: a page that moves the focus to another
element and back within the bound would otherwise be typed into, with its text at the
other element, whenever it also hides the events from the watch (and into an iframe
unseen, as the watch is armed in the field's frame only).

:func:`fingerprint` is what a successor is compared with (see ``text_entry.Entry``): a
page that replaces the field before the first key may have left a DIFFERENT element
matching the caller's selector, and only one that looks like the field is typed into.

This module is the home rather than ``element_resolution`` (next to
:func:`element_resolution.require_connected`, which it uses for its vocabulary) because
that module sits at its line budget; it takes :class:`ElementDisconnected` from there
and the one connectivity fragment from :mod:`click_target`.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, NamedTuple

from nodriver import cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import click_target, page_natives
from stealth_chrome_devtools_mcp.embedded.element_resolution import ElementDisconnected

if TYPE_CHECKING:
    from nodriver import Element

#: What the read answers for a node that is no longer in a document. Never ``null``: a
#: script that threw reads as ``null`` for a node of another process.
GONE = "gone"

#: ``connected``, ``held`` and ``elsewhere`` for ``field``, in a script that has
#: ``native`` (the login's own, or :data:`page_natives.WRAPPER_JS`'s). ``held`` is
#: false for a node that is not connected: it has no tree to hold a focus in.
#: ``elsewhere`` is true when the node does not hold the focus and the document's
#: focused element is not a bare body or document element (an editable one, a
#: ``contenteditable`` or ``designMode`` page, takes keys, so it is another element).
#: ``__HOST__`` is whether a node inside the focused ``contenteditable`` host counts
#: (see the module docstring).
_HELD = (
    "\n"
    + click_target.CONNECTIVITY_JS
    + """
const connected = connectivity(field) === "__YES__";
const caret = (node) => native(Selection, 'anchorNode').call(
    native(Document, 'getSelection').call(native(Node, 'ownerDocument').call(node)));
let held = false;
let elsewhere = false;
if (connected) {
    const root = native(Node, 'getRootNode').call(field);
    const kind = native(Node, 'nodeType').call(root) === 11 ? ShadowRoot : Document;
    const active = native(kind, 'activeElement').call(root);
    held = active === field || (__HOST__ && active !== null
        && !['INPUT', 'TEXTAREA'].includes(native(Element, 'tagName').call(field))
        && native(HTMLElement, 'isContentEditable').call(field)
        && native(Node, 'contains').call(active, field)
        && native(Node, 'contains').call(field, caret(field)));
    const doc = native(Node, 'ownerDocument').call(field);
    const top = native(Document, 'activeElement').call(doc);
    const bare = top === null || ((top === native(Document, 'body').call(doc)
        || top === native(Document, 'documentElement').call(doc))
        && native(Document, 'designMode').call(doc) !== 'on'
        && !native(HTMLElement, 'isContentEditable').call(top));
    elsewhere = !held && !bare;
}"""
).replace("__YES__", click_target.CONNECTED_YES)

#: The strict form, for a script that goes on to ask something else of the field.
HELD_JS = _HELD.replace("__HOST__", "false")

#: The one key the watch lives under, a ``Symbol.for`` property of the ISOLATED world's
#: ``window`` (the page's world has its own ``window`` and never sees it).
WATCH_KEY = "stealth.typing.watch"

#: ``(field) => true``: arms the watch for ``field`` (any watch left by an earlier call
#: is disposed first). ``outside`` counts the trusted ``beforeinput`` / ``input`` events
#: whose real target is not ``field``: both, because ``beforeinput`` fires at the
#: element the key was addressed to and ``input`` at the one that took the edit, and a
#: page's ``beforeinput`` handler can move the focus in between (measured:
#: ``Input.insertText`` then put the text in the other field, ``beforeinput`` at the
#: field and ``input`` at the other). ``seen`` counts every one. A node inside a closed
#: shadow root is told by the host of the root (the target is retargeted to it, and
#: nothing else can be named).
_ARM = (
    "(field) => {"
    + page_natives.NATIVE_JS
    + page_natives.ROOTS_JS
    + """
const key = Symbol.for('__KEY__');
if (window[key] !== undefined) window[key].dispose();
const closedHosts = [];
for (let n = field, r = getRootNode.call(n); shadow(r, 'host') !== null;
     r = getRootNode.call(n)) {
    if (shadow(r, 'mode') === 'closed') closedHosts.push(shadow(r, 'host'));
    n = shadow(r, 'host');
}
const typed = ['INPUT', 'TEXTAREA'].includes(native(Element, 'tagName').call(field));
const landed = (at) => {
    if (at === field || closedHosts.includes(at)) return true;
    if (typed) return false;
    try {
        return native(HTMLElement, 'isContentEditable').call(at)
            && native(Node, 'contains').call(at, field);
    } catch (error) { return false; }
};
const watch = {outside: 0, seen: 0, before: 0, after: 0, blocked: 0};
const hear = (kind) => (e) => {
    if (!e.isTrusted) return;
    const path = native(Event, 'composedPath').call(e);
    watch.seen += 1;
    if (!landed(path.length ? path[0] : native(Event, 'target').call(e))) {
        watch.outside += 1;
    } else if (kind === 'input') { watch.after += 1; } else { watch.before += 1; }
};
const heard = ['beforeinput', 'input'].map((kind) => [kind, hear(kind)]);
__GUARD__
heard.forEach(([kind, one]) => window.addEventListener(kind, one, true));
watch.dispose = () => {
    heard.forEach(([kind, one]) => window.removeEventListener(kind, one, true));
    delete window[key];
};
Object.defineProperty(window, key,
    {configurable: true, enumerable: false, value: watch});
return true; }"""
).replace("__KEY__", WATCH_KEY)


def armed(guard: str = "") -> str:
    """The arming script with ``guard`` (JS) added to the watch, after ``heard`` is
    built and before it is listened to: it may use ``native``, ``field``, ``landed`` and
    ``watch``, and push ``[event, listener]`` pairs on ``heard`` (disposed with the
    rest, its cancellations counted in ``watch.blocked``). The sealed login adds its
    Enter guard this way (:mod:`login_form_action`, T-24787), so there is ONE watch to
    arm and to dispose."""
    return _ARM.replace("__GUARD__", guard)


#: The watch of the typing and of the text tools: no guard.
ARM_JS = armed()

#: ``(any node) => number``: disposes the watch of the node's frame, if there is one,
#: and answers how many keys its Enter guard cancelled (``0`` for no watch, or one
#: without the guard).
DISARM_JS = (
    "(node) => {"
    + """
const watch = window[Symbol.for('__KEY__')];
const blocked = watch === undefined ? 0 : watch.blocked;
if (watch !== undefined) watch.dispose();
return blocked; }"""
).replace("__KEY__", WATCH_KEY)

#: What ``outside`` is read as (and cleared, unless ``__DRAIN__`` is false) in the same
#: script as the held-focus question, after it.
_WATCH_READ = (
    """
const watch = window[Symbol.for('__KEY__')];
const outside = watch === undefined ? 0 : watch.outside;
const inside = watch === undefined ? 0 : watch.seen - watch.outside;
const whole = watch !== undefined && watch.before > 0 && watch.after > 0;
if (__DRAIN__ && watch !== undefined) {
    watch.outside = 0; watch.seen = 0; watch.before = 0; watch.after = 0;
}"""
).replace("__KEY__", WATCH_KEY)


def _ask(*, host: bool, drain: bool) -> str:
    """``(field) => {held, outside}``, or :data:`GONE` for a node that is not in a
    document: the question asked before every key, and the watch's count with it."""
    return (
        "(field) => {"
        + page_natives.NATIVE_JS
        + _HELD.replace("__HOST__", "true" if host else "false")
        + _WATCH_READ.replace("__DRAIN__", "true" if drain else "false")
        + "return connected ? {held, outside, inside, whole, elsewhere} : "
        + f"'{GONE}'; }}"
    )


#: The strict form (the login's) and the editing-host form (the text tools'), each
#: clearing the count; the last is the same question without clearing it.
ASK_JS = _ask(host=False, drain=True)
ASK_IN_HOST_JS = _ask(host=True, drain=True)
ASK_IN_HOST_PEEK_JS = _ask(host=True, drain=False)


class Reading(NamedTuple):
    """The answer to :data:`ASK_JS`: whether the node holds the focus, and how many
    trusted input events reached another element (``outside``) and the field
    (``inside``) since the last drained read, and whether the field heard BOTH a
    ``beforeinput`` and an ``input`` (``whole``: the two halves of one edit, each at the
    field; the login asks it of every key), and, for a node that does not hold the
    focus, whether ANOTHER ELEMENT holds it (``elsewhere``: the document's focused
    element is not a bare body or document element, which is what a plain ``blur()``
    leaves; an input, a button, an iframe, an editing host, an editable body)."""

    held: bool
    outside: int
    inside: int
    whole: bool
    elsewhere: bool = False


def reading(answer: object) -> Reading | None:
    """:class:`Reading` of a page's answer, ``None`` for :data:`GONE`. An answer that is
    neither is :class:`page_natives.ReadError`, never "held" and never "nothing went
    elsewhere"."""
    if answer == GONE:
        return None
    if isinstance(answer, dict):
        held = answer.get("held")
        outside, inside = answer.get("outside"), answer.get("inside")
        whole, elsewhere = answer.get("whole"), answer.get("elsewhere")
        if (
            isinstance(held, bool)
            and isinstance(outside, int)
            and isinstance(inside, int)
            and isinstance(whole, bool)
            and isinstance(elsewhere, bool)
        ):
            return Reading(held, outside, inside, whole, elsewhere)
    raise page_natives.ReadError(
        "the page could not say whether the element holds the focus: it answered "
        f"with {type(answer).__name__}"
    )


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


#: ``(field) => string | null``: tag, ``type``, ``id`` and ``name`` of the focused
#: element of ``field``'s own tree (its document, or the shadow root it is in),
#: ``null`` when nothing holds it. Through the interface: a page cannot answer for it.
HOLDER_JS = (
    "(field) => {"
    + page_natives.NATIVE_JS
    + """
const root = native(Node, 'getRootNode').call(field);
const kind = native(Node, 'nodeType').call(root) === 11 ? ShadowRoot : Document;
const active = native(kind, 'activeElement').call(root);
if (active === null) return null;
const get = (name) => native(Element, 'getAttribute').call(active, name) || '';
return [native(Element, 'tagName').call(active), get('type'), get('id'),
    get('name')].join('\\u0001');
}"""
)

#: The attributes :data:`HOLDER_JS` reads after the tag, in its order.
HOLDER_ATTRS = ("type", "id", "name")

#: The longest attribute of the holder a sentence carries.
_HOLDER_CAP = 40


def _shown(attribute: str) -> str:
    """One attribute of a page's element as a sentence may carry it: printable ASCII
    only, cut. It is a name the page chose, never text a person or this tool typed."""
    clean = "".join(c if c.isascii() and c.isprintable() else "?" for c in attribute)
    return clean if len(clean) <= _HOLDER_CAP else clean[:_HOLDER_CAP] + "..."


async def holder(element: Element) -> str:
    """What holds the focus of ``element``'s tree, as ``<input type="text" id="x">``
    (tag, then the attributes it has among ``type``, ``id`` and ``name``), ``the page
    body`` when the body or nothing does. ``""`` when it cannot be read: the caller's
    sentence then says less, never something it does not know."""
    try:
        answer = await page_natives.run(element, HOLDER_JS)
    except (ProtocolException, page_natives.ReadError):
        return ""
    if answer is None:
        return "the page body"
    if not isinstance(answer, str):
        return ""
    tag, *rest = answer.split("\u0001")
    if tag in ("BODY", "HTML"):
        return "the page body"
    given = [
        f'{n}="{_shown(v)}"' for n, v in zip(HOLDER_ATTRS, rest, strict=False) if v
    ]
    return f"<{_shown(tag).lower()}{''.join(' ' + g for g in given)}>"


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


async def arm(element: Element) -> None:
    """Arm the watch for ``element`` (:data:`ARM_JS`): from now on the reads of
    :func:`read` say whether an edit went to another element."""
    if await page_natives.run(element, ARM_JS) is not True:
        raise page_natives.ReadError("the page could not arm the key watch")


async def disarm(element: Element) -> None:
    """Dispose the watch of ``element``'s frame (:data:`DISARM_JS`)."""
    await page_natives.run(element, DISARM_JS)


async def read(element: Element, *, drain: bool = True) -> Reading:
    """Whether ``element`` is the focused element of its tree, or sits inside the
    focused editing host (:data:`ASK_IN_HOST_JS`), and the watch's count of edits that
    reached another element since the last read that drained it. Raises
    :class:`ElementDisconnected` for a node the page removed or replaced; a read that
    fails (a reply that is neither, a script that threw) is
    :class:`page_natives.ReadError`, never "held"."""
    script = ASK_IN_HOST_JS if drain else ASK_IN_HOST_PEEK_JS
    answer = reading(await page_natives.run(element, script))
    if answer is None:
        raise ElementDisconnected("the element is no longer in its document")
    return answer


async def holds(element: Element) -> bool:
    """:attr:`Reading.held` of ``element``, leaving the watch's count for the read that
    asks about the keys (:func:`read`)."""
    return (await read(element, drain=False)).held


#: How long :func:`returns` waits for a field that does not hold the focus to get it
#: back, in seconds (T-25326). It is what a page that takes the focus from the field and
#: does not give it back adds to the call that is refused for it (once), and what a
#: page that gives it back late on EVERY key adds to EVERY key (up to this much each:
#: 5 keys, 10 s). It has to exceed how late a page's own timer runs (see the module
#: docstring).
RETURN_SECONDS = 2.0

#: The pause between two reads of :func:`returns`, in seconds.
RETURN_POLL_SECONDS = 0.005


async def returns(element: Element) -> bool:
    """Whether the focus comes back to ``element`` within :data:`RETURN_SECONDS`
    (T-25326), asked by reading only: nothing is sent to the page while it waits, so no
    key can reach whatever holds the focus meanwhile. It answers for THE SAME node and
    for no other. It is for a focus that went NOWHERE (the body holds it): it stops at
    once, ``False``, at a read that finds ANOTHER ELEMENT holding it
    (:attr:`Reading.elsewhere`), as the caller refuses a focus there without waiting
    (a page that moves the focus to another element and back within the bound would
    otherwise get its keys at that element). A focus that stays nowhere is ``False``
    after the bound, as it was refused before this wait existed. It reads at least
    once, whatever the bound. A node that leaves its document
    while it waits raises, as :func:`read` does."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + RETURN_SECONDS
    while True:
        await asyncio.sleep(RETURN_POLL_SECONDS)
        answer = await read(element, drain=False)
        if answer.held:
            return True
        if answer.elsewhere or loop.time() >= deadline:
            return False
