"""T-24641 in a REAL Chrome: the page replaces, or takes the focus from, the field a
text tool resolved.

``type_text`` and ``paste_text`` resolve a field, focus it and send keys, and a key
goes to whatever holds the page's focus. A framework re-render
(``el.replaceWith(el.cloneNode(true))``) leaves the node the tool holds in no
document, where it keeps answering reads and ``focus()`` on it does nothing, so
before the fix, measured on Chrome 152 (headless), with the page replacing ``#tb`` as
the tool focused it:

* another field focused afterwards: the text went into THAT field and the tool said
  the control "may be read-only or disabled";
* the successor focused: the text landed in it on top of the text it already carried
  and the tool still reported failure;
* nothing focused: nothing was typed, same report.

The page triggers the replacement itself, deterministically: a ``focus`` listener on
``#tb`` (the replacement lands between the tool's resolution and its first key), an
``input`` listener (after two keys, or after every key), a ``keydown`` listener. Every
tool call is the product's own code over the real CDP connection; the one seam is the
list of selectors the tools resolve, which only observes.

The contract these pin (the review of the first attempt, 91e29435, is the list):

* before ANY key, a departure is answered by resolving the caller's own selector
  again, and only a successor that holds the focus is cleared or typed into;
* before EVERY key the held node is focused natively (``DOM.focus``) and asked whether
  it holds the focus: text never lands in another field, and "the page replaced it"
  and "another element took the focus" are different sentences;
* once any key is out, the field is never swapped for its successor: the call stops
  and says how many keys went where, a later line or an Enter included.
"""

from __future__ import annotations

import pytest

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    navigate_and_settle,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import dom_handler, element_resolution

pytestmark = integration_pytestmark()

SHAPES = ["other", "successor", "nothing"]

#: ``__ARM__`` is the line that decides WHEN the page replaces ``#tb``.
_PAGE_JS = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<input id="tb" value="old"><input id="other" value="keep-me">');
  const other = document.getElementById('other');
  window.__log = [];
  document.addEventListener('input',
    e => window.__log.push(e.target.id + '=' + e.target.value), true);
  const replace = (el) => {
    const clone = el.cloneNode(true);
    el.replaceWith(clone);
    if ('__SHAPE__' === 'other') other.focus();
    if ('__SHAPE__' === 'successor') clone.focus();
    if ('__SHAPE__' === 'nothing' && document.activeElement) {
      document.activeElement.blur();
    }
    return clone;
  };
  __ARM__
  return true;
})()"""

#: Replace ``#tb`` the first time it takes the focus: before the first key.
_ON_FIRST_FOCUS = """
  let hits = 0;
  const tb = document.getElementById('tb');
  tb.addEventListener('focus', () => { hits += 1; if (hits === 1) replace(tb); });
"""

#: Replace it on EVERY focus, the successor included: a page that never settles.
_ON_EVERY_FOCUS = """
  const arm = (el) => el.addEventListener('focus', () => arm(replace(el)));
  arm(document.getElementById('tb'));
"""

#: Replace it once two characters have gone in: after the first key, mid-line.
_AFTER_TWO_KEYS = """
  const tb = document.getElementById('tb');
  tb.addEventListener('input', () => { if (tb.value.length === 2) replace(tb); });
"""

#: Replace it on the first key's ``keydown``: that key is in flight when it happens.
_ON_KEYDOWN = """
  const tb = document.getElementById('tb');
  tb.addEventListener('keydown', () => replace(tb), {once: true});
"""

#: Replace it after EVERY key (a controlled input that re-mounts on each render).
_ON_EVERY_INPUT = """
  const arm = (el) => el.addEventListener('input', () => arm(replace(el)));
  arm(document.getElementById('tb'));
"""

#: Replace it when Enter goes in: the last key the old field hears.
_ON_ENTER = """
  const tb = document.getElementById('tb');
  tb.addEventListener('keydown', (e) => { if (e.key === 'Enter') replace(tb); });
"""

#: Replace it for a successor that no longer matches ``#tb`` at all.
_RENAMED = """
  const tb = document.getElementById('tb');
  tb.addEventListener('focus', () => {
    const clone = tb.cloneNode(true);
    clone.id = 'renamed';
    tb.replaceWith(clone);
  });
"""

#: The page's own ``focus`` method sends the focus elsewhere (T-24632's shape).
_FOCUS_METHOD_REPLACED = """
  const tb = document.getElementById('tb');
  tb.focus = () => other.focus();
"""

#: A focus listener that hands the focus to the other field: nothing replaced.
_HANDS_FOCUS_AWAY = """
  document.getElementById('tb').addEventListener('focus', () => other.focus());
"""

#: ``#tb`` is replaced on its first focus, and the successor hands the focus away.
_SUCCESSOR_HANDS_FOCUS_AWAY = """
  const tb = document.getElementById('tb');
  tb.addEventListener('focus', () => {
    const clone = tb.cloneNode(true);
    clone.addEventListener('focus', () => other.focus());
    tb.replaceWith(clone);
    other.focus();
  });
