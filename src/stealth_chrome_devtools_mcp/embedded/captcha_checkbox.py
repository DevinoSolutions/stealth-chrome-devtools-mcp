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
``aria-label``, ``aria-labelledby``, its ``<label>``, its ``title`` or, for a bare box
with none of those, the small text beside it) IS a human check: it opens with a phrase
of ``HUMAN_PHRASES`` (English, French, Spanish, German; first-person or imperative
wording, no noun phrase), is short, has only a neutral tail, and none of the box's
names holds a word of a consent or a settings page (``is_human_check``). It is never a
box that holds or sits in a frame, link, button or label that presses another control,
or in content a user wrote (a rendered task list), and a press must land on it, checked
by the page's script AND by Chrome through every shadow root, right before the press
(``lands_on``). A box that is already checked is a hit the clicker leaves
alone and uses to learn a click passed. "Remember me", "I agree to the terms" and a
newsletter box say none of that, so none is touched; nor is anything hidden, empty,
disabled, checked or the size of a page. The page and its SAME-ORIGIN frames are
searched; a frame of another origin cannot be read from the page, which is all a
provider's frame is (those keep their own handling in ``captcha_clicker``).

**What it clicks (``rule``).** The first visible element a user's own
``captcha-rules.json`` entry (``captcha_rules``) matches on a page of its host.

**What became of a click** (``judge``, the click record's ``state``, for a provider's
widget as for a box): ``pending`` until a later scan reads it. ``solved``: a box is
checked (a rule: checked, disabled, or gone from the page); a provider's response
token is filled, or its own checkbox reads ``aria-checked``. ``unsolved``: none of
that ``RETRY_AFTER`` seconds after the click, when the clicker clicks again (or the
click was dropped and retried at once), unless a provider's puzzle is on screen, which
a person may still solve. ``unknown``: the widget left the page after the click (a
navigation or a re-render: nothing says it passed). ``unsafe``: see below. Never
guessed. Turnstile has no checkbox to read, so its only signal is the token.

**The press, and the one check CDP cannot make atomic.** The mouse moves onto the box
FIRST and the last check (``lands_on``) comes after the move, so a page that brings a
frame in on ``mousemove``, ``mouseover`` or a 0 ms timer after them is seen by it and
nothing is pressed (moving after the check, in one pipelined batch, would hide exactly
those). What no check can see is a frame that comes in between that check and the press
(a timer; the press's own ``pointerdown``). Right after the press (``landed_safely``)
Chrome and the page are asked once more whether a frame or a control is where it went;
if so the click is ``unsafe`` (``disown``), the box is never found, so never clicked,
again, and ``get_captcha_status`` shows it. This does not prevent that press (at most
one per box), only makes it the last.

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
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    captcha_origin,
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
#: A press after which another origin's frame (not a captcha provider's) was where it
#: went: the page swapped it in after the last check. Its origin is banned.
UNSAFE = "unsafe"

#: A box is clicked once its page has settled this long, and again when still
#: unchecked this long after a click (the clicker's own timers, by ``kind``).
FIRST_CLICK_AGE: dict[str, float] = {CHECKBOX: 0.5, RULE: 0.5}
RETRY_AFTER: dict[str, float] = {CHECKBOX: 6.0, RULE: 6.0}

#: THE one list of what a human-check box may call itself, lower case with a straight
#: apostrophe (``normalize``): matched as whole words in the box's accessible name.
#: First-person or imperative wording only: a noun phrase ("human verification") is as
#: much the title of a setting or a section as a label, so it is not in the list.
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
    # French
    "je ne suis pas un robot",
    "je ne suis pas un bot",
    "je suis humain",
    "je suis un humain",
    "je suis un être humain",
    "que vous êtes humain",
    "que vous êtes un humain",
    "que vous êtes un être humain",
    # Spanish
    "no soy un robot",
    "no soy un bot",
    "soy humano",
    "que eres humano",
    "que es humano",
    # German
    "ich bin kein roboter",
    "ich bin kein robot",
    "ich bin kein bot",
    "ich bin ein mensch",
    "dass sie ein mensch sind",
    "dass du ein mensch bist",
    "dass sie kein roboter sind",
)

_APOSTROPHES = re.compile("[\u2018\u2019\u02bc`\u00b4]")
_SPACES = re.compile(r"\s+")
_PHRASES = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(p) for p in HUMAN_PHRASES) + r")(?!\w)"
)

