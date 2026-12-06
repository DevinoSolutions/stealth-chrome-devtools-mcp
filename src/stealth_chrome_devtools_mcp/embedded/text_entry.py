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
and the last key by one more check after it (:meth:`Entry.after_keys`): at most ONE
key's text can reach another element in a call, and then the call stops and says so;
it never answers ``True`` for a key that may have gone elsewhere.

Only while NOTHING has been sent is a departure answered by resolving the caller's own
selector again (nothing is typed yet, so a retry cannot duplicate anything); the
focus, the clear and the baseline are then done on the successor, and only on a
successor that passed the check AND looks like the field it replaces
(:func:`element_focus.fingerprint`: tag, ``type``, ``name``, ``id``): the selector may
now match a DIFFERENT element, and typing into that is not recovering. Once any key
is out the field is never swapped for
its successor: the call stops and says how many keys went where. A page that replaces
its field on every key therefore fails on its second key, with that sentence, instead
of typing wherever its focus happens to be.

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
    read_current,
    require_connected,
    resolve_element,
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
        "the page did not accept the input. The control may be read-only or "
        "disabled, a non-text input type (range and color take neither typed "
        "characters nor an insert), or governed by a script that cancels the "
        "input."
    )


#: How long a focus handler gets to run before the field is cleared and read (the
#: pause ``type_text`` and ``paste_text`` always had after the focus and the clear).
_SETTLE_S = 0.1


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
    refusal: ProtocolException | None = None
    try:
        await element_focus.focus(element)
    except ProtocolException as exc:
        if detached_element(exc) is not None:
            raise
        refusal = exc
    if await element_focus.holds(element):
        return
    if refusal is None:
        raise NotHeldError("another element holds the page's focus")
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
        still holds the focus that key left it with BEFORE focusing it again: focusing
        first would hand the focus back and hide that the key's own handler took it."""
        if self.sent and not await element_focus.holds(element):
            raise NotHeldError("another element holds the page's focus")
        await take_focus(element)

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

        A node that is gone is also no failure when the selector's CURRENT match looks
        like it and holds the focus (:meth:`successor_holds`): a framework re-mount
        that keeps the focus, which is where that key's text went too
        (STEALTH-...-FQ). Anything else is the departure, worded by :meth:`guard`.
        """
        if not self.sent:
            return
        try:
            held = await element_focus.holds(element)
        except ProtocolException as exc:
            if detached_element(exc) is None:
                raise
            if may_leave or await self.successor_holds():
                return
            raise
        if not held:
            raise NotHeldError("another element holds the page's focus")

    async def successor_holds(self) -> bool:
        """Whether the selector now names an element that looks like the field and holds
        the focus. Reads only: nothing is sent to it, and it is not typed into."""
        try:
            successor = await resolve_element(
                self.tab, self.selector, timeout=REFIND_SECONDS
            )
            return bool(
                successor
                and await element_focus.fingerprint(successor) == self.look
                and await element_focus.holds(successor)
            )
        except ProtocolException:
            return False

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

    async def same_field(self, element: Element) -> None:
        """Remember what the first field looks like, and refuse a successor that looks
        like something else: re-resolving the selector may find a different element
        (the next of several matches), and that is not the field that was meant. A
        successor of the same tag, ``type``, ``name`` and ``id`` is accepted."""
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

        async def attempt(budget: float) -> tuple[Element, str]:
            element = (
                held.pop()
                if held
                else await resolve_element(self.tab, self.selector, timeout=budget)
            )
            if not element:
                raise ToolError(
                    f"'{self.selector}' left the page and nothing matches it now, "
                    f"so nothing was {self.verb}; no key or text was sent to any "
                    "field."
                )
            async with self.guard():
                await self.same_field(element)
                await take_focus(element)
                await asyncio.sleep(_SETTLE_S)
                if clear_first:
                    await self.clear(element)
                    await asyncio.sleep(_SETTLE_S)
                answer = await act(element)
            return element, answer

        try:
            return await retry_detached(
                f"enter text into {self.selector!r}", attempt, REFIND_SECONDS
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
    for index, (kind, line) in enumerate(steps or [("", "")]):
        act = act_for(kind, line) if kind else nothing
        if index == 0:
            current, before = await entry.first(act, clear_first=clear_first)
        else:
            async with entry.guard():
                before = await act(current)
        if kind == "text":
            _, after = await read_current(tab, current, selector, entry.read)
            verify_received(selector, line, before, after)
        elif kind:
            await asyncio.sleep(delay)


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
        before = await entry.read(held)
        await entry.before_key(held)
        await tab.send(cdp.input_.insert_text(text))
        await entry.after_keys(held)
        return before

    current, before = await entry.first(act, clear_first=clear_first)
    if text:
        _, after = await read_current(tab, current, selector, entry.read)
        verify_received(selector, text, before, after)