"""


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture
def resolutions(monkeypatch):
    """Every selector the tools resolved, in order (observing only)."""
    real = element_resolution.resolve_element
    log: list[str] = []

    async def resolve(tab, selector, *args, **kwargs):
        log.append(selector)
        return await real(tab, selector, *args, **kwargs)

    monkeypatch.setattr(dom_handler, "resolve_element", resolve)
    monkeypatch.setattr(element_resolution, "resolve_element", resolve)
    # the module the typing path re-resolves through
    from stealth_chrome_devtools_mcp.embedded import text_entry

    monkeypatch.setattr(text_entry, "resolve_element", resolve, raising=False)
    return log


async def _page(base: str, arm: str = "", shape: str = "other") -> str:
    iid = (await get_fn("spawn_browser")(headless=True, **sandbox_kwargs()))[
        "instance_id"
    ]
    await navigate_and_settle(iid, f"{base}/interactions.html")
    assert (
        await eval_js(iid, _PAGE_JS.replace("__ARM__", arm).replace("__SHAPE__", shape))
        is True
    )
    return iid


async def _value(iid: str, element_id: str) -> str:
    return await eval_js(iid, f"document.getElementById({element_id!r}).value")


async def _call(tool: str, iid: str, selector: str, text: str, **extra):
    kwargs = {"delay_ms": 0} if tool == "type_text" else {}
    return await get_fn(tool)(
        instance_id=iid, selector=selector, text=text, **kwargs, **extra
    )


async def _ids_that_heard_input(iid: str) -> set[str]:
    log = await eval_js(iid, "window.__log.map(e => e.split('=')[0])")
    return set(log)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
@pytest.mark.parametrize("shape", SHAPES)
async def test_a_field_replaced_before_the_first_key_is_typed_on_its_successor(
    fixture_app_server, tmp_empty_root, resolutions, tool, shape
):
    """The three shapes of the task. RED on 253b15b7, measured: ``other`` answers
    ``hellokeep-me`` (``other``), the successor ``helloold`` (``successor``), nothing is
    typed (``nothing``), and the tool raises "did not change ... may be read-only or
    disabled" for all three. Now the tool re-resolves ONCE, clears and types the
    successor, and no other field is touched."""
    iid = await _page(fixture_app_server, _ON_FIRST_FOCUS, shape)
    try:
        assert await _call(tool, iid, "#tb", "hello") is True

        assert await _value(iid, "tb") == "hello"
        assert await _value(iid, "other") == "keep-me"
        assert await _ids_that_heard_input(iid) == {"tb"}
        assert resolutions == ["#tb", "#tb"], "resolved once, re-resolved once"
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_an_ordinary_field_still_types_correctly(
    fixture_app_server, tmp_empty_root, resolutions, tool
):
    iid = await _page(fixture_app_server)
    try:
        assert await _call(tool, iid, "#tb", "hello") is True

        assert await _value(iid, "tb") == "hello"
        assert await _value(iid, "other") == "keep-me"
        assert resolutions == ["#tb"], "an ordinary field is resolved once"
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_page_that_replaces_the_fields_focus_method_cannot_steer_the_text(
    fixture_app_server, tmp_empty_root, tool
):
    """Review item 1: the focus is the browser's (``DOM.focus``), never the page's
    ``tb.focus()``. RED on 253b15b7, measured: the page's method sent the focus (and
    every key) to ``other``."""
    iid = await _page(fixture_app_server, _FOCUS_METHOD_REPLACED)
    try:
        assert await _call(tool, iid, "#tb", "hello") is True

        assert await _value(iid, "tb") == "hello"
        assert await _value(iid, "other") == "keep-me"
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_field_that_hands_the_focus_away_gets_nothing_and_says_so(
    fixture_app_server, tmp_empty_root, tool
):
    """Review item 1: the field is still there and does not hold the focus (its
    own listener gave it away). RED on 253b15b7: the text went into ``other`` and
    the sentence blamed a read-only or disabled control."""
    iid = await _page(fixture_app_server, _HANDS_FOCUS_AWAY)
    try:
        with pytest.raises(Exception, match="did not take the page's focus") as c:
            await _call(tool, iid, "#tb", "hello")

        message = str(c.value)
        assert "nothing was" in message and "no key or text was sent" in message
        assert "read-only" not in message and "disabled" not in message
        assert await _value(iid, "other") == "keep-me"
        assert await _value(iid, "tb") == "old", "not even cleared"
        assert await eval_js(iid, "window.__log") == []
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_successor_that_hands_the_focus_away_is_not_cleared_or_typed(
    fixture_app_server, tmp_empty_root, resolutions, tool
):
    """Review item 6: the re-resolved field is cleared only after it was verified to
    hold the focus, and nothing else is cleared. The successor here takes the focus
    away from itself, so the tool stops: ``other`` is untouched and neither field
    heard an input event."""
    iid = await _page(fixture_app_server, _SUCCESSOR_HANDS_FOCUS_AWAY)
    try:
        with pytest.raises(Exception, match="did not take the page's focus"):
            await _call(tool, iid, "#tb", "hello")

        assert await _value(iid, "other") == "keep-me"
        assert await _value(iid, "tb") == "old", "the successor was not cleared"
        assert await eval_js(iid, "window.__log") == []
        assert resolutions == ["#tb", "#tb"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("shape", SHAPES)
async def test_a_field_replaced_after_some_keys_is_never_typed_again(
    fixture_app_server, tmp_empty_root, resolutions, shape
):
    """The page replaces ``#tb`` after the second of five keys. RED on 253b15b7,
    measured: the other three keys went wherever the page had put the focus
    (``other`` became ``llokeep-me``, the successor ``llohe``, nothing for
    ``nothing``) and the tool answered ``True`` for all three. Now no key is sent
    after the replacement, nothing is re-typed, and the error says how many went out."""
    iid = await _page(fixture_app_server, _AFTER_TWO_KEYS, shape)
    try:
        with pytest.raises(Exception, match="replaced by the page after 2 of 5") as c:
            await _call("type_text", iid, "#tb", "hello")

        message = str(c.value)
        assert "the other 3 were not sent and nothing was sent twice" in message
        assert "read-only" not in message and "disabled" not in message
        assert "hello" not in message, "the text must not be echoed"
        assert await _value(iid, "other") == "keep-me"
        assert await _value(iid, "tb") == "he", "the successor holds what it carried"
        log = await eval_js(iid, "window.__log")
        assert log == ["tb=h", "tb=he"], f"keys after the replacement: {log}"
        assert resolutions == ["#tb"], "never re-resolved once a key was out"
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_page_that_replaces_the_field_on_keydown_says_what_happened(
    fixture_app_server, tmp_empty_root, resolutions
):
    """Review item 3. The replacement happens while the FIRST key is in flight, so
    that one key goes to the element the page focuses (nothing can stop that key:
    Chrome delivers its text to whatever holds the focus after ``keydown``). RED on
    253b15b7: ``other`` got ``h`` and the tool blamed a read-only or disabled control.
    Now the next key is not sent, the sentence says the page replaced the field and
    that the last key may have reached another field."""
    iid = await _page(fixture_app_server, _ON_KEYDOWN, "other")
    try:
        with pytest.raises(Exception, match="replaced by the page after 1 of 5") as c:
            await _call("type_text", iid, "#tb", "hello")

        message = str(c.value)
        assert "may have reached another field" in message
        assert "read-only" not in message and "disabled" not in message
        landed = await _value(iid, "other")
        assert "keep-me" in landed and len(landed) <= len("keep-me") + 1, landed
        assert await _value(iid, "tb") == ""
        assert len(await eval_js(iid, "window.__log")) <= 1, "one key at most"
        assert resolutions == ["#tb"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_later_line_is_never_typed_into_the_successor_of_a_replaced_field(
    fixture_app_server, tmp_empty_root, resolutions
):
    """Review item 4. The page replaces the field when Enter goes in. RED on
    253b15b7, measured: the second line was typed at the START of the successor
    (``cdold``) and the tool answered ``True``. Now the tool stops after the Enter."""
    iid = await _page(fixture_app_server, _ON_ENTER, "successor")
    try:
        with pytest.raises(Exception, match="replaced by the page after 3 of 5") as c:
            await get_fn("type_text")(
                instance_id=iid,
                selector="#tb",
                text="ab\ncd",
                delay_ms=0,
                parse_newlines=True,
            )

        assert "the other 2 were not sent" in str(c.value)
        assert await _value(iid, "tb") == "ab", "the successor holds what it carried"
        assert await _value(iid, "other") == "keep-me"
        log = await eval_js(iid, "window.__log")
        assert log == ["tb=a", "tb=ab"], f"keys after the replacement: {log}"
        # the caller's resolution, and the one read-only look after the Enter that
        # replaced the field (nothing is sent to what it finds)
        assert resolutions == ["#tb", "#tb"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_page_that_replaces_the_field_on_every_key_fails_with_a_sentence(
    fixture_app_server, tmp_empty_root, resolutions
):
    """Review item 5, decided: a page that replaces its field after EVERY key (a
    controlled input that re-mounts on each render) used to be typed into by
    accident (each key went to the successor the page focused) and now FAILS on the
    second key, with the sentence for a replaced field, rather than typing wherever
    the focus happens to be. One key is all the field heard."""
    iid = await _page(fixture_app_server, _ON_EVERY_INPUT, "successor")
    try:
        with pytest.raises(Exception, match="replaced by the page after 1 of 5") as c:
            await _call("type_text", iid, "#tb", "hello")

        message = str(c.value)
        assert "the other 4 were not sent and nothing was sent twice" in message
        assert "read-only" not in message and "disabled" not in message
        assert await _value(iid, "tb") == "h"
        assert await _value(iid, "other") == "keep-me"
        assert await eval_js(iid, "window.__log") == ["tb=h"]
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_page_that_replaces_the_field_every_time_is_bounded_and_types_nothing(
    fixture_app_server, tmp_empty_root, resolutions, tool
):
    iid = await _page(fixture_app_server, _ON_EVERY_FOCUS, "other")
    try:
        with pytest.raises(Exception, match="before anything was") as c:
            await _call(tool, iid, "#tb", "hello")

        message = str(c.value)
        assert "no key or text was sent to any field" in message
        assert "read-only" not in message and "disabled" not in message
        assert await _value(iid, "other") == "keep-me"
        assert await eval_js(iid, "window.__log") == []
        # the first resolution plus ``_MAX_RESOLVES`` (3) re-resolutions, less the
        # attempt that used the held element
        assert len(resolutions) == element_resolution._MAX_RESOLVES, resolutions
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_field_whose_successor_no_longer_matches_is_refused_not_typed_blind(
    fixture_app_server, tmp_empty_root, resolutions, tool, monkeypatch
):
    """The selector cannot be resolved to the field the page holds now, so the
    tool has nothing it may type into: it raises, and no field is touched."""
    monkeypatch.setattr(element_resolution, "REFIND_SECONDS", 0.2)
    monkeypatch.setattr(
        "stealth_chrome_devtools_mcp.embedded.text_entry.REFIND_SECONDS", 0.2
    )
    iid = await _page(fixture_app_server, _RENAMED, "other")
    try:
        with pytest.raises(Exception, match="nothing matches it now") as c:
            await _call(tool, iid, "#tb", "hello")

        assert "no key or text was sent" in str(c.value)
        assert await _value(iid, "other") == "keep-me"
        assert await _value(iid, "renamed") == "old"
        assert await eval_js(iid, "window.__log") == []
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_child_of_the_focused_editing_host_is_typed_into_through_the_host(
    fixture_app_server, tmp_empty_root
):
    """Focus on a ``contenteditable`` is held by the HOST: ``DOM.focus`` of a child
    answers "Element is not focusable", and the host keeps the focus. That is not a
    lost focus. The host itself is focused and typed into as any field."""
    iid = await _page(fixture_app_server)
    try:
        assert await eval_js(
            iid,
            """(() => { document.body.insertAdjacentHTML('beforeend',
              '<div id="host" contenteditable="true"><p id="child">hi</p></div>');
              const host = document.getElementById('host');
              const child = document.getElementById('child');
              host.focus();
              getSelection().collapse(child.firstChild, 2);
              return true; })()""",
        )

        assert await get_fn("type_text")(
            instance_id=iid, selector="#child", text="!", delay_ms=0, clear_first=False
        )
        assert await eval_js(iid, "document.getElementById('child').textContent") == (
            "hi!"
        )

        assert await get_fn("type_text")(
            instance_id=iid, selector="#host", text="yo", delay_ms=0, clear_first=False
        )
        assert "yo" in await eval_js(iid, "document.getElementById('host').textContent")
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_disabled_field_is_named_as_one_chrome_will_not_focus(
    fixture_app_server, tmp_empty_root, tool
):
    """A control Chrome refuses to focus (``DOM.focus``: "Element is not focusable")
    is now named by that, with the disabled hint the old verdict carried, and nothing
    is sent: the tool used to send every key to whatever held the focus and then say
    the text "did not change"."""
    iid = await _page(fixture_app_server)
    try:
        assert await eval_js(
            iid,
            """(() => { document.body.insertAdjacentHTML('beforeend',
              '<input id="off" disabled value="x">'); return true; })()""",
        )

        with pytest.raises(Exception, match="Element is not focusable") as c:
            await _call(tool, iid, "#off", "hello")

        message = str(c.value)
        assert "did not take the page's focus" in message and "disabled" in message
        assert await _value(iid, "other") == "keep-me"
        assert await _value(iid, "off") == "x"
        assert await eval_js(iid, "window.__log") == []
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ---------------------------------------------------------------------------
# Review of 3a97aca2: the key that moved the focus, the last key, a different
# element behind the selector, and a caret that is not in the field.
#
# RED on 3a97aca2 was measured by running this file against a ``git archive`` export
# of that commit (PYTHONPATH pointing at the export's ``src``); each test says what it
# answered there.
# ---------------------------------------------------------------------------


async def _raw_page(base: str, js: str) -> str:
    iid = (await get_fn("spawn_browser")(headless=True, **sandbox_kwargs()))[
        "instance_id"
    ]
    await navigate_and_settle(iid, f"{base}/interactions.html")
    assert await eval_js(iid, js) is True
    return iid


def _stole_at_most_one_key(other: str, kept: str = "keep-me") -> bool:
    """``other`` is ``kept`` with at most ONE character put into it."""
    return len(other) - len(kept) <= 1 and other.endswith(kept)


_KEYDOWN_STEALS = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<input id="tb" value="old"><input id="other" value="keep-me">');
  const tb = document.getElementById('tb');
  const other = document.getElementById('other');
  tb.addEventListener('keydown', (e) => { if ('__KEY__' === '*' || e.key === '__KEY__') other.focus(); });
  return true;
})()"""


