"""THE one home for pressing a key in a page, and for proving the text landed.

F-873. ``type_text`` used to answer ``True`` for two things it had not done,
and both answers came from the same place: nothing here asked Chrome anything.

**What a key press is.** Every key this tool sends goes out as
``Input.dispatchKeyEvent`` with a ``keyDown``/``keyUp`` pair, and the
``keyDown`` carries ``text``. That is not decoration:

* nodriver's ``Element.send_keys`` dispatches a lone ``char`` event per
  character (``core/element.py:708``). A ``char`` commits the character —
  ``keypress`` and ``input`` fire, trusted — but ``keydown`` and ``keyup``
  never do, so a page whose autocomplete, shortcut or validation handling is
  bound to ``keydown`` (which is most of them) saw a value appear without a
  single key being pressed.
* Enter is the same key with ``text="\\r"``, and the ``text`` is the whole of
  it. A form's *implicit submission* is performed by Blink on the **keypress**,
  and only a ``keyDown`` carrying ``text`` makes Chrome synthesise one.
  Measured against a one-input form with a submit listener, Chrome 152:
  a page-constructed ``KeyboardEvent`` (``isTrusted: false``) -> 0 submits;
  ``rawKeyDown`` (trusted, no keypress) -> 0 submits; ``keyDown(text="\\r")``
  -> keydown + keypress + **1 submit**. Adding a separate ``char`` event on top
  produced a second keypress and **2 submits** — which is why :func:`press_key`
  sends exactly two events and never a third.

**What a success is.** :func:`verify_received` is the answer to "did the page
take it". It compares the element's own text against the baseline read just
before the characters went out, and a control that took every event and moved
nothing is a FAILURE that raises. Measured on the same Chrome, every key event
delivered and the value unchanged: ``readonly``, ``range``, ``color``. The tool
used to report all three as success. ``date`` is deliberately NOT in that list
or in the hint :func:`verify_received` raises: the local Chrome 152 build
refused digits into a ``<input type="date">``, but PR #110's gate measured all
three CI cells ACCEPTING them, so it is a build-dependent shape and naming it as
a known refusal would be a claim the evidence does not support.

The test is "did anything change", deliberately, and not "does it now contain
exactly what I typed": an input mask, an autocomplete that rewrites, a
``number`` field that normalises, a page that upper-cases — all of those DID
receive the input, and a stricter test would have turned each of them into a
new false alarm, which is the same defect wearing the opposite sign.

**No message here ever carries the text.** The field that refused may be a
password box, and a raised ``ToolError`` travels further than the caller: the
``section_tool`` wrapper hands every escaping exception to
``debug_logger.log_tool_failure`` (the in-memory ring — that entry point
deliberately withholds the durable line, F-782/F-835, precisely because a
failure message echoes the caller's own arguments), and the exception itself
goes on to the client and to Sentry. So every message here reports shape and
count only (the selector, how many characters were typed, how many the element
holds). Same discipline as F-869's storage reader, for the same reason.

**Where the keys go (T-24641).** A key goes to whatever holds the page's focus, and
the element a tool resolved may no longer be it: a page that replaces a field
(``el.replaceWith(el.cloneNode(true))``, what a framework re-render does) leaves the
tool holding a node in no document, which still answers reads and takes no focus.
:func:`type_lines` and :func:`paste` therefore focus the held node with ``DOM.focus``
and ask, natively, whether it holds the focus (:mod:`element_focus`) BEFORE EVERY KEY,
through the one ``before_key`` hook of :func:`type_characters` (the sealed login's
too). The question has two answers that are never mixed up: the field LEFT (replaced
or removed), and it is there but another element holds the focus.

The hook asks BEFORE it focuses, once a key is out: ``DOM.focus`` hands the focus back,
so focusing first would hide that the last key's own handler had taken it (a ``keydown``
that moves the focus sends that key's text to the other element, and the next focus
makes everything look fine). So a key is judged by what the PREVIOUS key left behind,
and the last key by one more check after it (:meth:`Entry.after_keys`): a key whose
handler moves the focus and leaves it there costs at most ONE key's text elsewhere,
and then the call stops and says so (a page that hides the events from the watch is the
limit named below).

A field that does not hold the focus there is not always refused at once (T-25326): a
page that blurs it on ``input`` and focuses it again from a timer has the focus back a
few milliseconds after the key, and ``delay_ms=0`` asks before the timer ran. The wait
is for a focus that went NOWHERE only (the document's focused element is its body, what
a plain ``blur()`` leaves): the field gets :data:`element_focus.RETURN_SECONDS` to have
it back (:func:`element_focus.returns`, reads only: no key and no ``DOM.focus`` while
it waits, and only THIS node getting the focus ends it). A focus on ANOTHER ELEMENT (an
input, a button, an editing host, an iframe) is refused at once, as it was before the
wait, and so is a key whose text the watch saw arrive at another element; a read of
the wait that finds another element holding the focus ends it there. A focus that
stays nowhere is refused after the bound with the sentence it always had. The cost, in
the worst case: a page that blurs the field for good adds the bound to the one call it
refuses, once; a page that gives the focus back late after EVERY key adds up to the
bound to every key (``RETURN_SECONDS`` is 2 s: 5 keys, 10 s). A field that holds the
focus costs no wait at all.

What the wait lets through that main refused: a page that, on a key, drops the focus to
NOWHERE (``blur()``) and gives it back to the field within the bound, so every key
after the first waits for it. Keys are sent only while the field holds the focus (none
while it waits), so what remains is what the page can do with the field in between,
which it can do without any key of ours (it is the page's own field). The refusal at
once restores main's behaviour only for a focus that STAYS on another element. A page
that hides its events from the watch, moves the focus to E, lets the text land there,
calls ``E.blur()`` and gives the field the focus from a timer is still waited for (the
focus went nowhere when it was read); main has the same hole when the page refocuses
synchronously, so it is not a regression. An editable body (``contenteditable`` or
``designMode``) is not nowhere: it takes keys, and is refused at once. A field inside
an iframe whose focus moves to the PARENT document is not told from a blur: measured,
a same-origin iframe's document then answers ``BODY`` as its focused element (and
``hasFocus()`` false), so it is waited for. A cross-origin frame was not measured. The
question that would tell (whether the document has the focus) is not asked, because it
is also false for a window nobody focused, which was not measured.

A key's text goes to whatever holds the focus AFTER ``keydown``, and the next check
cannot see a focus that was moved away and given back in between (on ``keyup``, on
``input``, from a microtask): so the typing also arms a watch before the first key
(:func:`element_focus.arm`), a capturing ``beforeinput`` / ``input`` listener of the
field's frame in the isolated world, and the read that is made before every key and
after the last (:func:`element_focus.read`) says whether any trusted edit reached an
element other than the field since the one before (T-24804). One that did stops the call
at once (:meth:`Entry.elsewhere`): at most ONE key's text is elsewhere, and the sentence
says which, unless the page hides the events from the watch. The rule for keys that
raise no event is that the absence of one is never a failure (Enter in an input, a key
the page cancels on ``keydown``, a full or read-only field): only an event at another
target is, and what no event can say is left to the focus question and to the read-back
below. Two pages are therefore not caught here, and both are named in the changelog: one
that stops the events ahead of the watch (a capturing listener on the same ``window``,
registered earlier), and, on the LAST key, one that cancels ``beforeinput``, puts the
character elsewhere by script and moves the focus (nothing tells it from an input mask).
The sealed login asks more of every key (``login_form_action``). The watch is disposed
when the call ends. Only while NOTHING has been sent is a departure answered by
resolving the caller's own selector again (nothing is typed yet, so a retry cannot
duplicate anything); the focus, the clear and the baseline are then done on the
successor, and only on a successor that is a NEW node (the backend ids of every element
the selector matched when the call began are recorded, and none of them is a successor:
a field that was already on the page is not a re-mounted one) AND looks like the field
it replaces (:func:`element_focus.fingerprint`: tag, ``type``, ``name``, ``id``). Once
any key is out nothing is typed into anything re-resolved: the call stops and says how
many keys went where. A page that replaces its field on every key therefore fails on its
second key, with that sentence, instead of typing wherever its focus happens to be. The
one re-resolve after the LAST key only reads: a framework re-mount that keeps the focus
(STEALTH-...-FQ) is read back through its successor, and only when that successor is a
new node, holds the focus and holds exactly what the baseline plus the text makes. A
successor that holds the focus and other content raises its own sentence
(:meth:`Entry.unconfirmed`), not the one that says the text may be in another field.

The tab and the element both arrive as arguments; what this module imports besides
``nodriver`` and ``tool_errors`` is the departure vocabulary of
:mod:`element_resolution` and the focus of :mod:`element_focus`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING

from nodriver import cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import element_focus
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.element_resolution import (
    REFIND_SECONDS,
    detached_element,
    require_connected,
    resolve_element,
    resolve_elements,
    retry_detached,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from nodriver import Element, Tab

#: The Enter key, as Chrome's own keyboard produces it. ``text="\r"`` is what
#: makes Blink synthesise the keypress that performs implicit submission.
ENTER_KEY = "Enter"
ENTER_TEXT = "\r"
ENTER_VK = 13

#: ``Input.dispatchKeyEvent`` modifier bits: Alt=1, Ctrl=2, Meta=4, Shift=8.
SHIFT = 8
CTRL = 2

#: Select-all + Delete, the keyboard clear a programmatic ``elem.value = ''``
#: falls back to. ``("a", "KeyA", 65)`` under Ctrl, then Delete.
_SELECT_ALL_VK = 65
_DELETE_VK = 46

#: The ONE read-back. It answers with a JSON **string** because that is the one
#: shape ``Element.apply`` cannot corrupt or silently empty: ``apply`` returns
#: ``result[0].value`` and a script that THREW lands there as ``None``, so a
#: non-``str`` answer is "could not be read" and is reported as such rather
#: than mistaken for an empty field. ``contentEditable`` is read from
#: ``textContent`` because such an element has no ``value`` at all.
READ_JS = """(elem) => JSON.stringify({
    editable: !!elem.isContentEditable,
    text: elem.isContentEditable
        ? String(elem.textContent == null ? '' : elem.textContent)
        : String(elem.value == null ? '' : elem.value)
})"""


def _virtual_key_code(char: str) -> int:
    """The Windows virtual-key code for *char*, or 0 where there is none.

    Only the ASCII alphanumerics and space have one that means anything; a
    CJK ideograph, an accented letter or an astral emoji has no VK, and 0 is
    what Chrome itself reports for them. Measured: the full lifecycle carries
    ``"héllo 日本語 👍🏽 ß"`` into an input byte-for-byte with VK 0, exactly as
    the char-only dispatch and ``Input.insertText`` do.
    """
    if char.isascii() and (char.isalnum() or char == " "):
        return ord(char.upper())
    return 0


async def press_key(  # noqa: PLR0913  PERMANENT(function interface)
    tab: Tab,
    *,
    key: str,
    text: str,
    code: str | None = None,
    virtual_key_code: int = 0,
    modifiers: int = 0,
) -> None:
    """Press and release one key: the ONE way a key reaches the page.

    Exactly two events. The ``keyDown`` carries ``text`` (so Chrome synthesises
    the keypress); the ``keyUp`` does not, because a ``keyUp`` with ``text`` is
    meaningless and a third event carrying it would fire a second keypress.
    """
    await tab.send(
        cdp.input_.dispatch_key_event(
            "keyDown",
            modifiers=modifiers,
            text=text,
            unmodified_text=text,
            code=code,
            key=key,
            windows_virtual_key_code=virtual_key_code,
            native_virtual_key_code=virtual_key_code,
        )
    )
    await tab.send(
        cdp.input_.dispatch_key_event(
            "keyUp",
            modifiers=modifiers,
            code=code,
            key=key,
            windows_virtual_key_code=virtual_key_code,
            native_virtual_key_code=virtual_key_code,
        )
    )


async def press_enter(tab: Tab, *, shift: bool = False) -> None:
    """Press Enter, optionally with Shift held.

    ``shift`` is for the page's benefit, not Chrome's: implicit submission does
    not consult the modifier (measured — a shifted Enter submits a one-input
    form just the same), and a textarea takes a newline either way. What the
    modifier buys is that a chat app's ``event.shiftKey`` branch is reachable
    at all, which is the entire reason ``type_text`` has a ``shift_enter``.
    """
    await press_key(
        tab,
        key=ENTER_KEY,
        code=ENTER_KEY,
        text=ENTER_TEXT,
        virtual_key_code=ENTER_VK,
        modifiers=SHIFT if shift else 0,
    )


async def type_characters(
    tab: Tab,
    element: Element,
    text: str,
    delay: float,
    *,
    before_key: Callable[[Element], Awaitable[None]],
) -> None:
    """Type *text* one character at a time, full key lifecycle per character.

    *before_key* is awaited with the element before EACH character and is THE one
    hook (the sealed login's, T-24632, and the text tools', T-24641:
    :meth:`Entry.before_key`). It must focus the element itself and say whether the
    element may take the key: the page's own ``element.focus()`` is not an answer,
    because it runs in the PAGE's world, where a page that replaces ``focus`` on the
    field (measured, headless Chrome on Windows, after the third character:
    ``field.focus = () => other.focus()``) sends every character that follows to
    ``other``, and a field that is gone raises a protocol error from it. What the
    hook raises stops the typing at once (nothing after it is sent). It is the
    caller's own check, never the page's: this function judges nothing about where
    the characters go, and there is no way to call it without one.
    """
    for char in text:
        await before_key(element)
        await press_key(
            tab, key=char, text=char, virtual_key_code=_virtual_key_code(char)
        )
        if delay:
            await asyncio.sleep(delay)


#: The programmatic clear — THE one spelling of it (F-876). ``type_text`` and
#: ``paste_text`` each wrote this string out inline, which is two ways to say one
#: thing in the one path this work unified; the fallback WHEN it throws stays with
#: the caller, because that is policy and this is the sentence.
#:
#: It is deliberately narrow. On a non-input element ``elem.value = ''`` does not
#: throw — it silently creates an expando property named ``value`` (measured on a
#: ``<div>``, Chrome 152) — so this clears a field and reports nothing about
#: whether there was a field to clear. That question is :func:`entered_text`'s.
CLEAR_JS = "(elem) => { elem.value = ''; }"


async def clear_via_keyboard(tab: Tab) -> None:
    """Select-all + Delete, for when a programmatic ``elem.value = ''`` fails.

    The ONE keyboard clear. ``type_text`` used to send WebDriver's private-use
    codepoints here — ``send_keys("\\ue009" + "a")`` then ``send_keys("\\ue017")``
    (U+E009 for Ctrl, U+E017 for Delete) — which dispatches each codepoint as
    literal ``char`` text, and CDP has never spoken that protocol. Measured
    against an ``<input value="preset-value">``: all THREE characters landed
    verbatim (``"\\ue009a\\ue017preset-value"``) and nothing was cleared, so the
    fallback did not merely fail, it corrupted the field it was asked to empty.
    """
    await press_key(
        tab,
        key="a",
        code="KeyA",
        text="",
        virtual_key_code=_SELECT_ALL_VK,
        modifiers=CTRL,
    )
    await press_key(
        tab, key="Delete", code="Delete", text="", virtual_key_code=_DELETE_VK
    )


async def entered_text(element: Element, selector: str) -> str:
    """What *element* currently holds, read through the one :data:`READ_JS`.

    Raises ``ToolError`` when the answer is not the promised JSON string:
    "I could not read it" and "it is empty" are different facts, and only one
    of them may be reported as an empty field.
    """
    answer = await element.apply(READ_JS)
    if not isinstance(answer, str):
        raise ToolError(
            f"could not read '{selector}' back to verify the text landed: "
            f"the page answered with {type(answer).__name__}, "
            "not the promised JSON string"
        )
    try:
        record = json.loads(answer)
    except ValueError:
        raise ToolError(
            f"could not read '{selector}' back to verify the text landed: "
            f"the {len(answer)}-character answer is not valid JSON"
        ) from None
    if not isinstance(record, dict) or not isinstance(record.get("text"), str):
        raise ToolError(
            f"could not read '{selector}' back to verify the text landed: "
            f"the answer carries no text field ({type(record).__name__})"
        )
    return record["text"]


def verify_received(selector: str, entered: str, before: str, after: str) -> None:
    """Raise unless the page took the characters.

    The failure this exists for is the one that used to answer ``True``: every
    event delivered, the element's text exactly as it was.

    Both text tools ask this one question (F-876). The wording says "entered"
    rather than "typed" because ``paste_text`` reaches the same refusing
    controls through a single ``Input.insertText`` rather than a key event per
    character, and a message naming keys would be a message about the wrong
    mechanism half the time. The hint stays HEDGED ("may be") and names only
    ``readonly``, ``range`` and ``color``: they are the shapes measured to refuse
    on every build, while ``date`` refused on the local Chrome 152 and was
    measured ACCEPTING digits on all three of PR #110's CI cells.
    """
    if after != before:
        return
    raise ToolError(
        f"entered {len(entered)} character(s) into '{selector}' but the "
        f"element's text did not change (still {len(after)} character(s)) — "
        "the text did not arrive in the field and may have gone to another "
        "element, or the page did not accept the input. The control may be "
        "read-only or disabled, a non-text input type (range and color take "
        "neither typed characters nor an insert), or governed by a script that "
        "cancels the input."
    )


#: How long a focus handler gets to run before the field is cleared and read (the
#: pause ``type_text`` and ``paste_text`` always had after the focus and the clear).
_SETTLE_S = 0.1


#: How many times a field is focused before it is said not to take the focus: a page
#: that hands the focus to a decoy from the field's own ``focusin`` usually does it once
#: (Amazon's autofill hint), and the focus that follows stays. A focus Chrome REFUSES is
#: never repeated: nothing a second ``DOM.focus`` does changes that answer.
FOCUS_ATTEMPTS = 3

#: The pause before the field is focused again, in seconds.
_REFOCUS_S = 0.05


class NotHeldError(ToolError):
    """The field is in its document and does not hold the focus: another element does,
    or Chrome would not focus it. ``why`` is the cause, without the page's strings."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