#: A name that IS a human check is short: the phrase, at most ``MAX_LEAD_WORDS`` words
#: before it ("Please", "Bestätigen Sie,") and a short, neutral tail after it ("- Click
#: to verify you are human"): at most ``MAX_TAIL_WORDS`` words, each one of
#: ``TAIL_WORDS``. Longer, or with a word of any other kind, is a sentence ABOUT a
#: checkbox (a setting, a consent, a notice, an instruction) and is not one (F6).
MAX_NAME = 60
MAX_LEAD_WORDS = 2
MAX_TAIL_WORDS = 8


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


#: The words that may stand before the phrase, and the words that may follow it, in the
#: four languages of ``HUMAN_PHRASES``: what a captcha says about the box and the
#: click, and nothing a page could use to say something else.
LEAD_WORDS = _words(
    "i i'm am to please check tick click tap yes ok verify confirm prove "
    "vérifiez confirmez veuillez cochez merci svp verifica confirma marca por favor "
    "bestätigen bestätige sie du bitte"
)
TAIL_WORDS = _words(
    "click tap check tick verify confirm to you are you're human here the box please "
    "by checking ticking continue continuing proceed proceeding before signing sign "
    "in log login a an "
    "cliquez pour vérifier que vous êtes humain un être ici la case continuer avant "
    "de svp haz clic para verificar eres humano aquí casilla favor continuar antes "
    "klicken sie um zu bestätigen dass ein mensch sind hier das kästchen bitte "
    "fortfahren bevor du bist anklicken"
)
_WORD = re.compile(r"[\w']+")

#: Words that make a name a setting or a consent, not a check, wherever they stand in
#: it: consent, terms, marketing, subscribing, and the verbs of a settings page, in the
#: four languages of ``HUMAN_PHRASES``. Each is the START of a word (``agree`` is also
#: agreed and agreement), so an inflection is caught too.
_DENIED_BY_LANGUAGE = (
    # English
    "agree accept consent terms condition marketing newsletter subscri offers "
    "promotion require enable disable show hide allow permit setting option "
    "preference member privacy polic cookie remember skip",
    # French
    "d'accord abonn exig activ d\u00e9sactiv affich autoris param\u00e8tre membre "
    "confidentialit politique consentement",
    # Spanish
    "acepto acepta t\u00e9rminos suscri requer requier desactivar mostrar permitir "
    "configuraci miembro privacidad pol\u00edtica consentimiento",
    # German
    "stimme zustimm einverstanden bedingung nutzungs abonnier erforder aktivier "
    "deaktivier anzeig erlaub einstellung mitglied datenschutz richtlinie einwillig",
)
DENIED_WORDS: tuple[str, ...] = tuple(
    word for words in _DENIED_BY_LANGUAGE for word in words.split()
)
_DENIED = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(word) for word in DENIED_WORDS) + r")"
)


#: A box's size in px: smaller is a pixel, larger is not a box.
MIN_SIDE, MAX_WIDTH, MAX_HEIGHT = 8, 400, 120


def normalize(text: str) -> str:
    """*text* as ``HUMAN_PHRASES`` are written: composed, lower case, one straight
    apostrophe, single spaces. (The script's first filter does the same.)"""
    text = unicodedata.normalize("NFC", text).lower()
    return _SPACES.sub(" ", _APOSTROPHES.sub("'", text)).strip()


def _is_denied(name: str) -> bool:
    return _DENIED.search(normalize(name)) is not None


def _is_human_name(name: str) -> bool:
    text = normalize(name)
    if not text or len(text) > MAX_NAME or _DENIED.search(text):
        return False
    found = _PHRASES.search(text)
    if found is None:
        return False
    lead, tail = (
        _WORD.findall(text[: found.start()]),
        _WORD.findall(text[found.end() :]),
    )
    return (
        len(lead) <= MAX_LEAD_WORDS
        and all(word in LEAD_WORDS for word in lead)
        and len(tail) <= MAX_TAIL_WORDS
        and all(word in TAIL_WORDS for word in tail)
    )