@pytest.mark.parametrize("key", ["*", "h", "o"])
async def test_a_keydown_that_moves_the_focus_costs_one_key_and_stops_the_call(
    fixture_app_server, tmp_empty_root, key
):
    """Review item 1 (HIGH), repros A (every keydown) and B (the first key ``h``, the
    last key ``o``). RED on 3a97aca2, measured: the hook focused the field BEFORE it
    asked, so the focus the last key's handler took was handed back and hidden. A:
    ``other`` held ``s3cret`` and the sentence blamed a read-only or disabled control;
    B (``h``): ``True``, ``other == "hkeep-me"``, ``tb == "ello"``; B (``o``): ``True``,
    ``other == "okeep-me"``. Now at most ONE key's text is elsewhere, the call raises
    and the sentence says which key may have gone astray."""
    iid = await _raw_page(fixture_app_server, _KEYDOWN_STEALS.replace("__KEY__", key))
    try:
        text = "s3cret" if key == "*" else "hello"
        with pytest.raises(Exception) as c:
            await _call("type_text", iid, "#tb", text)

        message = str(c.value)
        assert "no longer held the focus" in message, message
        assert "may have reached another element" in message
        assert "read-only" not in message
        assert text not in message
        other = await _value(iid, "other")
        assert _stole_at_most_one_key(other), other
        assert len(other) == len("keep-me") + 1, "the one key that moved the focus"
        if key == "*":
            assert await _value(iid, "tb") == ""
    finally:
        await get_fn("close_instance")(instance_id=iid)


