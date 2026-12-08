"""Fake element-level doubles: target listing, text field, click target, select, file input.

Split out of :mod:`fakes` (T-5431); that module re-exports every name here, so
tests keep writing ``from fakes import ...``.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import nodriver.cdp.dom as cdp_dom
import nodriver.cdp.target as cdp_target
from nodriver.core.connection import ProtocolException

from fakes_consts import _UNSET

FOREIGN = "stealth.read:foreign"

# ---------------------------------------------------------------------------
# Fake target-listing seam (nodriver ``Browser.tabs`` entries)
# ---------------------------------------------------------------------------


def fake_target(
    target_id: str = "T1",
    url: str = "https://fake.test/page",
    title: str = "Fake Page",
    type_: str = "page",
) -> SimpleNamespace:
    """A nodriver ``cdp.target.TargetInfo`` double.

    This is the metadata ``list_tabs`` reads off every entry of ``Browser.tabs``,
    and the metadata ``Browser.update_targets()`` refreshes in place.

    ``target_id`` is a real :class:`nodriver.cdp.target.TargetID` (a ``str``
    subclass), not a bare ``str``: every by-id CDP command serialises it with
    ``target_id.to_json()`` (``cdp/target.py:258``), so a bare ``str`` here would
    make the F-775 by-id pins pass against a fake that could not exist.
    """
    return SimpleNamespace(
        target_id=cdp_target.TargetID(target_id), url=url, title=title, type_=type_
    )


def fake_element(node_id: int = 1, **attrs: Any) -> SimpleNamespace:
    """A nodriver element double carrying a REAL ``cdp.dom.NodeId``.

    The exact twin of :func:`fake_target`'s reasoning, one level down. ``NodeId``
    is an ``int`` subclass whose only addition is ``to_json()``, and every by-node
    CDP command serialises with ``node_id.to_json()`` (``cdp/css.py:1814``), so a
    bare ``int`` here is an element that could not exist: production's
    ``_resolve_node_id`` returns ``element.node.node_id``, always a real
    ``NodeId``.

    ``NodeId(n) == n``, so assertions comparing against a plain int still hold.
    """
    return SimpleNamespace(node_id=cdp_dom.NodeId(node_id), **attrs)


class PageThrew(Exception):  # noqa: N818  PERMANENT(a page-side throw, not an error of the test)
    """What a page script throws: ``value`` is the thrown JavaScript value.

    Raised by a double's ``apply``; ``_ApplyTab`` answers it the way Chrome does,
    a ``result`` holding the thrown value AND ``exceptionDetails`` (a thrown
    ``true`` arrives as an ordinary ``true`` unless ``exceptionDetails`` is read).
    ``error=True`` is a thrown Error object (``subtype: error``, no value).
    """

    def __init__(self, value: Any = None, *, error: bool = False) -> None:
        super().__init__(repr(value))
        self.value = value
        self.error = error


def _frame(frame_id: str) -> dict[str, Any]:
    return {
        "id": frame_id,
        "loaderId": "L",
        "url": "x",
        "domainAndRegistry": "",
        "securityOrigin": "x",
        "mimeType": "text/html",
        "secureContextType": "Secure",
        "crossOriginIsolatedContextType": "NotIsolated",
        "gatedAPIFeatures": [],
    }


def _unwrapped(script: str) -> str:
    """The script the product wrapped for the isolated world, without the wrapper.

    The wrapper is ``(elem) => { <native> ; if (<foreign>) return FOREIGN;
    return (<SCRIPT>)(elem); }``; a script sent without it is a defect of the
    product (it would run unguarded in a frame it was not asked about), so it
    fails here.
    """
    marker = f'return "{FOREIGN}";\n    return ('
    if marker not in script:
        raise AssertionError("a script was sent without the page_natives wrapper")
    inner = script.split(marker, 1)[1]
    return inner[: inner.rindex(")(elem);")]


class _ApplyTab:
    """The CDP commands ``page_natives.run`` sends, answered by the owner's ``apply``.

    The commands are the LIBRARY's own generators (``cdp.page.get_frame_tree``,
    ``create_isolated_world``, ``cdp.dom.resolve_node``,
    ``cdp.runtime.call_function_on``, ``release_object_group``): the request is
    read off them, the reply is fed back through them, and the value they return
    is what the product unpacks. Only the page behind ``Runtime.callFunctionOn``
    is the double's. What the double adds to the owner is the log of what was
    sent: ``read_gestures`` (the ``userGesture`` of each call), ``cdp_methods``
    (every command, in order), ``open_groups`` (object groups resolved and not
    yet released), ``worlds`` and ``resolved_contexts``.
    """

    def __init__(self, owner: Any) -> None:
        self._owner = owner

    def _reply(self, request: dict[str, Any]) -> dict[str, Any]:
        owner, params = self._owner, request.get("params", {})
        frames = owner.frame_ids
        method = request["method"]
        if method == "Page.getFrameTree":
            return {
                "frameTree": {
                    "frame": _frame(frames[0]),
                    "childFrames": [
                        {"frame": _frame(f), "childFrames": []} for f in frames[1:]
                    ],
                }
            }
        if method == "Page.createIsolatedWorld":
            owner.worlds.append((params["frameId"], params["worldName"]))
            if params["frameId"] in owner.gone_frames:
                raise ProtocolException(
                    {"message": "No frame for given id found", "code": -32000}
                )
            return {"executionContextId": 100 + frames.index(params["frameId"])}
        if method == "DOM.resolveNode":
            context = params.get("executionContextId")
            owner.resolved_contexts.append(context)
            if owner.resolve_error is not None:
                raise owner.resolve_error
            if context != 100 + owner.frame_index:
                # A world that is not the node's frame's: what Chrome measured
                # answers for a node of an in-process frame it cannot reach.
                if owner.other_worlds == "null":
                    return {"object": {"type": "object", "subtype": "null"}}
                if owner.other_worlds == "not-belong":
                    raise ProtocolException(
                        {
                            "message": "Node with given id does not belong "
                            "to the document",
                            "code": -32000,
                        }
                    )
            owner.open_groups.append(params.get("objectGroup"))
            return {"object": {"type": "object", "objectId": "fake"}}
        if method == "DOM.focus":
            owner.dom_focus()
            return {}
        if method == "Runtime.releaseObjectGroup":
            if owner.release_error is not None:
                raise owner.release_error
            if params["objectGroup"] in owner.open_groups:
                owner.open_groups.remove(params["objectGroup"])
            return {}
        raise AssertionError(f"unexpected command {method}")

    async def _call(self, request: dict[str, Any]) -> dict[str, Any]:
        owner, params = self._owner, request.get("params", {})
        owner.read_gestures.append(params.get("userGesture"))
        if params.get("objectId") is None and params.get("executionContextId"):
            # A script that needs no node (``page_natives.run_in_world``): sent
            # to the world, answered by the page, with no wrapper around it.
            answer = await owner.apply(params["functionDeclaration"])
            return {
                "result": {"type": "undefined"}
                if answer is None
                else {"type": "object", "value": answer}
            }
        if params.get("objectId") is None:
            # What Chrome answers a call that names no object: only a defect of
            # the product sends one.
            raise ProtocolException(
                {
                    "message": "Either objectId or executionContextId or "
                    "uniqueContextId must be specified",
                    "code": -32602,
                }
            )
        # The context this call runs in is the last ``DOM.resolveNode``'s.
        if owner.resolved_contexts[-1] != 100 + owner.frame_index:
            return {"result": {"type": "string", "value": FOREIGN}}
        try:
            answer = await owner.apply(_unwrapped(params["functionDeclaration"]))
        except PageThrew as threw:
            result: dict[str, Any] = (
                {"type": "object", "subtype": "error", "className": "Error"}
                if threw.error
                else {"type": "boolean", "value": threw.value}
            )
            return {
                "result": result,
                "exceptionDetails": {
                    "exceptionId": 1,
                    "text": "Uncaught",
                    "lineNumber": 0,
                    "columnNumber": 0,
                    "exception": result,
                },
            }
        return {
            "result": {"type": "undefined"}
            if answer is None
            else {"type": "object", "value": answer}
        }

    async def send(self, command: Any) -> Any:
        request = next(command)
        self._owner.cdp_methods.append(request["method"])
        if request["method"] == "Runtime.callFunctionOn":
            reply = await self._call(request)
        elif request["method"] == "Runtime.releaseObjectGroup" and (
            self._owner.release_hangs
        ):
            await asyncio.Event().wait()  # a page blocked behind a dialog
            reply = {}
        else:
            reply = self._reply(request)
        try:
            command.send(reply)
        except StopIteration as done:
            return done.value
        raise AssertionError("the command did not finish")


class AppliesOverCdp:
    """A fake element that is reachable the way a real ``Element`` is for a read.

    ``page_natives.run`` sends a script as ``element.tab.send(...)``. Mixed into
    a double whose ``apply(js_function)`` is its page, this gives it the ``tab``
    and ``backend_node_id`` that path needs, and answers through ``apply``.
    ``frame_ids`` are the page's frames (the main one first) and ``frame_index``
    the one the node's document belongs to: a script resolved in another frame's
    world answers ``FOREIGN``, as the real wrapper does.
    """

    backend_node_id = cdp_dom.BackendNodeId(1)
    frame_ids: tuple[str, ...] = ("MAIN",)
    frame_index = 0
    #: What ``Runtime.releaseObjectGroup`` raises (a connection that is gone).
    release_error: BaseException | None = None
    #: A release that never answers (the page is blocked behind a dialog).
    release_hangs = False
    #: What ``DOM.resolveNode`` answers in a world that is not the node's frame's:
    #: ``"object"`` (a same-origin frame shares the world; the script tells),
    #: ``"null"`` (an object with no ``objectId``: a frame of another origin, a
    #: ``data:`` frame) or ``"not-belong"`` (Chrome's "does not belong" reply).
    other_worlds = "object"
    #: What ``DOM.resolveNode`` raises, whatever the world (Chrome's node-gone).
    resolve_error: BaseException | None = None
    #: Frames the page lists but ``Page.createIsolatedWorld`` no longer knows.
    gone_frames: frozenset[str] = frozenset()

    #: The page having REMOVED the node while a reference to it lives on: every
    #: read of it still succeeds, and the connectivity read answers ``no``.
    disconnected = False

    def _connectivity_state(self, js_function: str) -> str | None:
        """The token the script's connectivity fragment evaluates to, if it has one.

        ``None`` when the script does not carry the shipped fragment, so it
        has no ``connectivity`` to call. The state itself is the page's: ``no``
        for a node in no document and ``yes`` for one in a document.
        """
        if _CONNECTIVITY_SHAPE not in _squash(js_function):
            return None
        return CONNECTED_NO if self.disconnected else CONNECTED_YES

    def _connectivity_answer(self, js_function: str) -> Any:
        """What a script that only asks connectivity returns.

        The token, and only for a script that RETURNS the fragment's answer.
        Anything else -- a script that computes it and returns something of its
        own, one without the fragment -- answers nothing (``None``).
        """
        state = self._connectivity_state(js_function)
        if state is None or "returnconnectivity(elem);" not in _squash(js_function):
            return None
        return state

    def dom_focus(self) -> None:
        """``DOM.focus``: only a double of a control that can take the focus answers."""
        raise AssertionError("unexpected command DOM.focus")

    @property
    def tab(self) -> _ApplyTab:
        # ONE tab per node, as a real ``Element`` has: what a read remembers about
        # the page (the frame that answered) lives on it.
        return self.__dict__.setdefault("_apply_tab", _ApplyTab(self))

    def _log(self, name: str) -> list[Any]:
        return self.__dict__.setdefault(f"_log_{name}", [])

    @property
    def read_gestures(self) -> list[Any]:
        return self._log("gestures")

    @property
    def cdp_methods(self) -> list[str]:
        return self._log("methods")

    @property
    def open_groups(self) -> list[Any]:
        return self._log("groups")

    @property
    def worlds(self) -> list[Any]:
        return self._log("worlds")

    @property
    def resolved_contexts(self) -> list[Any]:
        return self._log("contexts")


_NODE_IDS = itertools.count(100)


class FakeTextField(AppliesOverCdp):
    """A nodriver ``Element`` double for a text control, PAGE-BACKED (F-873).

    Models the one thing the typing path depends on and nothing else: a CDP key
    event carrying ``text`` inserts that text at the caret — **only if the
    control accepts typed characters**. ``accepts=False`` is the whole of
    F-873's "reported success, typed nothing" class: a ``readonly`` input, a
    ``range``/``date``/``color`` control, or a page whose script cancels the
    key. In every one of them Chrome DELIVERS the events and the value never
    moves (measured on Chrome 152 — see the finding's §2 matrix), which is why
    a double that simply appended whatever it was sent could not express the
    defect at all.

    ``"\\r"``/``"\\n"`` are deliberately NOT inserted into a single-line
    control: a literal newline character is dropped by Chrome (measured), so
    the ONLY thing that can produce a newline or a submit is a real Enter key
    press, which is what the Enter pins assert against ``FakeTab.cdp_frames``.

    ``content_editable=True`` is the OTHER control shape the typing path has to
    hold: such an element has no ``.value`` at all (measured — it is
    ``undefined``), it carries its text in ``textContent``, and it takes an
    Enter as a newline where a single-line ``<input>`` drops it. The double
    reports itself as ``editable`` in the read-back so the surrounding contract
    is pinnable here; whether the JS picks the right property is the page's to
    evaluate and its witness is a real Chrome
    (``tests/test_e2e_hard_dom.py::test_contenteditable_and_multiselect``).

    The read-back answer is COMPUTED from this object's own state, never
    supplied by the test, so no fixture here can quietly encode the bug.

    **Where the keys go (T-24641).** ``focused`` is whether this node is the page's
    focused element: ``DOM.focus`` (the product's own command, answered by
    :meth:`dom_focus`) sets it, and the held-focus read answers from it. A node the
    page REPLACED (``disconnected``, from :class:`AppliesOverCdp`) keeps answering
    every read, answers the connectivity read ``no`` and the focus read ``gone``,
    takes no focus and hears no key; ``focusable=False`` is Chrome's "Element is not
    focusable". The tab routes a key to the field its latest resolution handed out
    when that field is ``focused``.
    """

    def __init__(
        self,
        value: str = "",
        accepts: bool = True,
        content_editable: bool = False,
        multiline: bool = False,
    ) -> None:
        self.value = value
        self.accepts = accepts
        self.content_editable = content_editable
        self.multiline = multiline
        self.focused = False
        self.focusable = True
        #: the key watch's counts of events at another element / at this one
        self.outside = 0
        self.inside = 0
        #: whether ANOTHER ELEMENT holds the focus, not the body (T-25326)
        self.elsewhere = False
        #: a node of its own, as a real one is: a successor is a NEW backend id
        self.backend_node_id = cdp_dom.BackendNodeId(next(_NODE_IDS))
        #: what the idle read answers (nothing in particular holds the focus)
        self.page_idle = False
        #: what ``element_focus.fingerprint`` answers (tag, type, name, id)
        self.look = "INPUTtexttb"
        self.apply_calls: list[str] = []

    async def focus(self) -> None:
        """``Element.focus``: ``node.focus()`` in the PAGE's world."""
        if not self.disconnected:
            self.focused = True

    def dom_focus(self) -> None:
        """``DOM.focus``: the browser's own command, which no script can replace."""
        if self.disconnected or not self.focusable:
            raise ProtocolException(
                {"message": "Element is not focusable", "code": -32000}
            )
        self.focused = True

    async def apply(self, js_function: str, *args: Any, **kwargs: Any) -> Any:
        """``Element.apply`` — ``Runtime.callFunctionOn(returnByValue=True)``.

        Answers the three functions the typing path sends: the focus call, the
        programmatic clear, and the read-back (whose answer is a JSON STRING,
        which is what ``return_by_value`` really hands back).
        """
        self.apply_calls.append(js_function)
        connectivity = self._connectivity_answer(js_function)
        if connectivity is not None:
            return connectivity
        if "const editors" in js_function:
            return self.page_idle
        if "'activeElement'" in js_function:
            return "gone" if self.disconnected else self.watch_reading(js_function)
        if "heard.forEach" in js_function and "addEventListener" in js_function:
            return True  # element_focus.ARM_JS: the key watch is armed
        if "watch.dispose()" in js_function:
            return True  # element_focus.DISARM_JS
        if "'isContentEditable'" in js_function:
            return self.content_editable
        if "getAttribute" in js_function:
            return self.look
        if "focus()" in js_function:
            self.focused = True
            return None
        if "elem.value = ''" in js_function:
            self.value = ""
            return None
        if "JSON.stringify" in js_function:
            return json.dumps({"editable": self.content_editable, "text": self.value})
        return None

    def watch_reading(self, js_function: str) -> dict[str, Any]:
        """What the held-focus read answers (``element_focus.ASK_JS``): whether this
        node holds the focus, and the key watch's counts of trusted input events that
        reached another element (``outside``) and this one (``inside``) since the last
        read that cleared them (T-24804). Both are set by a test; none by default."""
        reading = {
            "held": self.focused,
            "outside": self.outside,
            "inside": self.inside,
            "whole": bool(self.inside),
            "elsewhere": self.elsewhere and not self.focused,
        }
        if "if (true && watch" in js_function:  # the draining form of the read
            self.outside = self.inside = 0
        return reading

    def receive(self, params: dict[str, Any]) -> None:
        """Insert one key event's ``text``, the way the renderer would."""
        text = params.get("text")
        if not text or params.get("type") == "keyUp":
            return
        self.insert(text)

    def insert(self, text: str) -> None:
        """Commit *text* at the caret — the ONE place this double changes value.

        Both entry seams land here: a key event carrying ``text``
        (``Input.dispatchKeyEvent``) and ``paste_text``'s single
        ``Input.insertText`` (F-876). One home, because the whole point of the
        double is that a control which refuses one refuses the other, which is
        what the F-876 matrix measured on Chrome 152.
        """
        if not text or not self.accepts or self.disconnected:
            return
        if text in ("\r", "\n") and not (self.multiline or self.content_editable):
            return
        self.value += "\n" if text == "\r" else text


class FakeClickTarget(AppliesOverCdp):
    """A nodriver ``Element`` double for a CLICK target, PAGE-BACKED (F-876).

    ``FakeTextField``'s sibling, one interaction over. It models the two things
    the click path depends on and nothing else:

    * **where the click goes** — ``Element.mouse_click`` clicks
      ``Position(quads[0]).center``, i.e. the centre of the element's FIRST box.
      This double is given that box (``rect``) and computes the point from it,
      so no test can state a point the geometry does not produce. An element
      with ``rendered=False`` has no box at all (``display:none``): nodriver's
      ``get_position`` raises there and the product falls back to the synthetic
      ``Element.click``, which is what ``mouse_click_error`` expresses.
    * **what is under that point** — ``document.elementFromPoint``. Measured on
      Chrome 152 (F-876 §2c): it names an overlay for a covered target, ``BODY``
      for a ``pointer-events:none`` / zero-size / ``visibility:hidden`` target,
      and the target itself for a ``disabled`` one (whose click Chrome still
      suppresses — which is why ``disabled`` is a separate fact and not a
      hit-test outcome).

    ``disabled`` here is what ``:disabled`` MATCHES, not the ``elem.disabled``
    IDL attribute: a ``<button>`` inside a ``<fieldset disabled>`` reports
    ``elem.disabled === false``, matches ``:disabled``, hit-tests to itself and
    receives nothing (measured). The double carries the one that decides the
    answer, so a test can express that shape without a real fieldset.

    The aim answer is a JSON **string** COMPUTED from this object's own state —
    never supplied by a test — for the same reason ``FakeTextField``'s read-back
    is: a fixture that hands over the answer can quietly encode the bug.

    ``text`` exists only so a pin can assert it never reaches the record: an
    overlay is frequently a consent banner or a modal and its words are the
    page's, not the tool's to echo.

    ``detached`` is the element having LEFT the document (T-10034): every call
    that addresses it starts with ``DOM.resolveNode``, and Chrome answers that
    with the error :func:`left_the_document` builds, so ``apply`` and ``click``
    raise it. ``detach_on`` names the dispatch kind whose DELIVERY removes it —
    a page that re-renders on hover or on mousedown — so a pin states when the
    page acted and the error follows from it, never a raise supplied by hand.

    ``disconnected`` is the OTHER way an element leaves (T-10034, measured on a
    container whose ``innerHTML`` is replaced every 25 ms): the page removed it
    but still references it, so ``DOM.resolveNode`` keeps answering and every
    read SUCCEEDS, about a node in no document. The aim read answers
    ``isConnected`` false with no client rects, ``DOM.getContentQuads`` fails
    with Chrome's quad error (the same one a ``display:none`` node gets),
    ``el.click()`` runs and nothing in the page hears it, and no input at any
    point lands inside it.

    ``removed_before_click`` is the page removing the node in the window right
    before a synthetic click EXECUTES, after every read the product made
    (Codex review HIGH on T-10034). nodriver's ``Element.click`` then runs its
    unguarded ``el.click()`` on the removed node (``click`` is recorded and no
    listener hears it); the product's one synthetic sender,
    ``click_target.SYNTHETIC_JS``, checks ``isConnected`` in the same page-side
    task and answers its "detached" value.
    ``synthetic_error`` is that call's transport failing before any answer.
    ``click_throws`` is a page whose ``click()`` calls the native one and then
    throws that value (Codex re-review HIGH): the click RAN. ``synthetic_answer``
    replaces the script's answer outright (a value that is not one of its own).
    ``calls`` records ``"synthetic"`` for every synthetic ATTEMPT, by either
    sender and including one on a node that no longer resolves, and ``"click"``
    for every activation the page took.

    The synthetic answer is READ OFF THE SCRIPT the product sent, never assumed
    (:func:`_synthetic_answers`), and a thrown value the script does not catch
    is returned as the plain value: that is what V8 puts in
    ``callFunctionOn``'s ``result`` and what ``Element.apply`` hands back, with
    ``exceptionDetails`` dropped.

    ``form_controls`` names the controls of a ``<form>`` target (Codex round
    5). A form is ``[LegacyOverrideBuiltIns]``: a script that reads
    ``elem.<name>`` for one of them gets the CONTROL -- a truthy object, which
    ``JSON.stringify`` writes as ``{}``, and which throws ``TypeError`` when
    called (a thrown Error reaches ``Element.apply``'s caller as ``None``) --
    while a script that reads through the native prototype accessor
    gets the real member. Which one the product's script does is read off the
    script text, never assumed.

    ``throws`` is a page script that THROWS (a ``PageThrew``): the double answers
    it the way Chrome does, a ``result`` holding the thrown value together with
    ``exceptionDetails``, and ``page_natives.run`` raises it whatever the value
    is (a thrown ``true`` or ``false`` is a perfectly good-looking ``result``).
    ``frame_ids`` / ``frame_index`` (``AppliesOverCdp``) put the node in an iframe.

    The listing surface (T-10284) -- ``update``, ``tag_name``, ``text_all``,
    ``attrs``, ``children`` -- is what ``query_elements`` and
    ``get_element_state`` read off an element they hold. ``update`` is nodriver's
    ``DOM.getDocument`` + ``DOM.resolveNode`` by backend node id: it raises for a
    ``detached`` element (Chrome dropped it from its node table) and SUCCEEDS for
    a ``disconnected`` one, the page's removed-but-referenced node, which is the
    whole of T-10284. A script's connectivity and visibility answers are
    COMPUTED from ``disconnected``, ``throws`` and the script text
    (:meth:`_connectivity_state`, :meth:`_visible`); a ``disconnected`` node has
    no box and an EMPTY computed style, so a visibility script that does not
    ask for connectivity first reads it as visible, exactly as real Chrome
    does.
    """

    def __init__(  # noqa: PLR0913  PERMANENT(one field per measured DOM fact)
        self,
        tag: str = "button",
        element_id: str = "target",
        classes: tuple[str, ...] = (),
        rect: tuple[float, float, float, float] = (10.0, 20.0, 40.0, 20.0),
        hit: tuple[str, str, tuple[str, ...]] | None = None,
        disabled: bool = False,
        pointer_events: str = "auto",
        visibility: str = "visible",
        rendered: bool = True,
        text: str = "SECRET-BUTTON-LABEL",
        mouse_click_error: Exception | None = None,
        aim_answer: Any = _UNSET,
        viewport: tuple[float, float] = (1280.0, 720.0),
        input_scale: float = 1.0,
        frame_offset: tuple[float, float] = (0.0, 0.0),
        navigates_on_press: bool = False,
        swallows_press: bool = False,
        hit_disabled: bool = False,
        fail_on: dict[str, tuple[BaseException, bool]] | None = None,
        read_error: BaseException | None = None,
        detached: bool = False,
        detach_on: str | None = None,
        disconnected: bool = False,
        removed_before_click: bool = False,
        synthetic_error: BaseException | None = None,
        click_throws: Any = _UNSET,
        synthetic_answer: Any = _UNSET,
        form_controls: tuple[str, ...] = (),
        throws: PageThrew | None = None,
    ) -> None:
        self.throws = throws
        self.form_controls = tuple(form_controls)
        self.click_throws = click_throws
        self.synthetic_answer = synthetic_answer
        self.detached = detached
        self.disconnected = disconnected
        self.removed_before_click = removed_before_click
        self.synthetic_error = synthetic_error
        self.detach_on = detach_on
        self.viewport = viewport
        self.input_scale = input_scale
        self.frame_offset = frame_offset
        self.navigates_on_press = navigates_on_press
        self.swallows_press = swallows_press
        self.pressed = False
        # ``held`` is the one fact a stuck button is: the page was pressed and
        # never released. ``fail_on`` maps a dispatch kind to (error, delivered):
        # the command raises ONCE, and ``delivered`` says whether the page got
        # the event before the reply was lost (a 5 s timeout does not prove it
        # did not).
        self.held = False
        self.hit_disabled = hit_disabled
        self.fail_on = dict(fail_on or {})
        self.read_error = read_error
        self.armed: list[str] | None = None
        self.observed: list[dict[str, Any]] = []
        self.landings: list[tuple[str, float, float, bool]] = []
        self.tag = tag
        self.element_id = element_id
        self.classes = tuple(classes)
        self.rect = rect
        self.hit = hit
        self.disabled = disabled
        self.pointer_events = pointer_events
        self.visibility = visibility
        self.rendered = rendered
        self.text = text
        self.mouse_click_error = mouse_click_error
        self._aim_answer = aim_answer
        self.calls: list[str] = []
        self.apply_calls: list[str] = []

    # -- the shape vocabulary, the only thing said about any element ---------
    def _self_shape(self) -> dict[str, Any]:
        return {"tag": self.tag, "id": self.element_id, "classes": list(self.classes)}

    def _in_viewport(self, x: float, y: float) -> bool:
        """``document.elementFromPoint`` answers ``null`` outside the viewport.

        Measured (F-876 §2c): an ``absolute; left:-500px`` button keeps a real
        33.5 x 21 box at a NEGATIVE point, ``scroll_into_view`` does not bring it
        back, and the hit-test there is ``null`` — a different fact from "another
        element was on top", which is why the double derives it from the geometry
        rather than letting a test assert it directly.
        """
        width, height = self.viewport
        return 0 <= x <= width and 0 <= y <= height

    def _shadowed(self, js_function: str, member: str) -> bool:
        """Whether *js_function* reads *member* in a way a named control shadows."""
        return member in self.form_controls and f"elem.{member}" in js_function

    def _aim(self, js_function: str) -> Any:
        squashed = _squash(js_function)
        state = (
            self._connectivity_state(js_function)
            if "conststate=connectivity(elem);" in squashed
            else None
        )
        if state == CONNECTED_YES and self._shadowed(js_function, "getClientRects"):
            # ``elem.getClientRects()`` calls the control: TypeError, uncaught.
            # A thrown Error OBJECT reaches the caller as ``None`` (measured on
            # real Chrome: "the page answered with NoneType"); a thrown
            # primitive arrives as itself.
            return None
        # ``AIM_JS`` reads no client rects off a node that is not connected: it
        # has none, or the read that would say so did not succeed.
        boxed = self.rendered and state == CONNECTED_YES
        left, top, width, height = self.rect if boxed else (0.0, 0.0, 0.0, 0.0)
        point = {"x": left + width / 2, "y": top + height / 2} if boxed else None
        visible_point = point is not None and self._in_viewport(point["x"], point["y"])
        if not visible_point:
            hit: dict[str, Any] | None = None
        elif self.hit is None:
            hit = self._self_shape()
        else:
            tag, element_id, classes = self.hit
            hit = {"tag": tag, "id": element_id, "classes": list(classes)}
        # The ``connected`` field exists only where the script reports its state.
        reported = {"connected": state} if "connected:state," in squashed else {}
        return json.dumps(
            {
                **reported,
                "rendered": boxed,
                "rect": {
                    "left": left,
                    "top": top,
                    "width": width,
                    "height": height,
                },
                "point": point,
                "target": self._self_shape(),
                "hit": hit,
                "hit_is_target": visible_point and self.hit is None,
                "disabled": self.disabled,
                "under_disabled": self.hit_disabled,
                "pointer_events": self.pointer_events,
                "visibility": self.visibility,
            }
        )

    # -- the nodriver Element surface the listing / state reads touch ----------
    @property
    def tag_name(self) -> str:
        return self.tag

    @property
    def text_all(self) -> str:
        return self.text

    @property
    def attrs(self) -> dict[str, str]:
        return {"id": self.element_id} if self.element_id else {}

    @property
    def children(self) -> list[Any]:
        return []

    async def update(self) -> FakeClickTarget:
        """nodriver's ``Element.update``: ``getDocument`` + ``resolveNode``.

        Chrome answers ``resolveNode`` for any node it still holds, and it holds
        a removed node the page still references -- so ``disconnected`` does NOT
        raise here. Only a ``detached`` one has left Chrome's table.
        """
        if self.detached:
            raise left_the_document()
        return self

    def _visible(self, js_function: str) -> Any:
        """``getComputedStyle``'s ``display/visibility/opacity`` test, as Chrome runs it.

        A removed node has an EMPTY computed style, so all three tests pass and
        the style alone says "visible" (T-10284). Whether the script gates on
        connectivity first -- and on which token -- is read off its text; a
        gate that is not satisfied by the ``yes`` token returns the token it
        read (``return state``), which ``dom_handler.node_is_visible`` reads.
        """
        asked = js_function.split("getComputedStyle", maxsplit=1)[0]
        gate = re.search(
            r"const state = connectivity\(elem\);\s*"
            r'if \(state !== "([^"]+)"\) return state;',
            asked,
        )
        if gate:
            state = self._connectivity_state(asked)
            if state != gate.group(1):
                return state
        if self.disconnected:
            return True
        return self.rendered and self.visibility != "hidden"

    async def scroll_into_view(self) -> None:
        self.calls.append("scroll_into_view")

    async def mouse_click(self) -> None:
        """nodriver 0.50's ``Element.mouse_click``: ``get_position``, then a press
        AND a release at the box centre, in CSS pixels, straight into
        ``Input.dispatchMouseEvent`` — with no idea what scale the page's
        emulation applies to it — then ``Tab.flash_point``.

        The product no longer calls it (T-10034: it sends that press and release
        itself, so it can tell whether input went out); it stays modelled so a
        pin can show what calling it did.
        """
        x, y = (await self.get_position()).center
        self.receive_mouse({"type": "mousePressed", "x": x, "y": y})
        self.receive_mouse({"type": "mouseReleased", "x": x, "y": y})

    def _quad_centre(self) -> tuple[float, float]:
        """``DOM.getContentQuads``' first-box centre: TOP-LEVEL viewport px, so
        inside a frame it is the frame-relative box shifted by the frame's origin
        (``getClientRects`` stays frame-relative)."""
        left, top, width, height = self.rect
        return (
            left + width / 2 + self.frame_offset[0],
            top + height / 2 + self.frame_offset[1],
        )

    async def get_position(self) -> Any:
        """``DOM.getContentQuads``: nodriver raises for a node with no box."""
        from types import SimpleNamespace

        if self.detached:
            raise left_the_document()
        if self.disconnected:
            raise ProtocolException(
                {"message": "Could not compute content quads.", "code": -32000}
            )
        if not self.rendered:
            raise self.mouse_click_error or RuntimeError("could not find position")
        left, top, width, height = self.rect
        return SimpleNamespace(
            center=self._quad_centre(), x=left, y=top, width=width, height=height
        )

    def receive_mouse(self, params: dict[str, Any]) -> None:
        """Route one dispatch, then raise the failure armed for its kind (once)."""
        kind = params["type"]
        failure = self.fail_on.pop(kind, None)
        if failure is not None and not failure[1]:
            raise failure[0]
        self._deliver(params)
        if failure is not None:
            raise failure[0]

    def _deliver(self, params: dict[str, Any]) -> None:
        """One ``Input.dispatchMouseEvent`` as the PAGE receives it.

        ``input_scale`` models an ``Emulation.setDeviceMetricsOverride`` carrying
        a ``scale`` (F-1017, measured on Chrome 155): the input is in widget
        coordinates, so the page sees ``x / scale`` while the geometry the aim
        reads stays in CSS pixels. Whether the event lands INSIDE this element is
        derived from its box and from what is on top of it, never stated.
        """
        kind = params["type"]
        # The page reports frame-relative coordinates, after the emulation scale.
        top_x = params["x"] / self.input_scale
        top_y = params["y"] / self.input_scale
        x = top_x - self.frame_offset[0]
        y = top_y - self.frame_offset[1]
        left, top, width, height = self.rect
        over_box = left <= x <= left + width and top <= y <= top + height
        inside = self.rendered and not self.disconnected and over_box
        inside = inside and self.hit is None
        self.landings.append((kind, x, y, inside))
        if kind == "mousePressed":
            self.calls.append("mouse_click")
            self.pressed = True
            self.held = True
        if kind == "mouseReleased":
            self.held = False
        if kind == self.detach_on:
            self.detached = True
        wanted = {"mouseMoved": "mousemove", "mousePressed": "mousedown"}.get(kind)
        if wanted == "mousedown" and self.swallows_press:
            return
        if self.armed and wanted in self.armed and self._in_viewport(top_x, top_y):
            self.observed.append(
                {
                    "type": wanted,
                    "x": x,
                    "y": y,
                    "inside": inside,
                    "tag": self.tag if inside else "body",
                    "id": self.element_id if inside else "",
                    "classes": list(self.classes) if inside else [],
                }
            )

    async def click(self) -> None:
        """nodriver's ``Element.click``: resolve, flash, then an UNGUARDED
        ``el.click()`` -- the product no longer calls it (T-10034)."""
        self.calls.append("synthetic")
        if self.removed_before_click:
            self.disconnected = True
        if self.detached:
            raise left_the_document()
        self.calls.append("click")

    def _synthetic(self, js_function: str) -> Any:
        """The product's synthetic script as the page runs it, in one task."""
        if self.synthetic_error is not None:
            raise self.synthetic_error
        script = _synthetic_answers(js_function)
        if self.synthetic_answer is not _UNSET:
            return self.synthetic_answer
        if self.removed_before_click:
            self.disconnected = True
        state = (
            self._connectivity_state(js_function)
            if "connectivity(elem)===" in _squash(js_function)
            else None
        )
        if state is None:
            # No connectivity read ran: ``connectivity`` is undefined, the
            # script throws a ReferenceError (an Error), uncaught.
            raise PageThrew(error=True)
        if state == script.detached_state:
            return script.detached
        threw = script.threw
        clicked = script.clicked
        if self._shadowed(js_function, "click"):
            # ``elem.click()`` calls the control: TypeError, before any click;
            # uncaught, the thrown Error reaches the caller as ``None``.
            return None if threw is _UNSET else threw
        self.calls.append("click")
        if self.click_throws is not _UNSET:
            return self.click_throws if threw is _UNSET else threw
        return clicked

    async def apply(self, js_function: str, *args: Any, **kwargs: Any) -> Any:
        self.apply_calls.append(js_function)
        if _is_synthetic(js_function):
            # The ATTEMPT is recorded before ``DOM.resolveNode`` can fail.
            self.calls.append("synthetic")
        if self.detached:
            raise left_the_document()
        if self.throws is not None:
            raise self.throws
        if "elementFromPoint" in js_function:
            self.calls.append("aim")
            if self._aim_answer is not _UNSET:
                return self._aim_answer
            return self._aim(js_function)
        if _is_synthetic(js_function):
            return self._synthetic(js_function)
        if "getComputedStyle" in js_function:
            return self._visible(js_function)
        if "isConnected" in js_function:
            return self._connectivity_answer(js_function)
        if PROBE_KEY in js_function and "addEventListener" in js_function:
            self.armed = _probe_kinds(js_function)
            self.observed = []
            return True
        if PROBE_KEY in js_function:
            if self.read_error is not None and self.pressed:
                raise self.read_error
            if self.navigates_on_press and self.pressed:
                # The page navigated on mousedown: the document the read would
                # have asked is gone, which is how Chrome answers it.
                raise RuntimeError("Cannot find context with specified id")
            seen, self.observed, self.armed = self.observed, [], None
            return json.dumps(seen)
        return None


PROBE_KEY = "stealth.click.probe"

#: The connectivity vocabulary, spelled out here rather than imported from the
#: product: the double is an independent witness of what the page-side script
#: returns, and ``test_the_double_speaks_the_products_connectivity_vocabulary``
#: keeps the two equal.
CONNECTED_YES = "stealth.connected:yes"
CONNECTED_NO = "stealth.connected:no"


def _squash(text: str) -> str:
    """*text* without whitespace, so a script is compared by its tokens."""
    return re.sub(r"\s+", "", text)


#: THE fragment the product's scripts must carry, verbatim up to whitespace. A
#: copy, not an import: a script that carries anything else -- a different
#: getter, a different return -- is a script this double does not recognise and
#: answers with nothing. Whether THIS text really behaves as the double says (a
#: form that shadows the member, a removed node, a page that replaced every
#: prototype) is not something a double can show;
#: ``tests/test_e2e_connectivity_read.py`` runs the product's own text in real
#: Chrome.
_CONNECTIVITY_SHAPE = _squash(
    """const connectivity = (node) =>
        native(Node, 'isConnected').call(node) ? "stealth.connected:yes" : "stealth.connected:no";"""
)


#: The statement ``control_state``'s write script opens with: ask, and answer the
#: token WITHOUT writing for a node that left. A copy, like the fragment above.
_WRITE_GATE = _squash(
    """if (connectivity(select) !== "stealth.connected:yes") return "stealth.connected:no";"""
)


def left_the_document(
    message: str = "No node with given id found",
) -> ProtocolException:
    """Chrome's answer to ``DOM.resolveNode`` for an element no longer in the page.

    The default is STEALTH-…-ER's wording (the node was removed); the other one
    Chrome uses, "Node with given id does not belong to the document", is
    STEALTH-…-EP's (detached but still referenced). Built from nodriver's own
    exception constructor, the way a real reply reaches the product.
    """
    return ProtocolException({"message": message, "code": -32000})


def _js_value(literal: str) -> Any:
    return json.loads(literal.strip())


def _is_synthetic(js_function: str) -> bool:
    """Whether *js_function* is a synthetic-click script."""
    return "elem.click()" in js_function or "click.call(elem)" in js_function


class _SyntheticScript:
    """The synthetic script's decisions, read off its text."""

    def __init__(
        self, detached_state: str, detached: Any, clicked: Any, threw: Any
    ) -> None:
        self.detached_state = detached_state
        self.detached = detached
        self.clicked = clicked
        self.threw = threw


def _synthetic_answers(js_function: str) -> _SyntheticScript:
    """The synthetic script's branches, as the script itself spells them.

    ``detached`` is what it returns for the state token it compares ``===``
    (the node left); ``clicked`` its last return; and ``threw`` what it returns
    from a ``catch`` around ``click.call(elem)`` -- ``_UNSET`` when nothing
    catches it, so a value the page's ``click()`` throws escapes as the
    script's answer.
    """
    left = re.search(
        r'if \(connectivity\(elem\) === "([^"]+)"\) return ([^;]+);', js_function
    )
    returns = re.findall(r"return ([^;]+);", js_function)
    caught = re.search(
        r"click\.call\(elem\);\s*\} catch \(e\) \{ return ([^;]+);", js_function
    )
    if left is None or not returns:
        raise AssertionError("not a synthetic script this double can run")
    return _SyntheticScript(
        detached_state=left.group(1),
        detached=_js_value(left.group(2)),
        clicked=_js_value(returns[-1]),
        threw=_js_value(caught.group(1)) if caught else _UNSET,
    )


def _probe_kinds(js_function: str) -> list[str]:
    """The event types the product armed its probe for, read off the script."""
    match = re.search(r"const kinds = (\[.*?\]);", js_function)
    return json.loads(match.group(1)) if match else []


class FakeSelect(AppliesOverCdp):
    """A nodriver ``Element`` double for a ``<select>``, PAGE-BACKED (F-877).

    ``FakeTextField``'s and ``FakeClickTarget``'s sibling, one control over. It
    models the DOM semantics the selection path depends on and nothing else:

    * an ``<option>`` has a ``value``, a ``text`` and a ``label`` and they can
      all differ (measured, Chrome 152: ``<option label="LabelOne">TextOne``
      answers ``.text == "TextOne"``, ``.label == "LabelOne"``);
    * ``.text`` is the **collapsed** text, not ``textContent`` (measured: an
      option written over three lines as ``\\n  Spaced   Out\\n`` answers
      ``.text == "Spaced Out"``), so this double takes the collapsed form
      directly and a test that wants the raw one is asking the wrong layer —
      the witness for the collapsing itself is a real Chrome
      (``tests/test_e2e_select_upload_verification.py``);
    * assigning ``selectedIndex`` fires **nothing** on its own. The ``input``
      and ``change`` pair, in that order and bubbling, is what Chrome's own
      typeahead produced for a real selection (measured), so this double
      records exactly what the code under test dispatched and a pin can assert
      the pair rather than trusting it;
    * the selection is a **SET**, and the spec's ``selectedIndex`` SETTER
      selects exactly the option it names and deselects every other. That is
      why the state here is a tuple and not a single int: a ``<select
      multiple>`` holding ``[0, 2]`` still answers ``selectedIndex == 0`` after
      index 0 is assigned, so a double that modelled the selection as one
      number could not express the write that silently drops option 2 while
      that number does not budge.

    The answer to both reads is COMPUTED from this object's own state, never
    supplied by a test, so no fixture here can quietly encode the bug.

    ``read_cap`` is the product's ``MAX_OPTIONS`` truncation, stated by the test
    rather than imported: the read answers at most that many options while
    ``option_count`` stays the control's true length, exactly as the real script
    does. ``None`` by default, so no pin that does not ask for it moves.

    ``write_answer`` is what the WRITE script answers instead of its own record
    (``None``, text that is not JSON): the reads still answer from the state.

    ``on_selected`` is the page: a callable invoked right after the events are
    dispatched, with this double as its argument. It exists so a pin can model
    the page that resets the control inside its own ``change`` handler — which
    a read-back taken *before* the events could not see.

    ``disconnected`` is the page having REMOVED the control while a reference to
    it lives on (T-23749, measured in real Chrome): ``Element.apply`` keeps
    resolving it, the write is taken on a node no one can see and is answered as
    a success. Only the shared connectivity fragment says so; the write script
    carries it and answers the token WITHOUT writing.
    """

    #: One ``<option>`` as ``(value, text)``, ``(value, text, label)`` or
    #: ``(value, text, label, disabled)``. ``label`` defaults to ``text``,
    #: which is what ``HTMLOptionElement.label`` does when the attribute is
    #: absent (measured).
    DEFAULT_OPTIONS = (("one", "Alpha"), ("two", "Beta"), ("three", "Gamma"))

    def __init__(  # noqa: PLR0913  PERMANENT(one field per modelled DOM fact)
        self,
        options: tuple[tuple[str, ...], ...] = DEFAULT_OPTIONS,
        selected_index: int = 0,
        multiple: bool = False,
        tag: str = "select",
        on_selected: Any = None,
        answer: Any = _UNSET,
        selected: tuple[int, ...] | None = None,
        read_cap: int | None = None,
        disconnected: bool = False,
        write_answer: Any = _UNSET,
    ) -> None:
        self.tag = tag
        self._write_answer = write_answer
        self.multiple = multiple
        self.read_cap = read_cap
        self.disconnected = disconnected
        self.options = [self._option(i, raw) for i, raw in enumerate(options)]
        #: ``selectedOptions``' indices, ascending. ``selected=`` states the set
        #: directly — the only way to express a real multi-selection — while
        #: ``selected_index=`` is the one-option shorthand every other pin uses.
        self.selected: list[int] = (
            sorted(selected)
            if selected is not None
            else ([] if selected_index < 0 else [selected_index])
        )
        self.on_selected = on_selected
        self._answer = answer
        self.events: list[str] = []
        self.apply_calls: list[str] = []
        self.keys_sent: list[str] = []

    async def send_keys(self, text: str) -> None:
        """nodriver's ``Element.send_keys`` — what the shipped ``text=`` arm
        called, and the reason a request for a ``<select disabled>`` moved a
        DIFFERENT select. It records and does nothing else: the double's job
        here is to make "nothing ever typed" assertable, not to re-implement
        Chrome's typeahead."""
        self.keys_sent.append(text)

    @staticmethod
    def _option(index: int, raw: tuple[str, ...]) -> dict[str, Any]:
        value, text = raw[0], raw[1]
        label = raw[2] if len(raw) > 2 else text
        disabled = bool(raw[3]) if len(raw) > 3 else False
        return {
            "index": index,
            "value": value,
            "text": text,
            "label": label,
            "disabled": disabled,
        }

    @property
    def selected_indexes(self) -> list[int]:
        """``selectedOptions``' indices."""
        return list(self.selected)

    @property
    def selected_index(self) -> int:
        """``HTMLSelectElement.selectedIndex`` — the FIRST selected option, or
        ``-1`` when none is, which is the state ``select.value = "nope"`` leaves
        behind (measured)."""
        return self.selected[0] if self.selected else -1

    @selected_index.setter
    def selected_index(self, index: int) -> None:
        """The spec's setter: selects exactly that option, deselects every other.

        On a multiple select holding ``[0, 2]``, assigning ``0`` leaves the
        GETTER answering ``0`` while the set shrinks to ``[0]`` — which is why
        "did anything move" can only be asked of the set.
        """
        self.selected = [] if index < 0 else [index]

    def _state(self) -> dict[str, Any]:
        return {
            "selected_index": self.selected_index,
            "selected_count": len(self.selected_indexes),
            "selected_indexes": list(self.selected_indexes),
            "option_count": len(self.options),
            "multiple": self.multiple,
        }

    def _read(self) -> str:
        if self.tag != "select":
            return json.dumps(
                {
                    "tag": self.tag,
                    "is_select": False,
                    "multiple": False,
                    "option_count": 0,
                    "selected_index": -1,
                    "selected_count": 0,
                    "selected_indexes": [],
                    "options": [],
                }
            )
        readable = (
            self.options if self.read_cap is None else self.options[: self.read_cap]
        )
        return json.dumps(
            dict(
                self._state(),
                tag=self.tag,
                is_select=True,
                options=[dict(o) for o in readable],
            )
        )

    def _apply(self, js_function: str) -> str:
        """Set ``selectedIndex``, then fire ``input`` and ``change``.

        The wanted ``{index, value}`` is read out of the script the product
        sent, because ``Element.apply`` carries no arguments — a criterion
        reaches the page embedded in the function source or not at all. The
        ``value`` is re-checked against the option that is there NOW, exactly as
        the product's own script does: the options can be replaced between the
        read and the write (a dependent dropdown repopulating), and an index
        resolved against the old list addresses a different option in the new
        one.
        """
        squashed = _squash(js_function)
        gate = squashed.find(_WRITE_GATE)
        if self.disconnected and 0 <= gate < squashed.find("select.selectedIndex="):
            # The script asks FIRST and writes only for a node in a document: a
            # removed node answers the token and was never written. Keyed on the
            # gate statement itself, ahead of the write -- a script that merely
            # carries the fragment, or asks after writing, writes to the dead node.
            return CONNECTED_NO
        match = re.search(r"const want = (\{.*?\});", js_function, re.DOTALL)
        want = json.loads(match.group(1)) if match else {}
        index = want.get("index", -1)
        option = self.options[index] if 0 <= index < len(self.options) else None
        if option is None or option["value"] != want.get("value"):
            return json.dumps(dict(self._state(), applied=False, stale=True))
        before = self.selected_indexes
        self.selected_index = index
        if before != self.selected_indexes:
            # Chrome fires nothing when the selection lands where it already
            # was — measured: a typeahead query that resolves to the currently
            # selected option produces no ``change`` at all. The comparison is
            # of the SET, never of ``selectedIndex``: see that setter.
            self.events.extend(("input", "change"))
            if self.on_selected is not None:
                self.on_selected(self)
        return json.dumps(dict(self._state(), applied=True, stale=False))

    async def apply(self, js_function: str, *args: Any, **kwargs: Any) -> Any:
        self.apply_calls.append(js_function)
        if "dispatchEvent" in js_function:
            if self._write_answer is not _UNSET:
                return self._write_answer
            return self._apply(js_function)
        if "isConnected" in js_function:
            return self._connectivity_answer(js_function)
        if self._answer is not _UNSET:
            return self._answer
        return self._read()


class FakeFileInput(AppliesOverCdp):
    """A nodriver ``Element`` double for an ``<input type="file">`` (F-877).

    One measured rule, and it is the whole of the upload defect: when the input
    has no ``multiple`` attribute and more than one path is sent,
    ``DOM.setFileInputFiles`` **succeeds** — the raw CDP call answers ``None``,
    no error anywhere — and Chrome keeps only the **first** file. Measured on
    Chrome 152 against a freshly loaded page: two paths in, ``files.length ==
    1``. A double that simply stored whatever it was handed could not express
    that, which is exactly the answer ``upload_file`` reported.

    ``size`` is ``len(name)`` — a stand-in, because a hermetic double has no
    file to stat. It exists so a pin can prove ``total_bytes`` is read from the
    ``FileList`` rather than composed from the request.

    ``disconnected`` is the page having removed the input while a reference to it
    lives on (T-23749, measured in real Chrome): ``DOM.setFileInputFiles``
    SUCCEEDS on it and the files land on a node no one can see. Only the
    connectivity read says so.
    """

    def __init__(
        self,
        multiple: bool = False,
        files: tuple[str, ...] = (),
        tag: str = "input",
        accepts: bool = True,
        answer: Any = _UNSET,
        disconnected: bool = False,
    ) -> None:
        self.multiple = multiple
        self.disconnected = disconnected
        self.files = list(files)
        self.tag = tag
        self.accepts = accepts
        self.attrs = {"type": "file", "id": "upload"}
        self.tag_name = tag
        self._answer = answer
        self.sent: list[tuple[str, ...]] = []
        self.apply_calls: list[str] = []
        #: The event types the product armed its ``window`` probe for, or ``None``;
        #: what it recorded; and how many times it was armed / read (so a pin can
        #: say no listener was left behind).
        self.armed: list[str] | None = None
        self.observed: list[dict[str, Any]] = []
        self.armed_count = 0
        self.read_count = 0

    async def send_file(self, *paths: str) -> None:
        """``DOM.setFileInputFiles``, with Chrome's measured truncation rule.

        Chrome fires a trusted ``input`` and ``change`` once the files are in
        (measured, 152). They reach ``window`` only from a node that is in a
        document: a dispatch on a removed node never leaves it.
        """
        self.sent.append(tuple(paths))
        if not self.accepts:
            return
        names = [Path(str(p)).name for p in paths]
        self.files = names if self.multiple else names[:1]
        if self.armed and not self.disconnected:
            self.observed.append(
                {
                    "type": "input",
                    "inside": True,
                    "files": len(self.files),
                    "multiple": self.multiple,
                }
            )

    async def apply(self, js_function: str, *args: Any, **kwargs: Any) -> Any:
        self.apply_calls.append(js_function)
        if "isConnected" in js_function:
            return self._connectivity_answer(js_function)
        if PROBE_KEY in js_function and "addEventListener" in js_function:
            self.armed = _probe_kinds(js_function)
            self.armed_count += 1
            self.observed = []
            return True
        if PROBE_KEY in js_function:
            seen, self.observed, self.armed = self.observed, [], None
            self.read_count += 1
            return json.dumps(seen)
        if self._answer is not _UNSET:
            return self._answer
        return json.dumps(
            {
                "tag": self.tag,
                "has_files": self.tag == "input",
                "count": len(self.files),
                "multiple": self.multiple,
                "total_bytes": sum(len(n) for n in self.files),
            }
        )


class FakeDiscoveredTarget:
    """nodriver's raw ``Connection``, exactly as ``Browser.tabs`` yields it after
    a rediscovery (the F-771 shape).

    ``Browser.update_targets()`` appends a ``Connection`` — **not** a ``Tab`` —
    for every target it did not already know about, and ``Browser.tabs`` returns
    it anyway (it filters on ``type_ == "page"`` despite the ``List[Tab]``
    annotation). Two behaviours matter and both are modelled here:

    * **not awaitable** — only ``Tab`` defines ``__await__``, so awaiting this
      raises ``TypeError: object ... can't be used in 'await' expression``;
    * **attribute fall-through** — ``Connection.__getattr__`` delegates to
      ``self.target``, so ``.url``/``.title`` still resolve to REAL values. A
      listing that returns blank urls is therefore a product defect, not an
      unavoidable consequence of the object type.
    """

    def __init__(self, target: Any) -> None:
        self.target = target

    def __getattr__(self, item: str) -> Any:
        # ``self.__dict__`` (not ``self.target``) — attribute access inside a
        # ``__getattr__`` would recurse for anything not yet set.
        return getattr(self.__dict__["target"], item)


class FakeAttachedTab(FakeDiscoveredTarget):
    """nodriver's ``Tab``: a ``Connection`` that additionally defines
    ``__await__`` (which resolves to ``Tab.wait()``).

    Counts awaits in ``awaited`` so a test can pin that a metadata-only read
    pays no per-tab lifecycle wait.
    """

    def __init__(self, target: Any) -> None:
        super().__init__(target)
        self.awaited = 0

    def __await__(self) -> Any:
        async def _wait() -> None:
            self.awaited += 1

        return _wait().__await__()