def is_human_check(names: Iterable[str]) -> bool:
    """Whether a box's *names* say it IS "I'm not a robot": one of them opens with the
    phrase (whole words only: "I am human resources" is not "I am human"), with at
    most :data:`MAX_LEAD_WORDS` words of :data:`LEAD_WORDS` before it and a neutral tail
    after it (:data:`TAIL_WORDS`), and is at most :data:`MAX_NAME` characters; and NONE
    of the names holds a word of :data:`DENIED_WORDS`. A page can make any name it
    likes, so a name that only CONTAINS the phrase ("Show the I'm not a robot checkbox
    on my login form", "I confirm I am human and agree to the terms") is a setting or a
    consent, which a click would change on the user's behalf; and a box that is also
    called a consent in another of its names (its label, its title) is one."""
    names = list(names)
    return not any(_is_denied(name) for name in names) and any(
        _is_human_name(name) for name in names
    )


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
const queryOne = native(Element, 'querySelector');
const labelControl = native(HTMLLabelElement, 'control');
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
// What a press can reach besides the box (F5). A frame holds a page the box's own page
// cannot read, and a press inside it is a press on THAT page, signed in as the user; a
// link, a button, a form control or a label does what it does. The box may be none of
// these, may sit inside none, and the press may land on it or on something without
// behaviour of its own inside it (an svg, a span, an img), in the SAME document.
const FRAMES = ['iframe', 'frame', 'object', 'embed'];
const ACTIVE = ['a', 'area', 'button', 'input', 'select', 'textarea', 'option',
                'label', 'summary', 'details', 'form', 'dialog'];
const ROLES = ['button', 'link', 'menuitem', 'tab', 'switch', 'checkbox', 'radio',
               'option', 'combobox', 'textbox', 'treeitem'];
const behaves = (n) => {
  if (nodeType.call(n) !== 1) return false;
  const name = tag.call(n);
  return FRAMES.includes(name) || ACTIVE.includes(name)
    || ROLES.includes((attr.call(n, 'role') || '').toLowerCase());
};
// Content a USER wrote and a page renders: a task list ("- [ ] I'm not a robot" in an
// issue or a comment) is a real checkbox that ticks for whoever presses it, signed in.
const USER_CONTENT = '.task-list-item,.contains-task-list,[class*="markdown"],'
  + '[contenteditable]:not([contenteditable="false"]),.ProseMirror,.ql-editor,'
  + '.comment-body,.user-content,.js-comment-body';
// A box a press could not be only a press on the box: it holds a frame or a
// control, sits in a link, a button or a label that presses another control, or in
// content a user wrote.
const unsafeBox = (el) => {
  if (FRAMES.includes(tag.call(el))) return true;
  if (closest.call(el, USER_CONTENT)) return true;
  if (queryOne.call(el, FRAMES.join(',') + ',a[href],area[href],button,select,'
      + 'textarea,summary,input[type="submit"],input[type="image"],'
      + 'input[type="button"],input[type="reset"]')) return true;
  if (closest.call(el, 'a[href],area[href],button,summary,[role="button"],'
      + '[role="link"]')) return true;
  const label = closest.call(el, 'label');
  if (label) {
    const control = labelControl.call(label);
    if (control && control !== el) return true;
  }
  return false;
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
  // The small text beside a BARE box (one that has no name of its own): the nearest
  // container that has any. A named box is not read by its neighbours, which are
  // other things' words (a consent beside it must not veto it, nor lend it a name).
  for (let n = parent.call(el), depth = 0;
       !out.length && n && depth < 4 && nodeType.call(n) === 1;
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
      if (!wanted(names) || !shown(el) || unsafeBox(el)) continue;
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
return {token: reg.token, host: location.hostname, origin: location.origin,
        vw: innerWidth, vh: innerHeight, boxes, rules, errors};
})()"""
)

#: Whether a press at ``(x, y)`` (viewport px) reaches element ``id`` and ONLY it, and
#: it is still there, not checked and not disabled. Through the same-origin frames that
#: hold the element, and no other: the point must end on the element itself or on
#: something inside it that does nothing on its own (an svg, a span, an img), in the
#: element's own document. A frame at the point that is not one the element is in (a
#: cross-origin page, an unrelated one, a ``<frame>``, an ``<object>``), a link, a
#: button or a control inside it, and a ``checkbox`` that holds or sits in anything
#: but a bare box (``unsafeBox``) all refuse (F5: a page can wear the words of a human
#: check on top of someone else's frame or button). ``kind`` is the hit's: a rule of
#: the user's own names its element, so only the point is judged, not the box.
LANDS_JS = (
    "/*stealth-captcha:lands*/(() => {\nconst ARGS = __ARGS__;"
    + _COMMON_JS
    + r"""