_ENTER_STEALS = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<textarea id="tb"></textarea><textarea id="other"></textarea>');
  const tb = document.getElementById('tb');
  const other = document.getElementById('other');
  tb.addEventListener('keydown', (e) => { if (e.key === 'Enter') other.focus(); });
  return true;
})()"""


async def test_an_enter_that_moves_the_focus_stops_the_call_before_the_next_line(
    fixture_app_server, tmp_empty_root
):
    """Review item 1, repro C. RED on 3a97aca2, measured: ``True`` with
    ``other == "\\n"`` (the Enter went to the other field and the next line was typed
    on top of the refocused one). Now the Enter is the one key elsewhere, the call
    raises and the second line is never typed."""
    iid = await _raw_page(fixture_app_server, _ENTER_STEALS)
    try:
        with pytest.raises(Exception, match="may have reached another element"):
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
        await get_fn("close_instance")(instance_id=iid)


_LAST_KEY_REPLACES = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<input id="tb" value="old"><input id="other" value="keep-me">');
  const tb = document.getElementById('tb');
  const other = document.getElementById('other');
  tb.addEventListener('keydown', (e) => {
    if (e.key === 'o') {
      const clone = tb.cloneNode(true);
      clone.value = tb.value;
      tb.replaceWith(clone);
      other.focus();
    }
  });
  return true;
})()"""