async def take_focus(element: Element) -> None:
    """Focus ``element`` natively and require that it holds the focus (T-24641).

    Raises ``ElementDisconnected`` (or Chrome's own departure reply) for a node the
    page replaced or removed, which :func:`element_resolution.detached_element` names
    a departure, and :class:`NotHeldError` for a node that is there and does not hold
    the focus. A focus Chrome refuses (``Element is not focusable``) is excused when
    the node holds the focus anyway (a child of the focused editing host).
    """
    for attempt in range(FOCUS_ATTEMPTS):
        refusal: ProtocolException | None = None
        try:
            await element_focus.focus(element)
        except ProtocolException as exc:
            if detached_element(exc) is not None:
                raise
            refusal = exc
        if await element_focus.holds(element):
            return
        if refusal is not None:
            break
        if attempt + 1 < FOCUS_ATTEMPTS:
            await asyncio.sleep(_REFOCUS_S)
    if refusal is None:
        held_by = await element_focus.holder(element)
        raise NotHeldError(
            "another element holds the page's focus"
            + (f": {held_by}" if held_by else "")
        )
    if await element_focus.editable(element):
        raise NotHeldError("the caret is in another part of the editor")
    raise NotHeldError(
        f"Chrome would not focus it: {getattr(refusal, 'message', refusal)}; it may "
        "be disabled, hidden or not an element that takes the focus"
    )