const ref = reg.refs.get(ARGS.id);
const el = ref ? ref.deref() : null;
// ``after``: asked once the press is made. Then the box is expected to have changed (it
// is checked), and only what the press may have reached counts: a frame or a control
// at the point, which is all there is to say of a box the page re-rendered.
const after = ARGS.after === true;
// Where a frame we cannot enter was loaded from (``src``; a ``<frame>``: attribute).
const srcOf = (frame) => {
  try { return native(HTMLIFrameElement, 'src').call(frame) || ''; } catch (e) {
    return attr.call(frame, 'src') || '';
  }
};
const gone = !el || connectivity(el) !== __YES__;
if (!after && (gone || isDone(el))) return false;
if (!gone && ARGS.kind === 'checkbox' && unsafeBox(el)) return false;
let x = ARGS.x;
let y = ARGS.y;
let hit = elementFromPoint.call(document, x, y);
for (let depth = 0;
     hit && hit !== el && ['iframe', 'frame'].includes(tag.call(hit)) && depth < 4;
     depth += 1) {
  let inner = null;
  try { inner = frameDoc.call(hit); } catch (e) { inner = null; }
  // A frame still loading is a blank page of our own origin until it commits.
  if (!inner || (after && inner.URL === 'about:blank')) {
    return after ? {frame: srcOf(hit), origin: location.origin} : false;
  }
  const r = getBox.call(hit);
  x -= r.left + clientLeft.call(hit);
  y -= r.top + clientTop.call(hit);
  const deeper = elementFromPoint.call(inner, x, y);
  if (!deeper) return false;
  hit = deeper;
}
if (!hit) return after;
// After the press only another origin's page counts (judged by the caller from the
// ``frame`` above): the box's own widget opening a dialog or its challenge over itself
// is what a box is for. An ``object`` or ``embed`` has no document to read: unknown.
if (after) {
  for (let n = hit; n && n !== el; n = parent.call(n)) {
    if (nodeType.call(n) === 1 && ['object', 'embed'].includes(tag.call(n))) {
      return false;
    }
  }
  return true;
}
for (let n = hit; n; n = parent.call(n)) {
  if (n === el) return true;
  if (gone ? nodeType.call(n) === 1 && FRAMES.includes(tag.call(n)) : behaves(n)) {
    return false;
  }
}
return after && gone;
})()""".replace("__YES__", json.dumps(click_target.CONNECTED_YES))
)

#: How long one command of this module may take (the clicker's ``SEND_TIMEOUT``).
CALL_WAIT = 5.0

#: Rule selectors the page refused, so each is named once, not on every scan.
_reported: set[tuple[str, str]] = set()

#: The ORIGINS (``location.origin``) of every page where a press was followed by another
#: origin's frame where it went (``UNSAFE``): no box or rule of such a page is found, so
#: none is clicked, until the backend restarts. Not by the box (type, address, label:
#: all the page's to choose; a new label or a ``pushState`` is a new box and press).
_banned: set[str] = set()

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
        origin=str(root.get("origin", "")),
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
    if str(root.get("origin", "")) in _banned:
        return []
    for found in _records(root.get("boxes")):
        names = [str(name) for name in cast("list[object]", found.get("names", []))]
        label = (
            next((name for name in names if _is_human_name(name)), None)
            if is_human_check(names)
            else None
        )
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


#: Nodes a press must never be able to reach inside a box: a frame (a page of
#: someone else, signed in as the user), a control, a link.
_ACTIVE_NODES = frozenset(
    {
        "IFRAME",
        "FRAME",
        "OBJECT",
        "EMBED",
        "BUTTON",
        "SELECT",
        "TEXTAREA",
        "SUMMARY",
        "DIALOG",
    }
)
_PRESSING_INPUTS = frozenset({"submit", "image", "button", "reset"})

#: How the one candidate element is fetched as a remote object, by its registry id.
_CANDIDATE_JS = (
    "/*stealth-captcha:candidate*/(() => {const reg = globalThis.__stealthCaptcha;"
    "const ref = reg && reg.refs.get(__ID__);"
    "return ref ? (ref.deref() ?? null) : null;"
    "})()"
)


def _pierced(node: cdp.dom.Node) -> Iterable[cdp.dom.Node]:
    """*node* and everything under it as Chrome (not the page) sees it: children,
    shadow roots of any mode, frame documents, templates and pseudo-elements (a tick
    drawn by ``::before``/``::after`` is the node Chrome finds under a press, with its
    own backend id, in neither ``children`` nor the page's ``elementFromPoint``)."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        for group in (
            current.children,
            current.shadow_roots,
            [current.content_document],
            [current.template_content],
            current.pseudo_elements,
        ):
            stack.extend(child for child in group or [] if child is not None)