async def test_a_field_replaced_by_the_last_key_is_never_reported_as_success(
    fixture_app_server, tmp_empty_root, resolutions
):
    """Review item 2 (MEDIUM). RED on 3a97aca2, measured: ``True`` with
    ``other == "okeep-me"``, because nothing asked after the last key. Now the held
    node must still be connected and hold the focus after the last key, and the call
    raises with the "replaced by the page after 5 of 5" sentence."""
    iid = await _raw_page(fixture_app_server, _LAST_KEY_REPLACES)
    try:
        with pytest.raises(Exception, match=r"replaced by the page after 5 of 5"):
            await _call("type_text", iid, "#tb", "hello")

        assert _stole_at_most_one_key(await _value(iid, "other"))
        # the one extra resolution is the read-only look at the successor; nothing is
        # typed into it, so it holds only what the page carried over (4 of 5 keys)
        assert resolutions == ["#tb", "#tb"]
        assert await _value(iid, "tb") == "hell"
    finally:
        await get_fn("close_instance")(instance_id=iid)


_ENTER_SUBMITS = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<form id="fm"><input id="tb"></form>');
  document.getElementById('fm').addEventListener('submit', (e) => {
    e.preventDefault();
    document.getElementById('fm').replaceWith(document.createElement('main'));
  });
  return true;
})()"""


async def test_an_enter_that_removes_the_form_is_a_submit_not_a_failure(
    fixture_app_server, tmp_empty_root
):
    """The control of item 2: an Enter may submit and take the page (or the form)
    away, which is what it is for, so the node being gone after the LAST Enter is not
    a departure."""
    iid = await _raw_page(fixture_app_server, _ENTER_SUBMITS)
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
        assert await eval_js(iid, "document.getElementById('tb') === null")
    finally:
        await get_fn("close_instance")(instance_id=iid)


_MANY_APPENDS = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<form id="fm"><input class="f" id="one" value="1"><input class="f" id="two" value="2"></form>');
  const one = document.getElementById('one');
  one.addEventListener('focus', () => {
    const clone = one.cloneNode(true);
    clone.id = 'one-new';
    one.remove();
    document.getElementById('fm').appendChild(clone);
  }, {once: true});
  return true;
})()"""


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_successor_that_is_a_different_element_is_refused(
    fixture_app_server, tmp_empty_root, tool
):
    """Review item 3 (LOW-MEDIUM). RED on 3a97aca2, measured: ``True`` with
    ``#two == "pw"``: ``.f`` named the first of two fields, the page removed it and
    the selector now named the other one. A successor whose tag, ``type``, ``name`` or
    ``id`` differ from what was resolved is not the field that was meant."""
    iid = await _raw_page(fixture_app_server, _MANY_APPENDS)
    try:
        with pytest.raises(Exception, match="left the page, or the page replaced it"):
            await _call(tool, iid, ".f", "pw")

        assert await _value(iid, "two") == "2"
        assert await _value(iid, "one-new") == "1"
    finally:
        await get_fn("close_instance")(instance_id=iid)