class Entry:
    """One ``type_text`` / ``paste_text`` call: its field, and what it has sent so far.

    ``sent`` counts the key presses (a character, an Enter, or the one insert of
    ``paste_text``) that passed :meth:`before_key`, which is the last moment a
    failure can still be told apart from a press that was delivered. It is what
    decides, in :meth:`guard`, whether a departure may be answered by resolving the
    selector again (nothing sent) or must stop the call (anything sent).
    """

    def __init__(  # noqa: PLR0913  PERMANENT(function interface)
        self,
        tab: Tab,
        element: Element,
        selector: str,
        *,
        tool: str,
        verb: str,
        total: int,
        unit: str = "key press(es)",
    ) -> None:
        self.tab = tab
        self.element = element
        self.selector = selector
        self.tool = tool
        self.verb = verb
        self.total = total
        self.unit = unit
        self.sent = 0
        self.look: str | None = None
        #: backend ids of every element the selector matched when the call began
        self.known: set[int] = set()
        #: the new node a field replaced by the last key was read back through
        self.successor: Element | None = None
        #: the node the key watch is armed for (:meth:`watch`)
        self.watched: Element | None = None

    def replaced(self) -> ToolError:
        """The sentence for a field the page replaced or removed. Counts and the
        selector only, never the text (see the module docstring)."""
        if self.sent == 0:
            return ToolError(
                f"'{self.selector}' left the page, or the page replaced it, after "
                f"it was resolved and before anything was {self.verb}; no key or "
                "text was sent to any field. Query it again once the page settles."
            )
        return ToolError(
            f"'{self.selector}' was replaced by the page after {self.sent} of "
            f"{self.total} {self.unit} had been sent to it (each character and "
            f"each Enter is one); the other {self.total - self.sent} were not sent "
            "and nothing was sent twice. A key that is in flight when the page "
            "replaces a field goes to the element the page focuses instead, so "
            f"the last of those {self.sent} may have reached another field, and "
            "the page's current field holds only what the page carried over. "
            "Read the page back before typing again."
        )

    def unconfirmed(self) -> ToolError:
        """The sentence for a field the page replaced on the last key whose successor
        holds the focus but not exactly what was typed: counts only, never the text."""
        return ToolError(
            f"'{self.selector}' was replaced by the page after {self.sent} of "
            f"{self.total} {self.unit} had been sent to it, on the last one, and the "
            "field that replaced it holds the focus but its content could not be "
            "confirmed as the text that was sent (the page may format what is typed, "
            "or may have dropped a key). Nothing more was sent. Read the field back "
            "before typing again."
        )

    def not_held(self, why: str) -> ToolError:
        """The sentence for a field that is there and lost (or never got) the focus."""
        if self.sent == 0:
            return ToolError(
                f"'{self.selector}' did not take the page's focus ({why}), so "
                f"nothing was {self.verb}; no key or text was sent to any field."
            )
        return ToolError(
            f"'{self.selector}' no longer held the focus after {self.sent} of "
            f"{self.total} {self.unit} had been sent ({why}): number {self.sent} "
            "may have reached another element, and the field holds the "
            f"{self.sent - 1} before it. The other {self.total - self.sent} were "
            "not sent and nothing was sent twice. Read the page back before "
            "typing again."
        )

    def elsewhere(self) -> ToolError:
        """The sentence for a key whose text reached another element than the field
        while the field held the focus at every check (T-24804). Counts and the selector
        only, never the text."""
        return ToolError(
            f"after {self.sent} of {self.total} {self.unit} had been sent, the page "
            f"took number {self.sent} to another element than '{self.selector}' (it "
            "moved the focus while that key was delivered and gave it back before "
            f"the check): number {self.sent} is in another field of the page, and "
            f"the field holds the {self.sent - 1} before it. The other "
            f"{self.total - self.sent} were not sent and nothing was sent twice. "
            "Read the page back before typing again."
        )

    async def watch(self, element: Element) -> None:
        """Arm the key watch for ``element`` (once per node: the call's first field, or
        the successor it was re-run on), before anything is sent to it."""
        if self.watched is not element:
            await element_focus.arm(element)
            self.watched = element

    async def unwatch(self) -> None:
        """Dispose the watch when the call ends. A page that is gone has nothing to
        dispose, and the next call's arm replaces whatever is left."""
        element, self.watched = self.watched, None
        if element is None:
            return
        try:
            await element_focus.disarm(element)
        except (ProtocolException, ToolError) as exc:
            debug_logger.log_debug(
                "text_entry", self.tool, f"key watch not disposed: {type(exc).__name__}"
            )

    @contextlib.asynccontextmanager
    async def guard(self) -> AsyncIterator[None]:
        """Word what goes wrong inside: a departure once a key is out is
        :meth:`replaced`, never re-run; before the first key it passes through, to
        be answered by resolving again. A field that does not hold the focus is
        :meth:`not_held` either way."""
        try:
            yield
        except NotHeldError as lost:
            raise self.not_held(lost.why) from None
        except ProtocolException as exc:
            if self.sent and detached_element(exc) is not None:
                raise self.replaced() from exc
            raise

    async def focus_for_key(self, element: Element) -> None:
        """Focus ``element`` for the next key. Once a key is out, ask whether the node
        still holds the focus that key left it with, and whether that key's text
        reached it, BEFORE focusing it again: focusing first would hand the focus back
        and hide that the key's own handler had taken it."""
        if self.sent:
            await self.landed(element)
        await take_focus(element)

    async def landed(self, element: Element, *, last: bool = False) -> None:
        """Require that ``element`` holds the focus and that nothing the keys sent
        since the last read reached another element (:meth:`elsewhere`).

        After the LAST key a field that no longer holds the focus is still a success
        when the watch saw the key's text arrive in it and nowhere else: the page moved
        the focus AFTER delivering the text (the one-digit-per-box code input, which
        focuses the next box when this one is full). Before another key the same focus
        is a refusal, as the next key would go to what holds it.

        Before it is a refusal, a field the page took the focus from gets
        :data:`element_focus.RETURN_SECONDS` to have it back (T-25326: a page that blurs
        on ``input`` and focuses the field again from a timer), but ONLY when the focus
        went nowhere (the body holds it, what a plain ``blur()`` leaves). Nothing is
        sent while it waits, a focus that stays nowhere is refused after the bound as
        before, and a field that is not holding it again on the read that follows the
        wait is refused too. Refused at once, without the wait, exactly as before it
        existed: a key whose text reached another element, and a focus that sits on
        ANOTHER ELEMENT (:attr:`element_focus.Reading.elsewhere`: an input, a button,
        an editing host, an iframe). The watch is armed in the field's frame only and
        sees nothing of a page that hides its events, so a page that moves the focus
        to another element and back within the bound would otherwise get its keys."""
        lost = "another element holds the page's focus"
        reading = await element_focus.read(element)
        if not reading.held:
            if last and reading.inside and not reading.outside:
                return
            if reading.outside or reading.elsewhere:
                raise NotHeldError(lost)
            if not await element_focus.returns(element):
                raise NotHeldError(lost)
            reading = await element_focus.read(element)
            if not reading.held:
                raise NotHeldError(lost)
        if reading.outside:
            raise self.elsewhere()

    async def before_key(self, element: Element) -> None:
        """THE hook before every key (:func:`type_characters`' ``before_key``): focus
        ``element`` natively and require that it holds the focus
        (:meth:`focus_for_key`), then count the key."""
        await self.focus_for_key(element)
        self.sent += 1

    async def after_keys(self, element: Element, *, may_leave: bool = False) -> None:
        """Once more, after the keys of a step: ``element`` must still be connected and
        hold the focus, or the last key may have gone elsewhere. ``may_leave`` is for an
        Enter, which may submit and navigate the page away: a node that is gone is then
        no failure (the next step, if any, finds it gone and stops).

        A node that is gone is also no failure when the selector's CURRENT match is a
        new node that looks like the field and holds the focus
        (:meth:`find_successor`): a framework re-mount that keeps the focus, which is
        where that key's text went too (STEALTH-...-FQ). After an Enter it is also none
        when nothing that takes typed text holds the focus (:meth:`no_editor_focused`:
        the page navigated, or the submit took the form away and focused a heading, a
        link or the body). A field that left and another input, textarea or editing
        host that holds the focus is the departure, worded by :meth:`guard`.
        """
        if not self.sent:
            return
        try:
            await self.landed(element, last=True)
        except ProtocolException as exc:
            if detached_element(exc) is None:
                raise
            self.successor = await self.find_successor()
            if self.successor is None and not (
                may_leave and await self.no_editor_focused()
            ):
                raise

    async def find_successor(self) -> Element | None:
        """The element the selector names now, when it is a re-mounted field: a node
        that was not on the page when the call began, that looks like the field, and
        that holds the focus. Reads only: nothing is sent to it."""
        try:
            found = await resolve_element(
                self.tab, self.selector, timeout=REFIND_SECONDS
            )
            if (
                found
                and found.backend_node_id not in self.known
                and await element_focus.fingerprint(found) == self.look
                and await element_focus.holds(found)
            ):
                return found
        except ProtocolException:
            pass
        return None

    async def no_editor_focused(self) -> bool:
        """Whether nothing that takes typed text holds the page's focus, or the page is
        going away: what an Enter that submitted leaves behind."""
        try:
            body = await resolve_element(self.tab, "body", timeout=0)
            return body is None or await element_focus.no_editor_focused(body)
        except ProtocolException:
            return True

    async def read_back(self, element: Element, before: str, entered: str) -> str:
        """What the field holds after the keys of a step. A field the last key replaced
        is read through the successor :meth:`after_keys` accepted, and only if that
        holds exactly ``before + entered``: anything else is :meth:`unconfirmed` (a mask
        may have formatted it, a key may have been dropped), never a success."""
        try:
            return await self.read(element)
        except ProtocolException as exc:
            if detached_element(exc) is None:
                raise
            successor = self.successor or await self.find_successor()
            if successor is None:
                raise self.replaced() from exc
            after = await self.read(successor)
            if after != before + entered:
                raise self.unconfirmed() from exc
            return after

    async def read(self, element: Element) -> str:
        """What ``element`` holds, asked only of a node that is still in a document: a
        node the page removed keeps answering reads, so a read alone cannot say the
        field left."""
        await require_connected(element)
        return await entered_text(element, self.selector)

    async def clear(self, element: Element) -> None:
        """Empty ``element``, which :func:`take_focus` has just confirmed: the
        programmatic clear, or, when that throws, the keyboard one (asked again
        whether the field still holds the focus, since those are keys)."""
        try:
            await element.apply(CLEAR_JS)
        except Exception as exc:  # noqa: BLE001  PERMANENT(any failure of the programmatic clear falls back to the keyboard one)
            debug_logger.log_debug("dom_handler", self.tool, str(exc))
            await take_focus(element)
            await clear_via_keyboard(self.tab)

    async def note_matches(self) -> None:
        """Record every element the selector matches NOW, before anything is focused: a
        field the page replaces gets a new backend node id, so an element that was
        already on the page can never be mistaken for its successor."""
        ids = {self.element.backend_node_id}
        try:
            for found in await resolve_elements(self.tab, self.selector, timeout=0):
                ids.add(found.backend_node_id)
        except ProtocolException:
            pass
        self.known = ids

    async def same_field(self, element: Element, *, successor: bool) -> None:
        """Remember what the first field looks like, and refuse a successor that is not
        the field: re-resolving the selector may find an element that was already on
        the page (the next of several matches) or one that looks like something else,
        and typing into that is not recovering. A NEW node of the same tag, ``type``,
        ``name`` and ``id`` is accepted."""
        if successor and element.backend_node_id in self.known:
            raise self.replaced()
        look = await element_focus.fingerprint(element)
        if self.look is None:
            self.look = look
        elif look != self.look:
            raise self.replaced()

    async def first(
        self,
        act: Callable[[Element], Awaitable[str]],
        *,
        clear_first: bool,
    ) -> tuple[Element, str]:
        """``(element, answer)``: focus, clear and ``act`` on the element, re-run on the
        one the selector names NOW while it has left and NOTHING has been sent.

        Every attempt confirms its element holds the focus before it clears it, so
        only a field that was resolved from the caller's own selector AND passed that
        check is ever cleared or typed into. Bounded as every re-resolution is
        (:func:`element_resolution.retry_detached`); what is left after that is the
        sentence for a field that never stayed.
        """
        held = [self.element]
        await self.note_matches()

        async def attempt(budget: float) -> tuple[Element, str]:
            fresh = not held
            element = (
                await resolve_element(self.tab, self.selector, timeout=budget)
                if fresh
                else held.pop()
            )
            if not element:
                raise ToolError(
                    f"'{self.selector}' left the page and nothing matches it now, "
                    f"so nothing was {self.verb}; no key or text was sent to any "
                    "field."
                )
            async with self.guard():
                await self.same_field(element, successor=fresh)
                await take_focus(element)
                await asyncio.sleep(_SETTLE_S)
                if clear_first:
                    await self.clear(element)
                    await asyncio.sleep(_SETTLE_S)
                answer = await act(element)
            return element, answer

        try:
            return await retry_detached(
                f"enter text into {self.selector!r}",
                attempt,
                REFIND_SECONDS,
                same_element=False,  # ``same_field`` gates the successor itself
            )
        except ProtocolException as exc:
            if detached_element(exc) is None:
                raise
            raise self.replaced() from exc