def _presses_something(node: cdp.dom.Node) -> bool:
    name = node.node_name.upper()
    flat = node.attributes or []
    attrs = dict(zip(flat[0::2], flat[1::2], strict=False))
    return (
        name in _ACTIVE_NODES
        or node.content_document is not None
        or (name in ("A", "AREA") and "href" in attrs)
        or (name == "INPUT" and attrs.get("type", "").lower() in _PRESSING_INPUTS)
    )


async def _chrome_agrees(  # noqa: PLR0913  PERMANENT(the press, the point, the wire and the two answers)
    tab: Tab,
    hit: CaptchaHit,
    document_point: tuple[float, float],
    send: Callable[..., Awaitable[object]],
    after: bool = False,
    is_provider: Callable[[str], object] | None = None,
) -> bool:
    """What the PAGE cannot hide from Chrome (F5): a closed shadow root answers
    neither ``querySelector`` nor ``elementFromPoint``, so a frame or a button in one
    is invisible to the script. Asked through the DevTools DOM, which pierces every
    root: the candidate's whole subtree holds nothing a press would trigger, and the
    node under *document_point* (the press, in DOCUMENT coordinates) IS in that
    subtree. Any failure to ask is a refusal, except ``after`` the press
    (``landed_safely``), when it is no evidence of anything and the candidate being
    gone leaves nothing to compare. ``after`` asks something else: whether a frame of
    another origin is where the press went (``captcha_origin.foreign_frame_at``)."""
    target = getattr(getattr(tab, "target", None), "target_id", None)
    if target is None:
        return after
    try:
        async with asyncio.timeout(CALL_WAIT):
            context = await page_natives.frame_world(tab, cdp.page.FrameId(str(target)))
        answer, thrown = cast(
            "tuple[cdp.runtime.RemoteObject, cdp.runtime.ExceptionDetails | None]",
            await send(
                tab,
                cdp.runtime.evaluate(
                    _CANDIDATE_JS.replace("__ID__", json.dumps(hit.target)),
                    context_id=context,
                    return_by_value=False,
                    silent=True,
                ),
            ),
        )
        if thrown is not None or answer.object_id is None:
            return after
        root = cast(
            "cdp.dom.Node",
            await send(
                tab,
                cdp.dom.describe_node(
                    object_id=answer.object_id, depth=-1, pierce=True
                ),
            ),
        )
        backend_id, located_frame, _ = cast(
            "tuple[cdp.dom.BackendNodeId, cdp.page.FrameId, object]",
            await send(
                tab,
                cdp.dom.get_node_for_location(
                    x=round(document_point[0]), y=round(document_point[1])
                ),
            ),
        )
        if after:
            return not await captcha_origin.foreign_frame_at(
                tab, list(_pierced(root)), backend_id, located_frame, send, is_provider
            )
    except (ProtocolException, TimeoutError):
        return after
    inside = list(_pierced(root))
    return not any(_presses_something(n) for n in inside[1:]) and any(
        n.backend_node_id == backend_id for n in inside
    )


async def lands_on(
    tab: Tab,
    hit: CaptchaHit,
    point: tuple[float, float],
    scroll: tuple[float, float],
    send: Callable[..., Awaitable[object]],
) -> bool:
    """Whether a press at viewport *point* reaches *hit*'s element, which is
    still on the page, not checked and not disabled: what the page's own script says
    (``LANDS_JS``) and, for a box found in the page, what Chrome says through every
    shadow root (``_chrome_agrees``). The clicker asks this once to aim and again right
    before the press, so a frame that comes in between is caught by the second."""
    answer = await _evaluate(
        tab,
        send,
        LANDS_JS,
        {"id": hit.target, "x": point[0], "y": point[1], "kind": hit.type},
    )
    if answer is not True:
        return False
    return hit.type == RULE or await _chrome_agrees(
        tab, hit, (point[0] + scroll[0], point[1] + scroll[1]), send
    )