_MANY_SAME = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<form id="fm"><input class="f" id="one" value="1"><input class="f" id="two" value="2"></form>');
  const one = document.getElementById('one');
  one.addEventListener('focus', () => one.replaceWith(one.cloneNode(true)), {once: true});
  return true;
})()"""


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_successor_that_looks_like_the_field_is_accepted(
    fixture_app_server, tmp_empty_root, tool
):
    iid = await _raw_page(fixture_app_server, _MANY_SAME)
    try:
        assert await _call(tool, iid, ".f", "pw") is True

        assert await _value(iid, "one") == "pw"
        assert await _value(iid, "two") == "2"
    finally:
        await get_fn("close_instance")(instance_id=iid)


_EDITABLE = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<div id="host" contenteditable="true"><p id="a">aa</p><p id="b">bb</p></div>');
  const host = document.getElementById('host');
  host.focus();
  getSelection().collapse(document.getElementById('__CARET__').firstChild, 2);
  return true;
})()"""


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_child_of_an_editing_host_is_not_typed_into_with_the_caret_elsewhere(
    fixture_app_server, tmp_empty_root, tool
):
    """Review item 4 (LOW). RED on 3a97aca2, measured: ``#b == "bbX"``: the host held
    the focus, so every child counted as held, and the keys landed where the caret was
    (in the sibling). Now the child holds the focus only while the caret is inside it,
    and the call refuses instead of typing elsewhere."""
    iid = await _raw_page(fixture_app_server, _EDITABLE.replace("__CARET__", "b"))
    try:
        with pytest.raises(
            Exception, match="the caret is in another part of the editor"
        ) as c:
            await _call(tool, iid, "#a", "X", clear_first=False)

        assert "did not take the page's focus" in str(c.value)
        assert "disabled" not in str(c.value)

        assert await eval_js(iid, "document.getElementById('a').textContent") == "aa"
        assert await eval_js(iid, "document.getElementById('b').textContent") == "bb"
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_a_child_of_an_editing_host_with_the_caret_in_it_is_typed_into(
    fixture_app_server, tmp_empty_root, tool
):
    iid = await _raw_page(fixture_app_server, _EDITABLE.replace("__CARET__", "a"))
    try:
        assert await _call(tool, iid, "#a", "X", clear_first=False) is True

        assert await eval_js(iid, "document.getElementById('a').textContent") == "aaX"
        assert await eval_js(iid, "document.getElementById('b').textContent") == "bb"
    finally:
        await get_fn("close_instance")(instance_id=iid)


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_the_editing_host_itself_is_typed_into(
    fixture_app_server, tmp_empty_root, tool
):
    iid = await _raw_page(fixture_app_server, _EDITABLE.replace("__CARET__", "b"))
    try:
        assert await _call(tool, iid, "#host", "X", clear_first=False) is True

        assert (
            await eval_js(iid, "document.getElementById('host').textContent")
        ).count("X") == 1
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ---------------------------------------------------------------------------
# Round 2 (review of 1fde75c6): the last key's successor must be a NEW node that
# holds exactly what was typed; an Enter that replaces the field; and the limit.
# RED on 1fde75c6 measured as above (a ``git archive`` export, PYTHONPATH on its src).
# ---------------------------------------------------------------------------

_TWO_FORMS = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<form id="login"><input name="q" value=""></form>' +
    '<form id="search" action="/elsewhere"><input name="q" value=""></form>');
  const a = document.querySelector('#login input');
  const b = document.querySelector('#search input');
  a.addEventListener('keydown', (e) => { if (e.key === 'o') { a.remove(); b.focus(); } });
  return true;
})()"""


async def test_a_field_that_was_already_on_the_page_is_not_the_successor_of_the_last_key(
    fixture_app_server, tmp_empty_root
):
    """Round 2, 1a. RED on 1fde75c6, measured: ``True`` with the OTHER form's field
    holding ``o``: the selector matched both inputs, the first was removed on the last
    key and the second (same look, focused) was accepted as its re-mount. Now every
    element the selector matched when the call began is recorded, and none of them can
    be a successor."""
    iid = await _raw_page(fixture_app_server, _TWO_FORMS)
    try:
        with pytest.raises(Exception, match=r"replaced by the page after 5 of 5"):
            await _call("type_text", iid, "input[name=q]", "hello")

        search = await eval_js(iid, "document.querySelector('#search input').value")
        assert len(search) <= 1, search
    finally:
        await get_fn("close_instance")(instance_id=iid)


_LAST_KEY_CLONE = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<input id="tb" value="old"><input id="other" value="keep-me">');
  const tb = document.getElementById('tb');
  tb.addEventListener('keydown', (e) => { if (e.key === 'o') {
    if (__DROP__) e.preventDefault();
    const clone = tb.cloneNode(true);
    clone.value = tb.value;
    tb.replaceWith(clone);
    clone.focus();
  } });
  return true;
})()"""