async def type_lines(  # noqa: PLR0913  PERMANENT(function interface)
    tab: Tab,
    element: Element,
    selector: str,
    text: str,
    *,
    clear_first: bool,
    delay: float,
    parse_newlines: bool,
    shift_enter: bool,
) -> None:
    """Type ``text`` into ``element`` (what ``selector`` resolved to), line by line.

    The ORDER (F-873): a line's characters are verified BEFORE that line's Enter,
    never after (an Enter that submits may navigate the page away, and a read against
    the detached element would report a failure the page had in fact accepted). An
    empty line is skipped, which keeps the common ``"query\\n"`` from reading back
    across its own navigation. The FIRST step is the only one that may be re-run on a
    successor (:meth:`Entry.first`); every later one goes to the node the first went
    to, and finds it gone as a stop, never as a successor to continue into.
    """
    lines = text.split("\n") if parse_newlines else [text]
    steps: list[tuple[str, str]] = []
    for index, line in enumerate(lines):
        if line:
            steps.append(("text", line))
        if index < len(lines) - 1:
            steps.append(("enter", ""))
    entry = Entry(
        tab,
        element,
        selector,
        tool="type_text",
        verb="typed",
        total=sum(len(line) if kind == "text" else 1 for kind, line in steps),
    )

    def act_for(kind: str, line: str) -> Callable[[Element], Awaitable[str]]:
        async def act(held: Element) -> str:
            await entry.watch(held)
            if kind == "enter":
                await entry.before_key(held)
                await press_enter(tab, shift=shift_enter)
                await entry.after_keys(held, may_leave=True)
                return ""
            # focused first, so that a focus handler that rewrites the value does so
            # before the baseline and is not credited as the input
            await entry.focus_for_key(held)
            before = await entry.read(held)
            await type_characters(tab, held, line, delay, before_key=entry.before_key)
            await entry.after_keys(held)
            return before

        return act

    async def nothing(_held: Element) -> str:
        return ""

    current = element
    try:
        for index, (kind, line) in enumerate(steps or [("", "")]):
            act = act_for(kind, line) if kind else nothing
            if index == 0:
                current, before = await entry.first(act, clear_first=clear_first)
            else:
                async with entry.guard():
                    before = await act(current)
            if kind == "text":
                after = await entry.read_back(current, before, line)
                verify_received(selector, line, before, after)
            elif kind:
                await asyncio.sleep(delay)
    finally:
        await entry.unwatch()


async def paste(
    tab: Tab, element: Element, selector: str, text: str, *, clear_first: bool
) -> None:
    """Insert ``text`` into ``element`` (what ``selector`` resolved to) in one go.

    The baseline is read AFTER the clear (F-876), and an empty ``text`` is skipped:
    pasting nothing that changes nothing is not a refusal. The one insert is a key
    press as far as :meth:`Entry.before_key` is concerned.
    """
    entry = Entry(
        tab,
        element,
        selector,
        tool="paste_text",
        verb="pasted",
        total=1,
        unit="insert(s)",
    )

    async def act(held: Element) -> str:
        if not text:
            await tab.send(cdp.input_.insert_text(text))
            return ""
        await entry.watch(held)
        before = await entry.read(held)
        await entry.before_key(held)
        await tab.send(cdp.input_.insert_text(text))
        await entry.after_keys(held)
        return before

    try:
        current, before = await entry.first(act, clear_first=clear_first)
        if text:
            after = await entry.read_back(current, before, text)
            verify_received(selector, text, before, after)
    finally:
        await entry.unwatch()