async def landed_safely(
    tab: Tab,
    hit: CaptchaHit,
    point: tuple[float, float],
    send: Callable[..., Awaitable[object]],
    is_provider: Callable[[str], object] | None = None,
) -> bool:
    """Asked right after the press (the same turn, nothing else sent in between):
    whether a frame of another origin is where it went. False is a finding, from the
    page's script or from Chrome through every shadow root: the press went to another
    site's page that was not there at the last check. A frame of the page's own origin,
    one of a captcha provider's (``is_provider``: the clicker's ``classify`` of the
    frame's URL) and anything that is not a frame (a dialog the box's own widget opened
    over itself) is not one. An answer that cannot be had (the page navigated, the box
    was re-rendered, a command failed) is not one either. CDP cannot make the check and
    the press one step: this cannot stop that press, only say it happened."""
    try:
        metrics = cast(
            "tuple[cdp.page.VisualViewport, ...]",
            await send(tab, cdp.page.get_layout_metrics()),
        )[4]
        answer = await _evaluate(
            tab,
            send,
            LANDS_JS,
            {
                "id": hit.target,
                "x": point[0],
                "y": point[1],
                "kind": hit.type,
                "after": True,
            },
        )
        if answer is False:
            return False
        if isinstance(answer, dict) and captcha_origin.foreign(
            str(answer.get("frame", "")), str(answer.get("origin", "")), is_provider
        ):
            return False
        return hit.type == RULE or await _chrome_agrees(
            tab,
            hit,
            (point[0] + metrics.page_x, point[1] + metrics.page_y),
            send,
            after=True,
            is_provider=is_provider,
        )
    except (ProtocolException, TimeoutError):
        return True


def disown(entry: dict[str, object], hit: CaptchaHit) -> None:
    """Record the click *entry* of *hit* as ``unsafe`` and never find *hit* again."""
    entry["state"] = UNSAFE
    _banned.add(hit.origin or hit.src)
    debug_logger.log_warning(
        "captcha_checkbox",
        "press",
        f"another origin's frame was where the press on {hit.label!r} at {hit.src} "
        f"went: no box of {hit.origin or hit.src} is clicked again",
    )


def describe(hit: CaptchaHit) -> dict[str, object]:
    """What a click record says of *hit* beyond what every one does: the ``state`` it
    starts in and, for a box found in the page, what it is called."""
    out: dict[str, object] = {"state": PENDING}
    if hit.label:
        out["label"] = hit.label
    return out


class _Judged(Protocol):
    """What ``judge`` reads of the clicker's ``_Widget``."""

    clicks: int
    last_click: float
    entry: dict[str, object] | None
    #: The widget's own checkbox read ``aria-checked="true"`` (a provider's).
    checked: bool


def supersede(entry: dict[str, object] | None) -> None:
    """The clicker clicks a widget AGAIN while its latest click is still ``pending``
    (a provider's dropped click, retried after ``DROPPED_AFTER``): that click did not
    pass, which is what it is recorded as."""
    if entry is not None and entry["state"] == PENDING:
        entry["state"] = UNSOLVED


def judge(
    widgets: Mapping[str, _Judged],
    hits: Mapping[str, CaptchaHit],
    now: float,
    retry_after: Mapping[str, float],
    puzzle: bool = False,
) -> None:
    """Settle the ``state`` of each widget's latest click from what a scan of its tab
    saw (*widgets*, *hits*: by frame id; *now*: ``time.monotonic()``; *puzzle*: a
    provider's puzzle is on screen). Only a click still ``pending`` or ``unknown`` is
    looked at, and only ever forward. ``solved``: the box reads checked, or a provider's
    response token is there or its checkbox reads checked. ``unsolved``: none of that
    ``RETRY_AFTER`` seconds after the click, and no puzzle on screen for a person to
    solve (a provider's click). ``unknown``: the widget is gone from the page."""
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
        if widget.checked or (hit is not None and hit.already_checked):
            state = SOLVED
        elif entry["state"] == PENDING:
            if hit is None:
                state = SOLVED if kind == RULE else UNKNOWN
            elif now - widget.last_click >= retry_after[kind] and not (
                puzzle and kind not in TYPES
            ):
                state = UNSOLVED
        if state is not None:
            entry["state"] = state
            debug_logger.log_info(
                "captcha_clicker",
                "outcome",
                f"{kind} captcha click {widget.clicks}: {state}",
            )