@pytest.mark.parametrize("drop", ["false", "true"])
async def test_a_same_look_clone_that_holds_the_wrong_text_is_not_a_success(
    fixture_app_server, tmp_empty_root, drop
):
    """Round 2, 1b (``drop=false``) and 1c (``true``: the last key is cancelled).
    RED on 1fde75c6, measured: ``True`` with ``ohell`` (1b) and ``hell`` (1c) in the
    clone. A re-mounted field is accepted after the last key only when it holds
    exactly what the baseline plus the text makes."""
    iid = await _raw_page(fixture_app_server, _LAST_KEY_CLONE.replace("__DROP__", drop))
    try:
        with pytest.raises(Exception, match=r"replaced by the page after 5 of 5"):
            await _call("type_text", iid, "#tb", "hello")
    finally:
        await get_fn("close_instance")(instance_id=iid)


_IDENTICAL = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<form id="fm"><input class="f" value="1"><input class="f" value="2"></form>');
  const one = document.querySelector('.f');
  one.addEventListener('focus', () => {
    const clone = one.cloneNode(true);
    clone.setAttribute('value', '1');
    one.remove();
    document.getElementById('fm').appendChild(clone);
  }, {once: true});
  return true;
})()"""


@pytest.mark.parametrize("tool", ["type_text", "paste_text"])
async def test_identical_looking_fields_the_second_is_not_the_successor_of_the_first(
    fixture_app_server, tmp_empty_root, tool
):
    """Round 2, item 2. RED on 1fde75c6, measured: ``True`` with the PRE-EXISTING
    second field holding ``pw``: the two fields have one fingerprint, so the
    fingerprint alone could not tell them apart; their backend node ids can."""
    iid = await _raw_page(fixture_app_server, _IDENTICAL)
    try:
        with pytest.raises(Exception, match="left the page, or the page replaced it"):
            await _call(tool, iid, ".f", "pw")

        values = await eval_js(
            iid, "[...document.querySelectorAll('.f')].map(e => e.value).join(',')"
        )
        assert values == "2,1", values
    finally:
        await get_fn("close_instance")(instance_id=iid)


_ENTER_REPLACES_AND_STEALS = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<textarea id="tb"></textarea><textarea id="other"></textarea>');
  const tb = document.getElementById('tb');
  const other = document.getElementById('other');
  tb.addEventListener('keydown', (e) => { if (e.key === 'Enter') {
    const clone = tb.cloneNode(true);
    clone.value = tb.value;
    tb.replaceWith(clone);
    other.focus();
  } });
  return true;
})()"""


async def test_an_enter_that_replaces_the_field_and_focuses_another_is_not_a_submit(
    fixture_app_server, tmp_empty_root
):
    """Round 2, item 3. RED on 1fde75c6, measured: ``True`` with ``other == "\\n"``:
    after an Enter a field that is gone was always taken for a submit. Now it is one
    only when the page holds the focus on nothing in particular (or the selector names
    a new node that holds it); here another field holds it."""
    iid = await _raw_page(fixture_app_server, _ENTER_REPLACES_AND_STEALS)
    try:
        with pytest.raises(Exception, match=r"replaced by the page after 3 of 3"):
            await get_fn("type_text")(
                instance_id=iid,
                selector="#tb",
                text="ab\n",
                delay_ms=0,
                parse_newlines=True,
            )

        assert await _value(iid, "other") == "\n"
    finally:
        await get_fn("close_instance")(instance_id=iid)


