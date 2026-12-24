"""A captcha checkbox that is IN the page, not in a provider's iframe.

``captcha_clicker`` finds Turnstile, reCAPTCHA and hCaptcha as provider iframes. Some
sites ship their own widget instead (Porkbun's "Pork Captcha": a plain
``<div role="checkbox" aria-label="I'm not a robot ...">`` in the login form, no iframe
and no known provider). It never matched anything, so ``get_captcha_status`` said
active, clicks ``[]``, and the widget sat there; one trusted click on its box passes it.

This module is the part of the clicker that finds such a box and says what became of
the click. It adds NO loop and NO click of its own: its answers are ``CaptchaHit``s
(``type`` ``checkbox``, or ``rule``) that the clicker's one scan, due-timer, hit test
and press treat as it treats a provider's.

**What it clicks (``checkbox``).** A box that is all of: a native
``<input type=checkbox>`` or a ``role="checkbox"`` element with ``aria-checked``
``true``/``false``; visible (a box of 8-400 x 8-120 px, not ``display: none``, not
``visibility: hidden``, not transparent) and enabled; whose accessible name (its
``aria-label``, ``aria-labelledby``, its ``<label>``, its ``title`` or, for a bare box,
the small text beside it) says it is a human check -- ``HUMAN_PHRASES``, in English,
French, Spanish and German. A box that is already checked is a hit the clicker leaves
alone and uses to learn a click passed. "Remember me", "I agree to the terms" and a
newsletter box say none of that, so none is touched; nor is anything hidden, empty,
disabled, checked or the size of a page. The page and its SAME-ORIGIN frames are
searched; a frame of another origin cannot be read from the page, which is all a
provider's frame is (those keep their own handling in ``captcha_clicker``).

**What it clicks (``rule``).** The first visible element a user's own
``captcha-rules.json`` entry (``captcha_rules``) matches on a page of its host.

**What became of a click** (``judge``, the click record's ``state``): ``pending`` until
a later scan reads the box. ``solved``: it is checked (a rule: checked, disabled, or
gone from the page). ``unsolved``: still unchecked ``RETRY_AFTER`` seconds after the
click, when the clicker clicks again. ``unknown``: the box left the page after the
click (a navigation or a re-render: nothing says it passed), and every provider widget
until its response token is read. Never guessed.

**How it looks.** In the package's isolated world of the page's main frame
(``page_natives``: the page cannot steer an answer or see the script), through ONE
``Runtime.evaluate`` of a script that returns the geometry and the names. A script
that matches the phrases is only the FIRST filter (the page may hold hundreds of
checkboxes); ``is_human_check`` decides. A box is told apart across scans by its
document, its frame and its name, not by the element: a page that re-renders its widget
after a click must not get five fresh clicks.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import unicodedata
from collections import Counter
from typing import TYPE_CHECKING, Protocol, cast
from urllib.parse import urlsplit

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import (
    captcha_rules,
    click_target,
    page_natives,
)
from stealth_chrome_devtools_mcp.embedded.captcha_geometry import CaptchaHit
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping

    from nodriver import Tab

CHECKBOX = "checkbox"
RULE = "rule"
#: The kinds of ``CaptchaHit`` this module makes.
TYPES = (CHECKBOX, RULE)

#: The click record's ``state``.
PENDING, SOLVED, UNSOLVED, UNKNOWN = "pending", "solved", "unsolved", "unknown"

#: A box is clicked once its page has settled this long, and again when still
#: unchecked this long after a click (the clicker's own timers, by ``kind``).
FIRST_CLICK_AGE: dict[str, float] = {CHECKBOX: 0.5, RULE: 0.5}
RETRY_AFTER: dict[str, float] = {CHECKBOX: 6.0, RULE: 6.0}

#: THE one list of what a human-check box may call itself, lower case with a straight
#: apostrophe (``normalize``): matched as whole words in the box's accessible name.
HUMAN_PHRASES: tuple[str, ...] = (
    # English
    "not a robot",
    "not a bot",
    "i am human",
    "i'm human",
    "i am a human",
    "i'm a human",
    "verify you are human",
    "verify you're human",
    "verify that you are human",
    "verify that you're human",
    "confirm you are human",
    "confirm you're human",
    "confirm that you are human",
    "confirm that you're human",
    "prove you are human",
    "prove you're human",
    "are you human",
    "human verification",
    # French
    "je ne suis pas un robot",
    "je ne suis pas un bot",
    "je suis humain",
    "je suis un humain",
    "je suis un être humain",
    "que vous êtes humain",
    "que vous êtes un humain",
    "que vous êtes un être humain",
    "vérification humaine",
    # Spanish
    "no soy un robot",
    "no soy un bot",
    "soy humano",
    "que eres humano",
    "que es humano",
    "verificación humana",
    # German
    "ich bin kein roboter",
    "ich bin kein robot",
    "ich bin kein bot",
    "ich bin ein mensch",
    "dass sie ein mensch sind",
    "dass du ein mensch bist",
    "dass sie kein roboter sind",
    "menschliche verifizierung",
)

_APOSTROPHES = re.compile("[\u2018\u2019\u02bc`\u00b4]")
_SPACES = re.compile(r"\s+")
_PHRASES = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(p) for p in HUMAN_PHRASES) + r")(?!\w)"
)

#: A box's size in px: smaller is a pixel, larger is not a box.
MIN_SIDE, MAX_WIDTH, MAX_HEIGHT = 8, 400, 120


def normalize(text: str) -> str:
    """*text* as ``HUMAN_PHRASES`` are written: composed, lower case, one straight
    apostrophe, single spaces. (The script's first filter does the same.)"""
    text = unicodedata.normalize("NFC", text).lower()
    return _SPACES.sub(" ", _APOSTROPHES.sub("'", text)).strip()


def is_human_check(names: Iterable[str]) -> bool:
    """Whether any of a box's *names* says "I'm not a robot" (whole words only:
    "I am human resources" is not "I am human")."""
    return any(_PHRASES.search(normalize(name)) for name in names)


#: What the page-side scripts ask a node through: ``page_natives``' pristine accessors
#: (the isolated world's own), and the registry that gives an element an id that
#: outlives one scan (``lands_on`` finds it again by it).
_COMMON_JS = (
    page_natives.NATIVE_JS
    + click_target.CONNECTIVITY_JS
    + """
const nodeType = native(Node, 'nodeType');
const parent = native(Node, 'parentNode');
const text = native(Node, 'textContent');
const ownerDoc = native(Node, 'ownerDocument');
const tag = native(Element, 'localName');
const attr = native(Element, 'getAttribute');
const hasAttr = native(Element, 'hasAttribute');
const closest = native(Element, 'closest');
const getBox = native(Element, 'getBoundingClientRect');
const clientLeft = native(Element, 'clientLeft');
const clientTop = native(Element, 'clientTop');
const docUrl = native(Document, 'URL');
const byId = native(Document, 'getElementById');
const queryAll = native(Document, 'querySelectorAll');
const elementFromPoint = native(Document, 'elementFromPoint');
const frameDoc = native(HTMLIFrameElement, 'contentDocument');
const inputType = native(HTMLInputElement, 'type');
const inputChecked = native(HTMLInputElement, 'checked');
const inputDisabled = native(HTMLInputElement, 'disabled');
const inputLabels = native(HTMLInputElement, 'labels');
const innerText = native(HTMLElement, 'innerText');
const styleValue = native(CSSStyleDeclaration, 'getPropertyValue');
const reg = (globalThis.__stealthCaptcha ??= {
  token: Math.random().toString(36).slice(2, 8), next: 1,
  ids: new WeakMap(), refs: new Map(),
});
const idOf = (el) => {
  let id = reg.ids.get(el);
  if (id === undefined) {
    id = reg.token + ':' + reg.next++;
    reg.ids.set(el, id);
    reg.refs.set(id, new WeakRef(el));
    if (reg.refs.size > 300) {
      for (const [key, ref] of reg.refs) if (!ref.deref()) reg.refs.delete(key);
    }
  }
  return id;
};
const isCheckbox = (el) =>
  tag.call(el) === 'input' && inputType.call(el) === 'checkbox';
// Not to be clicked: checked, or disabled (a rule's own "it worked" marks too).
const isDone = (el) =>
  attr.call(el, 'aria-checked') === 'true' || attr.call(el, 'aria-disabled') === 'true'
  || hasAttr.call(el, 'disabled') || (isCheckbox(el) && inputChecked.call(el));
const shown = (el) => {
  for (let n = el, depth = 0; n && depth < 40; n = parent.call(n), depth += 1) {
    if (nodeType.call(n) !== 1) break;
    const style = getComputedStyle(n);
    if (styleValue.call(style, 'display') === 'none') return false;
    if (n === el && styleValue.call(style, 'visibility') !== 'visible') return false;
    if (parseFloat(styleValue.call(style, 'opacity')) < 0.05) return false;
  }
  return true;
};
const boxOf = (el, ox, oy) => {
  const r = getBox.call(el);
  return {x: r.left + ox, y: r.top + oy, w: r.width, h: r.height};
};
"""
)

#: Every page and same-origin frame of the tab, and where each sits in the viewport.
_DOCS_JS = """
const docs = [];
const gather = (doc, ox, oy, depth) => {
  if (docs.length >= 10) return;
  docs.push({doc, ox, oy});
  if (depth >= 3) return;
  for (const frame of queryAll.call(doc, 'iframe')) {
    let inner = null;
    try { inner = frameDoc.call(frame); } catch (e) { inner = null; }
    if (!inner || !shown(frame)) continue;
    const r = getBox.call(frame);
    gather(inner, ox + r.left + clientLeft.call(frame),
           oy + r.top + clientTop.call(frame), depth + 1);
  }
};
gather(document, 0, 0, 0);
"""

#: ``/*stealth-captcha:finder*/``: the first words, which a test double reads.
FINDER_JS = (
    "/*stealth-captcha:finder*/(() => {\nconst ARGS = __ARGS__;"
    + _COMMON_JS
    + _DOCS_JS
    + r"""
const norm = (s) => s.normalize('NFC').toLowerCase()
  .replace(/[\u2018\u2019\u02bc`\u00b4]/g, "'").replace(/\s+/g, ' ').trim();
const wanted = (names) => names.some((name) => {
  const t = norm(name);
  return ARGS.phrases.some((phrase) => t.includes(phrase));
});
const namesOf = (el) => {
  const out = [];
  const add = (s) => {
    s = (s || '').replace(/\s+/g, ' ').trim();
    if (s) out.push(s.slice(0, 160));
  };
  add(attr.call(el, 'aria-label'));
  const by = attr.call(el, 'aria-labelledby');
  if (by) {
    for (const id of by.split(/\s+/)) {
      const target = byId.call(ownerDoc.call(el), id);
      if (target) add(text.call(target));
    }
  }
  if (isCheckbox(el)) {
    for (const label of inputLabels.call(el)) add(text.call(label));
  } else {
    const label = closest.call(el, 'label');
    if (label) add(text.call(label));
  }
  add(attr.call(el, 'title'));
  // The small text beside a bare box: the nearest container that has any.
  for (let n = parent.call(el), depth = 0; n && depth < 4 && nodeType.call(n) === 1;
       n = parent.call(n), depth += 1) {
    let own = '';
    try {
      own = (innerText.call(n) || '').replace(/\s+/g, ' ').trim();
    } catch (e) {
      own = '';
    }
    if (own) {
      if (own.length <= 100) add(own);
      break;
    }
  }
  return out;
};
const boxes = [];
if (ARGS.phrases.length) {
  for (const {doc, ox, oy} of docs) {
    for (const el of queryAll.call(doc, 'input[type="checkbox"], [role="checkbox"]')) {
      if (boxes.length >= 40) break;
      const state = isCheckbox(el)
        ? String(inputChecked.call(el)) : attr.call(el, 'aria-checked');
      if (state !== 'true' && state !== 'false') continue;
      if (attr.call(el, 'aria-disabled') === 'true') continue;
      if (hasAttr.call(el, 'disabled')) continue;
      const b = boxOf(el, ox, oy);
      if (b.w < ARGS.min || b.h < ARGS.min) continue;
      if (b.w > ARGS.maxw || b.h > ARGS.maxh) continue;
      const names = namesOf(el);
      if (!wanted(names) || !shown(el)) continue;
      boxes.push({id: idOf(el), x: b.x, y: b.y, w: b.w, h: b.h,
                  checked: state === 'true', names, href: docUrl.call(doc)});
    }
  }
}
const rules = [];
const errors = [];
for (const rule of ARGS.rules) {
  let found = null;
  try {
    search: for (const {doc, ox, oy} of docs) {
      for (const el of queryAll.call(doc, rule.selector)) {
        const b = boxOf(el, ox, oy);
        if (b.w < 4 || b.h < 4 || !shown(el)) continue;
        found = {rule: rule.i, id: idOf(el), x: b.x, y: b.y, w: b.w, h: b.h,
                 done: isDone(el), href: docUrl.call(doc)};
        break search;
      }
    }
  } catch (e) {
    errors.push({rule: rule.i, message: String((e && e.message) || e).slice(0, 160)});
  }
  if (found) rules.push(found);
}
return {token: reg.token, host: location.hostname, vw: innerWidth, vh: innerHeight,
        boxes, rules, errors};
})()"""
)

#: Whether a press at ``(x, y)`` (viewport px) reaches element ``id`` and it is still
#: there, not checked and not disabled; through same-origin frames.
LANDS_JS = (
    "/*stealth-captcha:lands*/(() => {\nconst ARGS = __ARGS__;"
    + _COMMON_JS
    + r"""
const ref = reg.refs.get(ARGS.id);
const el = ref ? ref.deref() : null;
if (!el || connectivity(el) !== __YES__ || isDone(el)) return false;
let x = ARGS.x;
let y = ARGS.y;
let hit = elementFromPoint.call(document, x, y);
for (let depth = 0; hit && tag.call(hit) === 'iframe' && depth < 4; depth += 1) {
  let inner = null;
  try { inner = frameDoc.call(hit); } catch (e) { inner = null; }
  if (!inner) break;
  const r = getBox.call(hit);
  x -= r.left + clientLeft.call(hit);
  y -= r.top + clientTop.call(hit);
  const deeper = elementFromPoint.call(inner, x, y);
  if (!deeper) break;
  hit = deeper;
}
for (let n = hit; n; n = parent.call(n)) if (n === el) return true;
return false;
})()""".replace("__YES__", json.dumps(click_target.CONNECTED_YES))
)

#: How long one command of this module may take (the clicker's ``SEND_TIMEOUT``).
CALL_WAIT = 5.0

#: Rule selectors the page refused, so each is named once, not on every scan.
_reported: set[tuple[str, str]] = set()

Record = dict[str, object]


def _records(value: object) -> list[Record]:
    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def _number(record: Record, key: str) -> float:
    value = record.get(key)
    return float(value) if isinstance(value, int | float) else 0.0


async def _evaluate(
    tab: Tab,
    send: Callable[..., Awaitable[object]],
    source: str,
    args: Mapping[str, object],
) -> Record | bool | None:
    """*source*'s answer in the isolated world of the tab's main frame (the main
    frame's id is its target's: Chrome names them alike); None when it threw."""
    target = getattr(getattr(tab, "target", None), "target_id", None)
    if target is None:
        return None
    async with asyncio.timeout(CALL_WAIT):
        context = await page_natives.frame_world(tab, cdp.page.FrameId(str(target)))
    answer, thrown = cast(
        "tuple[cdp.runtime.RemoteObject, cdp.runtime.ExceptionDetails | None]",
        await send(
            tab,
            cdp.runtime.evaluate(
                source.replace("__ARGS__", json.dumps(args)),
                context_id=context,
                return_by_value=True,
                silent=True,
            ),
        ),
    )
    value = answer.value
    if thrown is not None or not isinstance(value, dict | bool):
        return None
    return cast("Record | bool", value)


def _where(href: str) -> str:
    """A document's address without its query and fragment (they carry tokens)."""
    parts = urlsplit(href)
    return f"{parts.scheme}://{parts.netloc}{parts.path}" if parts.scheme else href


def _key(kind: str, token: str, href: str, name: str, seen: Counter[str]) -> str:
    """What tells this box from every other and from itself on the page's next
    document: the document's token, its address, its name; and which of the boxes
    that share all three it is."""
    digest = hashlib.sha1(f"{token}|{href}|{name}".encode(), usedforsecurity=False)
    base = f"{kind}:{digest.hexdigest()[:10]}"
    seen[base] += 1
    return f"{base}#{seen[base]}"


def _hit(kind: str, key: str, label: str, found: Record, root: Record) -> CaptchaHit:
    return CaptchaHit(
        type=kind,
        frame_id=key,
        iframe_x=_number(found, "x"),
        iframe_y=_number(found, "y"),
        iframe_width=_number(found, "w"),
        iframe_height=_number(found, "h"),
        src=_where(str(found.get("href", ""))),
        already_checked=bool(found.get("checked", found.get("done", False))),
        viewport_width=_number(root, "vw"),
        viewport_height=_number(root, "vh"),
        label=label,
        target=str(found.get("id", "")),
    )


async def find(tab: Tab, send: Callable[..., Awaitable[object]]) -> list[CaptchaHit]:
    """Every human-check box on *tab*'s page and same-origin frames (checked ones
    too: a click that passed is read from them) and every element a rules-file
    entry names. A failing command raises: ``captcha_clicker.scan`` decides which
    ones are fatal."""
    args: dict[str, object] = {
        "phrases": list(HUMAN_PHRASES),
        "rules": [],
        "min": MIN_SIDE,
        "maxw": MAX_WIDTH,
        "maxh": MAX_HEIGHT,
    }
    root = await _evaluate(tab, send, FINDER_JS, args)
    if not isinstance(root, dict):
        return []
    seen: Counter[str] = Counter()
    hits: list[CaptchaHit] = []
    token = str(root.get("token", ""))
    for found in _records(root.get("boxes")):
        names = [str(name) for name in cast("list[object]", found.get("names", []))]
        label = next((name for name in names if is_human_check([name])), None)
        if label is not None:
            where = _where(str(found.get("href", "")))
            key = _key(CHECKBOX, token, where, normalize(label), seen)
            hits.append(_hit(CHECKBOX, key, label, found, root))
    rules = captcha_rules.book.rules_for(str(root.get("host", "")))
    if rules:
        asked = [{"i": i, "selector": rule.selector} for i, rule in enumerate(rules)]
        ruled = await _evaluate(
            tab, send, FINDER_JS, {**args, "phrases": [], "rules": asked}
        )
        if isinstance(ruled, dict):
            _report(rules, _records(ruled.get("errors")))
            for found in _records(ruled.get("rules")):
                rule = rules[int(_number(found, "rule"))]
                where = _where(str(found.get("href", "")))
                key = _key(RULE, token, where, rule.selector, seen)
                hits.append(_hit(RULE, key, rule.label, found, root))
    return hits


def _report(rules: list[captcha_rules.Rule], errors: list[Record]) -> None:
    for error in errors:
        rule = rules[int(_number(error, "rule"))]
        if (rule.host, rule.selector) not in _reported:
            _reported.add((rule.host, rule.selector))
            debug_logger.log_warning(
                "captcha_checkbox",
                "find",
                f"rule for {rule.host}: selector {rule.selector!r} was refused "
                f"by the page: {error.get('message', '')}",
            )


async def lands_on(
    tab: Tab,
    hit: CaptchaHit,
    cx: float,
    cy: float,
    send: Callable[..., Awaitable[object]],
) -> bool:
    """Whether a press at viewport point ``(cx, cy)`` reaches *hit*'s element, which is
    still on the page, not checked and not disabled."""
    answer = await _evaluate(tab, send, LANDS_JS, {"id": hit.target, "x": cx, "y": cy})
    return answer is True


def describe(hit: CaptchaHit) -> dict[str, object]:
    """What a click record says of *hit* beyond what every one does: the ``state`` it
    starts in and, for a box found in the page, what it is called."""
    out: dict[str, object] = {"state": PENDING if hit.type in TYPES else UNKNOWN}
    if hit.label:
        out["label"] = hit.label
    return out


class _Judged(Protocol):
    """What ``judge`` reads of the clicker's ``_Widget``."""

    clicks: int
    last_click: float
    entry: dict[str, object] | None


def judge(
    widgets: Mapping[str, _Judged],
    hits: Mapping[str, CaptchaHit],
    now: float,
    retry_after: Mapping[str, float],
) -> None:
    """Settle the ``state`` of each widget's latest click from what a scan of its tab
    saw (*widgets*, *hits*: by frame id; *now*: ``time.monotonic()``). Only a click
    still ``pending`` or ``unknown`` is looked at, and only ever forward."""
    for frame_id, widget in widgets.items():
        entry = widget.entry
        if (
            entry is None
            or entry["state"] not in (PENDING, UNKNOWN)
            or not widget.clicks
        ):
            continue
        kind, hit = str(entry["type"]), hits.get(frame_id)
        state = None
        if hit is not None and hit.already_checked:
            state = SOLVED
        elif entry["state"] == PENDING and kind in TYPES:
            if hit is None:
                state = SOLVED if kind == RULE else UNKNOWN
            elif now - widget.last_click >= retry_after[kind]:
                state = UNSOLVED
        if state is not None:
            entry["state"] = state
            debug_logger.log_info(
                "captcha_clicker",
                "outcome",
                f"{kind} captcha click {widget.clicks}: {state}",
            )
