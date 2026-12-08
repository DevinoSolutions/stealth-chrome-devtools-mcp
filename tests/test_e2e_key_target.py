"""T-24804 in a REAL Chrome: where does a key's text go when the page moves the focus?

Chrome delivers a key's text to whatever holds the focus AFTER ``keydown``. ``type_text``
and ``paste_text`` ask, before every key, whether the field they hold has the focus
(T-24641), so a page whose ``keydown`` focuses another field and whose ``keyup`` or
``input`` gives the focus back passes every one of those questions while every
character lands in the other field.

The typing now arms a watch before the first key (``element_focus.arm``): a capturing
``beforeinput`` / ``input`` listener of the field's frame, in the isolated world, that
counts the trusted events whose real target is not the field, read in the same script
as the held-focus question. These tests pin, against a real Chrome:

* the defect (every test whose name starts ``test_a_`` and says "moved the focus away"
  fails on b18acc1b and passes now): at most ONE key's text is elsewhere, the call stops
  and says so, and it never answers ``True``;
* every honest page that must not be refused: a controlled input, a mask, a blur and
  refocus (synchronous, in a microtask, in a 0 ms timer), a suggestion list, keys that
  raise no input event (a cancelled keydown, a full field, a read-only one, Enter in an
  input), a field in a closed or open shadow root, in a same-origin iframe, in an editing
  host;
* the pages that try to hide the event from the watch, and what they get.

RED was measured against ``git archive b18acc1b`` (``PYTHONPATH`` at its ``src``); each
test says what it answered there. Every wait is bounded; fake text only.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from nodriver import cdp
from nodriver.core import element as nodriver_element

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    navigate_and_settle,
    runtime,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import element_focus, text_entry
from stealth_chrome_devtools_mcp.embedded.element_resolution import resolve_element

pytestmark = integration_pytestmark()

#: Fake text, never a credential.
SECRET = "s3cret-XY"
BASIC = '<input id="tb" value=""><input id="other" value="">'
AREAS = '<textarea id="tb"></textarea><textarea id="other"></textarea>'

#: ``keydown`` of ``#tb`` takes the focus to ``#other`` (when ``__COND__``); ``#other``'s
#: ``__GIVE__`` gives it back. T-24804: every check finds ``#tb`` focused.
_STEAL = """(() => {
  const tb = document.getElementById('tb'), other = document.getElementById('other');
  tb.addEventListener('keydown', (e) => { if (__COND__) other.focus(); });
  other.addEventListener('__GIVE__', () => { __BACK__ });
  return true;
})()"""


def _steal(cond="true", give="keyup", back="tb.focus();"):
    return (
        _STEAL.replace("__COND__", cond)
        .replace("__GIVE__", give)
        .replace("__BACK__", back)
    )


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


async def _page(base: str, html: str = BASIC, js: str = "") -> str:
    iid = (await get_fn("spawn_browser")(headless=True, **sandbox_kwargs()))[
        "instance_id"
    ]
    await navigate_and_settle(iid, f"{base}/interactions.html")
    assert (
        await eval_js(
            iid,
            "(() => { document.body.insertAdjacentHTML('beforeend', "
            f"{json.dumps(html)}); return true; }})()",
        )
        is True
    )
    if js:
        assert await eval_js(iid, js) is True
    return iid


async def _value(iid: str, element_id: str) -> str:
    return await eval_js(iid, f"document.getElementById({element_id!r}).value")


async def _call(
    tool: str, iid: str, selector: str, text: str, delay_ms: int = 0, **extra
):
    kwargs = {"delay_ms": delay_ms} if tool == "type_text" else {}
    return await get_fn(tool)(
        instance_id=iid, selector=selector, text=text, **kwargs, **extra
    )


async def _held(tab, expression: str):
    """A real nodriver ``Element`` for what ``expression`` evaluates to in the page."""
    remote, _ = await tab.send(cdp.runtime.evaluate(expression, return_by_value=False))
    node = await tab.send(cdp.dom.describe_node(object_id=remote.object_id))
    return nodriver_element.create(node, tab)


async def _type_into_held(tab, expression: str, selector: str, text: str):
    """``type_text``'s own typing, on a node the page holds (a field the selectors of
    the tools cannot name: in a shadow root, in a frame)."""
    await tab.send(cdp.dom.get_document(depth=-1, pierce=True))
    return await text_entry.type_lines(
        tab,
        await _held(tab, expression),
        selector,
        text,
        clear_first=False,
        delay=0,
        parse_newlines=False,
        shift_enter=False,
    )


@pytest.fixture
def close():
    return get_fn("close_instance")


# ---------------------------------------------------------------------------
# The defect: a key's text goes elsewhere while every focus check passes.
# ---------------------------------------------------------------------------


async def test_a_keydown_that_moves_the_focus_away_and_back_stops_after_one_key(
    fixture_app_server, tmp_empty_root, close
):
    """b18acc1b, measured: ``type_text("s3cret-XY")`` into ``#tb``: ``other`` held all
    nine characters, ``tb`` nothing, and the call raised "did not arrive in the field and
    may have gone to another element" only because nothing had changed. Now the second
    key is never sent: ``other`` holds ONE character and the sentence says which."""
    iid = await _page(fixture_app_server, js=_steal())
    try:
        with pytest.raises(Exception, match="to another element than '#tb'") as c:
            await _call("type_text", iid, "#tb", SECRET)

        message = str(c.value)
        assert "after 1 of 9 key press(es) had been sent" in message, message
        assert "number 1 is in another field of the page" in message
        assert "The other 8 were not sent" in message
        assert SECRET not in message and "s3c" not in message
        assert await _value(iid, "other") == "s", "one key's text, and no more"
        assert await _value(iid, "tb") == ""
    finally:
        await close(instance_id=iid)


@pytest.mark.parametrize("give", ["keyup", "input"])
async def test_a_page_that_gives_the_focus_back_on_any_event_is_caught(
    fixture_app_server, tmp_empty_root, close, give
):
    """The restore may come from ``keyup`` or from the other field's ``input`` (the
    first thing that runs after the text is in): neither is in the way of the watch."""
    iid = await _page(fixture_app_server, js=_steal(give=give))
    try:
        with pytest.raises(Exception, match="to another element than '#tb'"):
            await _call("type_text", iid, "#tb", "hello")

        assert len(await _value(iid, "other")) == 1
    finally:
        await close(instance_id=iid)


async def test_a_page_that_gives_the_focus_back_in_a_microtask_is_caught(
    fixture_app_server, tmp_empty_root, close
):
    """The focus is taken in ``keydown`` and given back in a microtask of ``input`` of
    the other field: no check between two keys can see it."""
    iid = await _page(
        fixture_app_server,
        js=_steal(give="input", back="queueMicrotask(() => tb.focus());"),
    )
    try:
        with pytest.raises(Exception, match="to another element than '#tb'"):
            await _call("type_text", iid, "#tb", "hello")

        assert len(await _value(iid, "other")) == 1
    finally:
        await close(instance_id=iid)


async def test_a_single_key_that_went_elsewhere_is_not_true_even_when_the_field_changed(
    fixture_app_server, tmp_empty_root, close
):
    """The page mirrors the other field into this one on ``keyup`` before it gives the
    focus back, so the field DID change and the read-back is satisfied. b18acc1b,
    measured: ``True``, ``other == "h"`` and ``tb == "h"``. Now the call raises."""
    iid = await _page(
        fixture_app_server,
        js=_steal(back="tb.value = other.value; tb.focus();"),
    )
    try:
        with pytest.raises(Exception, match="to another element than '#tb'") as c:
            await _call("type_text", iid, "#tb", "h")

        assert "after 1 of 1 key press(es) had been sent" in str(c.value)
        assert await _value(iid, "other") == "h"
    finally:
        await close(instance_id=iid)


async def test_only_some_keys_moving_the_focus_away_is_not_true_either(
    fixture_app_server, tmp_empty_root, close
):
    """b18acc1b, measured: the field changed by the other keys, the call answered
    ``True`` with ``h`` of ``hello`` in the other field (``tb == "ello"``). Now it
    stops after that key, and the other four are never sent."""
    iid = await _page(fixture_app_server, js=_steal(cond="e.key === 'h'"))
    try:
        with pytest.raises(Exception, match="after 1 of 5") as c:
            await _call("type_text", iid, "#tb", "hello")

        assert "The other 4 were not sent" in str(c.value)
        assert await _value(iid, "other") == "h"
        assert await _value(iid, "tb") == ""
    finally:
        await close(instance_id=iid)


@pytest.mark.parametrize(
    "cond", ["true", "e.key === 'h'"], ids=["every-key", "one-key"]
)
async def test_an_input_inside_an_editing_host_does_not_land_in_the_host(
    fixture_app_server, tmp_empty_root, close, cond
):
    """T-24804 review. ``<div contenteditable>x<input id=tb></div>``: the input's
    ``keydown`` stops its own propagation and takes the focus to the div, whose ``keyup``
    gives it back. An ``input`` does not type into an editing host that contains it, so
    the text in the div is the text of another element. On 9139be48 (measured) the watch
    took the div for the field (``landed`` accepted ANY editing host around it): the
    div held ``h`` and the field ``ello``, and ``type_text`` answered ``True`` (with
    every key, the whole text in the div and the 'did not arrive' sentence). Now it
    stops after that key."""
    iid = await _page(
        fixture_app_server,
        html='<div id="ce" contenteditable>x<input id="tb"></div>',
        js=(
            "(() => { const tb = document.getElementById('tb'),"
            " ce = document.getElementById('ce');"
            f" tb.addEventListener('keydown', (e) => {{ if ({cond}) "
            "{ e.stopPropagation(); ce.focus(); } });"
            " ce.addEventListener('keyup', () => tb.focus()); return true; })()"
        ),
    )
    try:
        with pytest.raises(Exception, match="to another element than '#tb'") as c:
            await _call("type_text", iid, "#tb", "hello")

        assert "after 1 of 5" in str(c.value)
        text = await eval_js(
            iid, "document.getElementById('ce').firstChild.textContent"
        )
        assert len(text) <= 2, f"{text!r}: more than one key reached the element"
        assert await _value(iid, "tb") == ""
    finally:
        await close(instance_id=iid)


async def test_the_last_key_is_judged_too(fixture_app_server, tmp_empty_root, close):
    """Only the last key moves the focus away and back: the check after the last key
    reads the watch, so ``hello`` does not answer ``True`` with ``o`` elsewhere."""
    iid = await _page(fixture_app_server, js=_steal(cond="e.key === 'o'"))
    try:
        with pytest.raises(Exception, match="after 5 of 5") as c:
            await _call("type_text", iid, "#tb", "hello")

        assert "number 5 is in another field" in str(c.value)
        assert await _value(iid, "other") == "o"
        assert await _value(iid, "tb") == "hell"
    finally:
        await close(instance_id=iid)


async def test_an_enter_that_moves_the_focus_away_and_back_is_caught(
    fixture_app_server, tmp_empty_root, close
):
    """An Enter in a textarea is a newline, which goes to whatever holds the focus
    after ``keydown``. b18acc1b, measured: ``True`` with ``other == "\\n"``. Now the
    Enter is the one key elsewhere and the second line is never typed."""
    iid = await _page(fixture_app_server, AREAS, _steal(cond="e.key === 'Enter'"))
    try:
        with pytest.raises(Exception, match="to another element than '#tb'"):
            await get_fn("type_text")(
                instance_id=iid,
                selector="#tb",
                text="ab\ncd",
                delay_ms=0,
                parse_newlines=True,
            )

        assert await _value(iid, "tb") == "ab"
        assert await _value(iid, "other") == "\n"
    finally:
        await close(instance_id=iid)


#: ``#tb``'s ``beforeinput`` takes the focus to ``#other`` and ``#other``'s ``input``
#: gives it back: ``Input.insertText`` then puts the text in ``#other`` (``beforeinput``
#: fires at ``#tb``, ``input`` at ``#other``: the watch counts both kinds), and the
#: page's mirror makes the field change.
_PASTE_STEAL = """(() => {
  const tb = document.getElementById('tb'), other = document.getElementById('other');
  tb.addEventListener('beforeinput', () => other.focus());
  other.addEventListener('input', () => { __MIRROR__ tb.focus(); });
  return true;
})()"""


@pytest.mark.parametrize(
    "mirror", ["", "tb.value = other.value;"], ids=["plain", "mirror"]
)
async def test_a_paste_whose_text_went_to_another_element_is_caught(
    fixture_app_server, tmp_empty_root, close, mirror
):
    """``paste_text`` is reachable the same way: the page takes the focus from the
    ``beforeinput`` of the insert and gives it back from the ``input`` of the other
    field. b18acc1b, measured: the whole text in ``other``; with the mirror ``True``,
    without it the 'did not arrive' sentence. Now both raise the sentence of this
    change."""
    iid = await _page(fixture_app_server, js=_PASTE_STEAL.replace("__MIRROR__", mirror))
    try:
        with pytest.raises(Exception, match="to another element than '#tb'") as c:
            await _call("paste_text", iid, "#tb", SECRET)

        assert "after 1 of 1 insert(s) had been sent" in str(c.value)
        assert SECRET not in str(c.value)
        assert await _value(iid, "other") == SECRET
    finally:
        await close(instance_id=iid)


# ---------------------------------------------------------------------------
# Pages that try to hide the event from the watch.
# ---------------------------------------------------------------------------

#: Everything a page can do in ITS world to the objects the watch reads: replaced
#: prototypes and accessors of ``Event``, a global ``Symbol`` and ``Object``.
_TAMPER = """(() => {
  Event.prototype.composedPath = () => [];
  Object.defineProperty(Event.prototype, 'target', {get() { return null; }});
  Object.defineProperty(Event.prototype, 'isTrusted', {get() { return false; }});
  Event.prototype.stopImmediatePropagation = () => {};
  window.Symbol = {for: () => 'x'};
  Object.getOwnPropertyDescriptor = () => ({get: () => null, value: () => null});
  return true;
})()"""


async def test_a_page_that_replaces_what_the_watch_would_read_cannot_blind_it(
    fixture_app_server, tmp_empty_root, close
):
    """The watch runs in the isolated world, where the page's replaced prototypes,
    ``Symbol`` and ``Object`` do not exist."""
    iid = await _page(fixture_app_server, js=_steal())
    try:
        assert await eval_js(iid, _TAMPER) is True
        with pytest.raises(Exception, match="to another element than '#tb'"):
            await _call("type_text", iid, "#tb", "hello")

        assert len(await _value(iid, "other")) == 1
    finally:
        await close(instance_id=iid)


#: A listener on the SAME ``window``, in the capture phase, registered BEFORE the watch
#: and calling ``stopImmediatePropagation``: the one thing that is ahead of it.
_HIDE = """(() => {
  for (const kind of ['beforeinput', 'input']) {
    window.addEventListener(kind, (e) => e.stopImmediatePropagation(), true);
  }
  return true;
})()"""


async def test_a_page_that_stops_the_event_ahead_of_the_watch_is_left_to_the_read_back(
    fixture_app_server, tmp_empty_root, close
):
    """KNOWN LIMIT, pinned as it is: a capturing listener on the page's ``window``,
    registered before the watch, hides the events from it (measured: nothing is counted),
    and the call falls back to what it had before this change. Every key moved away
    and back: the field is unchanged, so the read-back raises (the sentence of
    T-24641, not this change's), and ``other`` holds the whole text."""
    iid = await _page(fixture_app_server, js=_steal())
    try:
        assert await eval_js(iid, _HIDE) is True
        with pytest.raises(Exception, match="may have gone to another element") as c:
            await _call("type_text", iid, "#tb", "hello")

        assert "did not arrive in the field" in str(c.value)
        assert await _value(iid, "other") == "hello"
    finally:
        await close(instance_id=iid)


async def test_known_limit_a_hidden_event_and_only_some_keys_moved_is_still_true(
    fixture_app_server, tmp_empty_root, close
):
    """KNOWN LIMIT, stated as it is: with the event hidden (above) and only SOME keys
    moved away and back, the field changes by the others and the call answers
    ``True`` with ``h`` in the other field, as it did on b18acc1b. It takes a script
    of the page's own site that is written against this tool."""
    iid = await _page(fixture_app_server, js=_steal(cond="e.key === 'h'"))
    try:
        assert await eval_js(iid, _HIDE) is True
        assert await _call("type_text", iid, "#tb", "hello") is True

        assert await _value(iid, "other") == "h"
        assert await _value(iid, "tb") == "ello"
    finally:
        await close(instance_id=iid)


async def test_known_limit_a_cancelled_last_key_put_elsewhere_by_script_is_true(
    fixture_app_server, tmp_empty_root, close
):
    """KNOWN LIMIT, stated as it is (T-24804 review): on the LAST key the page cancels
    ``beforeinput``, puts the character into another field by script and moves the focus
    there. The field heard its ``beforeinput`` and raised no ``input``, the focus is
    elsewhere, no trusted event reached another element: that is what a one-time-code box
    that advances looks like (and an input mask that rewrites the last character), so
    ``type_text`` answers ``True`` with ``o`` of ``hello`` in the other field. The sealed
    login refuses the same page (no ``input`` at the field:
    ``test_login_typing_host_check``)."""
    iid = await _page(
        fixture_app_server,
        js=(
            "(() => { const tb = document.getElementById('tb'),"
            " other = document.getElementById('other');"
            " tb.addEventListener('beforeinput', (e) => { if (e.data === 'o') {"
            " e.preventDefault(); other.value += e.data; other.focus(); } });"
            " return true; })()"
        ),
    )
    try:
        assert await _call("type_text", iid, "#tb", "hello") is True

        assert await _value(iid, "other") == "o"
        assert await _value(iid, "tb") == "hell"
    finally:
        await close(instance_id=iid)


# ---------------------------------------------------------------------------
# Honest pages: nothing here may be refused.
# ---------------------------------------------------------------------------

#: What an honest page does to the field while it is typed into, per name. Each runs from
#: the field's own ``input`` or ``keydown`` listener (``tb``), with ``other`` untouched.
_HONEST = {
    # a framework re-sets the value from its state on every input, and rejects non-digits
    "controlled": (
        "let state = '';"
        "tb.addEventListener('input', () => {"
        " if (/^\\d*$/.test(tb.value)) state = tb.value; tb.value = state; });",
        "12a34",
        "1234",
    ),
    # a phone mask rewrites the value on every input
    "mask": (
        "tb.addEventListener('input', () => {"
        " const d = tb.value.replace(/\\D/g, '');"
        " tb.value = d.length > 3 ? '(' + d.slice(0, 3) + ') ' + d.slice(3) : d; });",
        "5145550123",
        "(514) 5550123",
    ),
    # blur and refocus, in the input event: synchronously, in a microtask, in a timer
    "refocus-sync": (
        "tb.addEventListener('input', () => { tb.blur(); tb.focus(); });",
        "hello",
        "hello",
    ),
    "refocus-microtask": (
        "tb.addEventListener('input', () => {"
        " tb.blur(); queueMicrotask(() => tb.focus()); });",
        "hello",
        "hello",
    ),
    "refocus-timer": (
        "tb.addEventListener('input', () => { tb.blur(); setTimeout(() => tb.focus(), 0); });",
        "hello",
        "hello",
    ),
    # the focus goes away and comes back inside ONE keydown, before the text is inserted
    "keydown-sync": (
        "tb.addEventListener('keydown', () => { other.focus(); tb.focus(); });",
        "hello",
        "hello",
    ),
    "keydown-microtask": (
        "tb.addEventListener('keydown', () => {"
        " other.focus(); queueMicrotask(() => tb.focus()); });",
        "hello",
        "hello",
    ),
    # a suggestion list under the field, filled on every input (the focus stays)
    "suggestions": (
        "const list = document.createElement('ul'); list.id = 'sug';"
        " document.body.appendChild(list);"
        "tb.addEventListener('input', () => {"
        " list.innerHTML = ''; for (const w of ['alice', 'albert']) {"
        "  if (w.startsWith(tb.value)) { const li = document.createElement('li');"
        "   li.textContent = w; list.appendChild(li); } } });",
        "ali",
        "ali",
    ),
    # a page that mirrors the value into another field with a script event
    "synthetic-mirror": (
        "tb.addEventListener('input', () => { other.value = tb.value;"
        " other.dispatchEvent(new InputEvent('input', {bubbles: true}));"
        " other.dispatchEvent(new InputEvent('beforeinput', {bubbles: true})); });",
        "hello",
        "hello",
    ),
    # a keydown that cancels the characters it does not want: those raise no event
    "cancelled-keys": (
        "tb.addEventListener('keydown', (e) => {"
        " if (e.key.length === 1 && !/\\d/.test(e.key)) e.preventDefault(); });",
        "a1b2c3",
        "123",
    ),
}


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
@pytest.mark.parametrize("name", sorted(_HONEST))
async def test_an_honest_page_is_not_refused(
    fixture_app_server, tmp_empty_root, close, name, tool
):
    """The page does what pages do and the text ends up where it should; the watch
    sees only events at the field (or ones a script made, which it ignores)."""
    script, text, expected = _HONEST[name]
    if tool == "paste_text" and name in {"cancelled-keys", "controlled"}:
        pytest.skip("a paste is not a key: its keydown handlers never run")
    iid = await _page(
        fixture_app_server,
        js=(
            "(() => { const tb = document.getElementById('tb'),"
            " other = document.getElementById('other'); "
            + script
            + " return true; })()"
        ),
    )
    try:
        # delay 0 on every page, the timer one included: a key waits for a field the
        # page blurred to have the focus back (T-25326; it was refused at key 2 of 5 on
        # the 2.1.75 macOS gate with a 30 ms delay, and typed with 250 ms until then)
        assert await _call(tool, iid, "#tb", text, 0) is True

        assert await _value(iid, "tb") == expected
        assert await _value(iid, "other") == (
            "hello" if name == "synthetic-mirror" else ""
        )
    finally:
        await close(instance_id=iid)


async def test_a_field_the_page_does_not_give_the_focus_back_to_is_refused_after_the_bound(
    fixture_app_server, tmp_empty_root, close
):
    """T-25326: the wait for a blurred field is bounded. The page blurs the field on
    ``input`` and focuses it again 2 s after the bound ends (4 s): the second key is
    refused with the sentence it always had, after the whole bound and long before the
    timer, and nothing more is typed, here or in the other field."""
    late = int((element_focus.RETURN_SECONDS + 2.0) * 1000)
    iid = await _page(
        fixture_app_server,
        js=(
            "(() => { const tb = document.getElementById('tb');"
            " tb.addEventListener('input', () => { tb.blur();"
            f" setTimeout(() => tb.focus(), {late}); }}); return true; }})()"
        ),
    )
    try:
        started = asyncio.get_running_loop().time()
        with pytest.raises(Exception, match="no longer held the focus after 1 of 5"):
            await _call("type_text", iid, "#tb", "hello", 0)
        waited = asyncio.get_running_loop().time() - started

        # a refocus that came in time would have made the call succeed, not refuse
        assert element_focus.RETURN_SECONDS - 0.1 <= waited < late / 1000
        assert await _value(iid, "tb") == "h"
        assert await _value(iid, "other") == ""
    finally:
        await close(instance_id=iid)


async def test_a_page_that_refocuses_late_on_every_key_costs_the_wait_on_every_key(
    fixture_app_server, tmp_empty_root, close
):
    """T-25326: a timer 0.5 s after each key (1.5 s inside the bound) is waited for at
    every key: 4 waits for 5 keys, so the call takes about 2 s, not 0, and answers
    ``True``. That is the cost the CHANGELOG states per key."""
    iid = await _page(
        fixture_app_server,
        js=(
            "(() => { const tb = document.getElementById('tb');"
            " tb.addEventListener('input', () => { tb.blur();"
            " setTimeout(() => tb.focus(), 500); }); return true; })()"
        ),
    )
    try:
        started = asyncio.get_running_loop().time()
        assert await _call("type_text", iid, "#tb", "hello", 0) is True
        took = asyncio.get_running_loop().time() - started

        assert took >= 1.5
        assert await _value(iid, "tb") == "hello"
        assert await _value(iid, "other") == ""
    finally:
        await close(instance_id=iid)


#: A page whose ``keydown`` on the field takes the focus into an iframe's input (the key's
#: text goes there) and gives it back to the field 100 ms later: every question asked
#: after that finds the focus back, and the watch is armed in the top frame only.
_FRAME_STEAL = """(() => {
  const tb = document.getElementById('tb'), fr = document.getElementById('fr');
  tb.addEventListener('keydown', () => {
    fr.contentDocument.getElementById('fi').focus();
    setTimeout(() => tb.focus(), 100);
  });
  return true;
})()"""
_FRAME_PAGE = (
    '<input id="tb"><input id="other"><iframe id="fr" srcdoc="<input id=fi>"></iframe>'
)


async def test_a_focus_that_went_into_a_frame_is_refused_without_waiting_for_it_back(
    fixture_app_server, tmp_empty_root, close
):
    """T-25326 review: the wait must not turn the held-focus question into a gift to a
    page that moves the focus into an iframe and gives it back within the bound. The
    watch cannot hear a key typed in another document, so that question is what stops
    such a page. Measured here, Chrome on Windows, a same-origin ``srcdoc`` frame: the
    call is refused at key 1 of 5 in well under the bound (half of it asserted), and
    NO field holds any text (the iframe's holds 0 characters: Chrome drops a key whose
    ``keydown`` or ``keypress`` moves the focus into another frame, and ``beforeinput``
    leaves it in the field). So no text was seen to land in a frame; what the pin
    holds is that the call does not wait for, and type on after, a focus in a frame.
    Without the frame check it waits ~100 ms per key and types all five (red)."""
    iid = await _page(fixture_app_server, _FRAME_PAGE, _FRAME_STEAL)
    try:
        started = asyncio.get_running_loop().time()
        with pytest.raises(Exception, match="no longer held the focus after 1 of 5"):
            await _call("type_text", iid, "#tb", "hello", 0)
        took = asyncio.get_running_loop().time() - started

        assert took < element_focus.RETURN_SECONDS / 2
        inner = (
            "document.getElementById('fr').contentDocument.getElementById('fi').value"
        )
        assert await eval_js(iid, inner) == ""
        assert await _value(iid, "tb") == ""
        assert await _value(iid, "other") == ""
    finally:
        await close(instance_id=iid)


async def test_a_hidden_event_and_a_focus_that_goes_to_another_element_and_back_is_refused(
    fixture_app_server, tmp_empty_root, close
):
    """T-25326 review round 2: the wait is for a focus that went NOWHERE. A page that
    hides the events from the watch (above) and moves the focus to ANOTHER ELEMENT of
    the same document on a key and back from a 500 ms timer is refused at once, after
    that key, exactly as on main: ``h`` is in the other field (what main allows: one
    key's text), nothing is in this one, and nothing more is typed."""
    iid = await _page(
        fixture_app_server,
        js=_steal(cond="e.key === 'h'", back="setTimeout(() => tb.focus(), 500);"),
    )
    try:
        assert await eval_js(iid, _HIDE) is True
        with pytest.raises(Exception, match="no longer held the focus after 1 of 5"):
            await _call("type_text", iid, "#tb", "hello")

        assert await _value(iid, "other") == "h"
        assert await _value(iid, "tb") == ""
    finally:
        await close(instance_id=iid)


async def test_an_editable_body_is_not_nowhere_and_refuses_at_once(
    fixture_app_server, tmp_empty_root, close
):
    """T-25326 review round 3: a ``contenteditable`` body takes keys, so a field the page
    blurs while it is the document's focused element is not "nowhere": refused after the
    first key at once (well inside the bound, asserted at half of it), even though the
    page refocuses the field 500 ms later. The hermetic fake answers the read it is
    told to and runs no page script, so only a real Chrome can pin that script."""
    iid = await _page(
        fixture_app_server,
        js=(
            "(() => { document.body.contentEditable = 'true';"
            " const tb = document.getElementById('tb');"
            " tb.addEventListener('input', () => { tb.blur();"
            " setTimeout(() => tb.focus(), 500); }); return true; })()"
        ),
    )
    try:
        started = asyncio.get_running_loop().time()
        with pytest.raises(Exception, match="no longer held the focus after 1 of 5"):
            await _call("type_text", iid, "#tb", "hello", 0)
        took = asyncio.get_running_loop().time() - started

        assert took < element_focus.RETURN_SECONDS / 2
        assert await _value(iid, "tb") == "h"
    finally:
        await close(instance_id=iid)


async def test_a_plain_blur_leaves_the_body_holding_the_focus(
    fixture_app_server, tmp_empty_root, close
):
    """What the wait is for, on the real browser: ``blur()`` leaves the document's
    focused element as the body (the refocus-timer page's state while it waits), and a
    page that gives the focus to another element leaves that element."""
    iid = await _page(fixture_app_server)
    try:
        read = (
            "(() => { const tb = document.getElementById('tb');"
            " tb.focus(); tb.blur(); const a = document.activeElement.tagName;"
            " document.getElementById('other').focus();"
            " return a + ',' + document.activeElement.id; })()"
        )
        assert await eval_js(iid, read) == "BODY,other"
    finally:
        await close(instance_id=iid)


async def test_a_full_field_and_a_read_only_one_raise_no_event_and_no_refusal(
    fixture_app_server, tmp_empty_root, close
):
    """``maxlength=3`` fills at the third key: the keys after it raise ``beforeinput``
    at the field and no ``input`` (measured), so nothing is elsewhere. The call answers
    ``True`` (the field changed), and a read-only field keeps its own sentence."""
    iid = await _page(
        fixture_app_server,
        '<input id="tb" maxlength="3"><input id="ro" readonly value="fixed">',
    )
    try:
        assert await _call("type_text", iid, "#tb", "12345") is True
        assert await _value(iid, "tb") == "123"

        with pytest.raises(Exception, match="did not change"):
            await _call("type_text", iid, "#ro", "abc")
    finally:
        await close(instance_id=iid)


async def test_enter_in_an_input_raises_no_event_and_is_not_refused(
    fixture_app_server, tmp_empty_root, close
):
    """Enter in an ``<input>`` submits and raises no ``beforeinput``: the absence of an
    event is never a failure."""
    iid = await _page(
        fixture_app_server,
        '<form id="fm"><input id="tb"></form><input id="other">',
        "(() => { window.__submits = 0; document.getElementById('fm')"
        ".addEventListener('submit', (e) => { e.preventDefault(); window.__submits++; });"
        " return true; })()",
    )
    try:
        assert (
            await get_fn("type_text")(
                instance_id=iid,
                selector="#tb",
                text="query\n",
                delay_ms=0,
                parse_newlines=True,
            )
            is True
        )
        assert await eval_js(iid, "window.__submits") == 1
        assert await _value(iid, "tb") == "query"
        assert await _value(iid, "other") == ""
    finally:
        await close(instance_id=iid)


async def test_a_code_box_that_advances_after_the_key_is_a_success(
    fixture_app_server, tmp_empty_root, close
):
    """The classic one-digit-per-box code input: when a box is full the page focuses the
    next one. The key that fills box 1 went to box 1 (its ``input`` fired there), so the
    watch counts nothing elsewhere and the page moving the focus AFTER the text arrived
    is no refusal. b18acc1b, measured: refused ("no longer held the focus after 1 of 1
    key press(es)") although the digit was in box 1."""
    iid = await _page(
        fixture_app_server,
        "".join(f'<input id="b{n}" maxlength="1">' for n in range(1, 5)),
        "(() => { const boxes = [...document.querySelectorAll('input[id^=b]')];"
        " boxes.forEach((box, i) => box.addEventListener('input', () => {"
        " if (box.value.length === 1 && boxes[i + 1]) boxes[i + 1].focus(); }));"
        " return true; })()",
    )
    try:
        assert await _call("type_text", iid, "#b1", "7") is True
        assert await _call("paste_text", iid, "#b2", "3") is True
        assert await _value(iid, "b1") == "7"
        assert await _value(iid, "b2") == "3"
        assert [await _value(iid, f"b{n}") for n in (3, 4)] == ["", ""]
        # two digits into one box: the second key would go to the box the page chose
        with pytest.raises(Exception, match="no longer held the focus after 1 of 2"):
            await _call("type_text", iid, "#b3", "45")
        assert await _value(iid, "b3") == "4"
        assert await _value(iid, "b4") == ""
    finally:
        await close(instance_id=iid)


async def test_a_two_step_login_field_that_appears_later_is_typed_into(
    fixture_app_server, tmp_empty_root, close
):
    """The password field does not exist when the username is typed; the page adds it on
    the username's Enter. Each call arms and disposes its own watch."""
    iid = await _page(
        fixture_app_server,
        '<form id="fm"><input id="user"></form>',
        "(() => { document.getElementById('fm').addEventListener('submit', (e) => {"
        " e.preventDefault(); document.getElementById('fm').insertAdjacentHTML("
        "'beforeend', '<input id=\"pw\" type=\"password\">'); }); return true; })()",
    )
    try:
        assert (
            await get_fn("type_text")(
                instance_id=iid,
                selector="#user",
                text="alice\n",
                delay_ms=0,
                parse_newlines=True,
            )
            is True
        )
        assert await _call("type_text", iid, "#pw", SECRET) is True
        assert await _value(iid, "user") == "alice"
        assert await _value(iid, "pw") == SECRET
    finally:
        await close(instance_id=iid)


async def test_an_editing_host_is_a_field_the_text_landed_in(
    fixture_app_server, tmp_empty_root, close
):
    """The events of a ``contenteditable`` field are raised at the editing host, which
    contains the node typed into: that is the field, not another element."""
    iid = await _page(
        fixture_app_server,
        '<div id="host" contenteditable="true"></div><input id="other">',
    )
    try:
        assert await _call("type_text", iid, "#host", "hello") is True
        assert (
            await eval_js(iid, "document.getElementById('host').textContent") == "hello"
        )
        assert await _value(iid, "other") == ""
    finally:
        await close(instance_id=iid)


# ---------------------------------------------------------------------------
# Fields the selectors of the tools cannot name: shadow roots and frames. The
# typing is the tools' own (``text_entry.type_lines``) on a node the page holds.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["open", "closed"])
async def test_a_field_in_a_shadow_root_is_judged_by_where_its_text_landed(
    fixture_app_server, tmp_empty_root, close, mode
):
    """The target of an event is retargeted to the host of a closed root (and of an
    open one outside it); the watch reads ``composedPath()[0]`` and the host of every
    closed root the field is in. Honest page first, then the keydown steal."""
    html = '<div id="host"></div><input id="other">'
    setup = (
        "(() => { const root = document.getElementById('host')"
        f".attachShadow({{mode: '{mode}'}});"
        " root.innerHTML = '<input id=\"tb\">'; window.__tb = root.getElementById('tb');"
        " const other = document.getElementById('other');"
        " __WIRE__ return true; })()"
    )
    iid = await _page(fixture_app_server, html, setup.replace("__WIRE__", ""))
    tab = await runtime.browser_manager.get_tab(iid)
    try:
        await _type_into_held(tab, "window.__tb", "#tb", "hello")
        assert await eval_js(iid, "window.__tb.value") == "hello"
        assert await _value(iid, "other") == ""
    finally:
        await close(instance_id=iid)

    iid = await _page(
        fixture_app_server,
        html,
        setup.replace(
            "__WIRE__",
            "window.__tb.addEventListener('keydown', () => other.focus());"
            " other.addEventListener('keyup', () => window.__tb.focus());",
        ),
    )
    tab = await runtime.browser_manager.get_tab(iid)
    try:
        with pytest.raises(Exception, match="to another element than '#tb'"):
            await _type_into_held(tab, "window.__tb", "#tb", "hello")

        assert await _value(iid, "other") == "h"
        assert await eval_js(iid, "window.__tb.value") == ""
    finally:
        await close(instance_id=iid)


_FRAME = (
    '<input id="top-other"><iframe id="f" srcdoc="'
    '&lt;input id=tb&gt;&lt;input id=other&gt;"></iframe>'
)
_IN_FRAME = (
    "(() => { const d = document.getElementById('f').contentDocument;"
    " window.__d = d; const tb = d.getElementById('tb'), other = d.getElementById('other');"
    " __WIRE__ return true; })()"
)


async def _frame_page(base: str, wire: str) -> tuple[str, object]:
    iid = await _page(base, _FRAME)
    for _ in range(100):
        if await eval_js(
            iid, "!!document.getElementById('f').contentDocument.getElementById('tb')"
        ):
            break
        await asyncio.sleep(0.05)
    assert await eval_js(iid, _IN_FRAME.replace("__WIRE__", wire)) is True
    return iid, await runtime.browser_manager.get_tab(iid)


_IN_FRAME_TB = "window.__d.getElementById('tb')"


async def test_a_field_in_a_same_origin_iframe_is_judged_in_its_own_frame(
    fixture_app_server, tmp_empty_root, close
):
    """The watch is armed in the world of the frame that holds the field, and an event
    of that frame's document is what it counts: honest first, then the steal inside the
    frame."""
    iid, tab = await _frame_page(fixture_app_server, "")
    try:
        await _type_into_held(tab, _IN_FRAME_TB, "#tb", "hello")
        assert await eval_js(iid, f"{_IN_FRAME_TB}.value") == "hello"
    finally:
        await close(instance_id=iid)

    iid, tab = await _frame_page(
        fixture_app_server,
        "tb.addEventListener('keydown', () => other.focus());"
        " other.addEventListener('keyup', () => tb.focus());",
    )
    try:
        with pytest.raises(Exception, match="to another element than '#tb'"):
            await _type_into_held(tab, _IN_FRAME_TB, "#tb", "hello")

        assert await eval_js(iid, "window.__d.getElementById('other').value") == "h"
    finally:
        await close(instance_id=iid)


# ---------------------------------------------------------------------------
# The mechanism itself.
# ---------------------------------------------------------------------------


async def test_the_watch_counts_only_trusted_events_and_is_disposed(
    fixture_app_server, tmp_empty_root, close
):
    """What the watch is: a count of the trusted ``beforeinput`` / ``input`` events
    outside the field, that a read clears; a script's own events are not counted, and
    a disposed watch leaves nothing on the world."""
    iid = await _page(fixture_app_server)
    tab = await runtime.browser_manager.get_tab(iid)
    try:
        field = await resolve_element(tab, "#tb")
        await text_entry.take_focus(field)
        await element_focus.arm(field)
        await eval_js(
            iid,
            "(() => { const o = document.getElementById('other');"
            " o.dispatchEvent(new InputEvent('input', {bubbles: true})); return true; })()",
        )
        assert (await element_focus.read(field)).outside == 0, "a script's event"

        await text_entry.press_key(tab, key="h", text="h", virtual_key_code=72)
        first = await element_focus.read(field, drain=False)
        assert first.held and first.outside == 0 and first.inside == 2, first

        other = await resolve_element(tab, "#other")
        await text_entry.take_focus(other)
        await text_entry.press_key(tab, key="i", text="i", virtual_key_code=73)
        assert (await element_focus.read(field, drain=False)).outside == 2
        assert (await element_focus.read(field)).outside == 2
        assert (await element_focus.read(field)).outside == 0, "a read clears it"

        await element_focus.disarm(field)
        await text_entry.press_key(tab, key="j", text="j", virtual_key_code=74)
        assert (await element_focus.read(field)).outside == 0, "disposed: nothing"
    finally:
        await close(instance_id=iid)