_STEAL_AND_RESTORE = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<input id="tb" value="old"><input id="other" value="">');
  const tb = document.getElementById('tb');
  const other = document.getElementById('other');
  tb.addEventListener('keydown', (e) => { if (__COND__) other.focus(); });
  other.addEventListener('keyup', () => tb.focus());
  return true;
})()"""


async def test_known_limit_t24804_every_key_moved_away_and_back_is_not_detected_but_not_true(
    fixture_app_server, tmp_empty_root
):
    """KNOWN LIMIT (T-24804, open): a page that moves the focus away on ``keydown`` and
    back on ``keyup`` is not detected by the per-key checks (each one finds the field
    focused), and every key's text goes to the other element. Measured: when EVERY key
    does it the field is unchanged, so the final verification raises, and the sentence
    no longer blames a read-only or disabled control without evidence: it says the
    text did not arrive in the field and may have gone elsewhere. This test documents
    that; when T-24804 detects it earlier, the sentence it pins will change."""
    iid = await _raw_page(
        fixture_app_server, _STEAL_AND_RESTORE.replace("__COND__", "true")
    )
    try:
        with pytest.raises(Exception, match="may have gone to another element") as c:
            await _call("type_text", iid, "#tb", "hello")

        assert "did not arrive in the field" in str(c.value)
        assert await _value(iid, "other") == "hello", "the text went elsewhere"
        assert await _value(iid, "tb") == ""
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_known_limit_t24804_one_key_moved_away_and_back_can_still_return_true(
    fixture_app_server, tmp_empty_root
):
    """KNOWN LIMIT (T-24804, open), stated as it is: when only SOME keys do it the
    field's value changes (by the others), the verification passes, and the call
    returns ``True`` although one key's text is in the other field. Documented, not
    endorsed: it is the one case this change does not close."""
    iid = await _raw_page(
        fixture_app_server, _STEAL_AND_RESTORE.replace("__COND__", "e.key === 'h'")
    )
    try:
        assert await _call("type_text", iid, "#tb", "hello") is True

        assert await _value(iid, "other") == "h"
        assert await _value(iid, "tb") == "ello"
    finally:
        await get_fn("close_instance")(instance_id=iid)


# ---------------------------------------------------------------------------
# Round 3 (review of 19403301): a single-page-app submit is a success, not a failure;
# a mask that re-mounts on the last key gets its own sentence.
# RED on 19403301 measured as above (a ``git archive`` export, PYTHONPATH on its src).
# ---------------------------------------------------------------------------

_SPA_SUBMIT = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<form id="fm"><input id="q" name="q"></form>');
  window.__submits = 0;
  document.getElementById('fm').addEventListener('submit', (e) => {
    e.preventDefault();
    window.__submits += 1;
    document.getElementById('fm').remove();
    __FOCUS__
  });
  return true;
})()"""

_FOCUS_HEADING = (
    "const h = document.createElement('h1'); h.tabIndex = -1; h.id = 'res';"
    " h.textContent = 'Results'; document.body.appendChild(h); h.focus();"
)
_FOCUS_LINK = (
    "const a = document.createElement('a'); a.href = '#r'; a.id = 'res';"
    " a.textContent = 'first result'; document.body.appendChild(a); a.focus();"
)


@pytest.mark.parametrize(
    "focus", [_FOCUS_HEADING, _FOCUS_LINK, ""], ids=["heading", "link", "body"]
)
async def test_a_submit_that_removes_the_form_and_focuses_a_non_editor_is_a_success(
    fixture_app_server, tmp_empty_root, focus
):
    """Round 3, item 1. RED on 19403301, measured for the heading and the link: the
    call raised "replaced by the page after 6 of 6 ... may have reached another field"
    after ONE submit, which a caller then retries. After an Enter a field that left is
    a submit whenever what holds the focus does not take typed text (a heading, a link,
    the body), not only when nothing does."""
    iid = await _raw_page(fixture_app_server, _SPA_SUBMIT.replace("__FOCUS__", focus))
    try:
        assert (
            await get_fn("type_text")(
                instance_id=iid,
                selector="#q",
                text="query\n",
                delay_ms=0,
                parse_newlines=True,
            )
            is True
        )
        assert await eval_js(iid, "window.__submits") == 1
    finally:
        await get_fn("close_instance")(instance_id=iid)


_MASK_REMOUNT = """(() => {
  document.body.insertAdjacentHTML('beforeend', '<div id="w"><input id="ph"></div>');
  const fmt = (v) => {
    const d = v.replace(/\\D/g, '');
    return d.length > 3 ? '(' + d.slice(0, 3) + ') ' + d.slice(3) : d;
  };
  const arm = (el) => el.addEventListener('input', () => {
    el.value = fmt(el.value);
    if (el.value.replace(/\\D/g, '').length === 5) {
      const clone = el.cloneNode(true);
      clone.value = el.value;
      el.replaceWith(clone);
      clone.focus();
      arm(clone);
    }
  });
  arm(document.getElementById('ph'));
  return true;
})()"""


async def test_a_mask_that_re_mounts_the_field_on_the_last_key_has_its_own_sentence(
    fixture_app_server, tmp_empty_root
):
    """Round 3, item 2. The successor holds the focus and holds ``(514) 55``, which is
    not baseline plus text: it fails safe, but the sentence no longer claims the text
    may be in another field (it is not): the page replaced the field on the last key and
    its content could not be confirmed as the typed text. KNOWN LIMIT: a legitimate
    mask that re-mounts on the last key is refused."""
    iid = await _raw_page(fixture_app_server, _MASK_REMOUNT)
    try:
        with pytest.raises(
            Exception,
            match=r"replaced by the page after 5 of 5.*could not be confirmed",
        ) as c:
            await _call("type_text", iid, "#ph", "51455")

        assert "another field" not in str(c.value)
        assert await _value(iid, "ph") == "(514) 55"
    finally:
        await get_fn("close_instance")(instance_id=iid)
