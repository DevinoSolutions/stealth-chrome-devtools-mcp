"""Exact-string redaction of the login vault's secrets (T-19366).

The one rule of the vault is that no password reaches a model, and the sinks a
model can read are few: a Sentry event, a log line, and the debug ring behind
``get_debug_view`` / ``export_debug_logs``. Shape-based scrubbers
(:mod:`observability`) cannot know that ``Tr0ub4dor&3`` is a secret; this module
is told, by :func:`vault_store.unlock`, and from then on every one of those three
sinks passes its text through :func:`redact`.

**What is matched.** Each registered value, and the forms it takes when it
travels: ``urllib.parse.quote`` (with and without its ``/`` exemption),
``quote_plus`` (a form body) and its JSON-escaped spelling (a JSON request body).
Longest first, so a secret that contains another is masked whole.

**What is not.** A transformed secret (base64, hashed, split across two log
lines) is not recognised; the login code never logs one, which is the first line
of defence, and this is the second.

**Ordinary secrets.** A value that is a piece of this server's own vocabulary
(``https``, ``json``, a parameter name) or only 4-7 lowercase letters would, masked as
a substring, rewrite every URL and answer that carries the fragment, so a tool
refuses it
(:func:`protocol_word_refusal`) and :func:`register_for` ignores it. One already STORED
(a vault entry from before the rule) is held in a weaker form instead of dropped: a
vocabulary fragment is masked only where it is the WHOLE string (a value, a log line),
a short word only as a whole token (not touching a letter, digit or ``_``).

**Cost when idle.** With nothing registered :func:`redact` returns the SAME
string object after one truthiness check, so the logging factory and the debug
ring pay nothing on every installation that never unlocks a vault.

A leaf: stdlib only, so ``logging_setup``, ``debug_logger`` and ``observability``
can all import it without a cycle.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
import traceback
import urllib.parse
from typing import TYPE_CHECKING, NoReturn

if TYPE_CHECKING:
    import logging
    from collections.abc import Iterable, Iterator

MASK = "[vault-secret]"
#: Shorter values would mask ordinary words and prove nothing: a 3-character
#: password is not protected by hiding it in a log line.
MIN_LENGTH = 4

_lock = threading.Lock()
#: Every needle, longest first. Replaced wholesale (never mutated) so a reader on
#: another thread sees the old tuple or the new one, never a half-built one.
_needles: tuple[str, ...] = ()
_registered: frozenset[str] = frozenset()
#: Values masked only while a :func:`scoped` block runs, with how many blocks hold each
#: (a value a caller handed over and that nothing has kept yet).
_scoped: dict[str, int] = {}
#: Values masked until a deadline (:func:`register_for`): ``{value: time.monotonic()
#: deadline}``. A secret a tool typed into a page and nothing has kept.
_timed: dict[str, float] = {}

#: Words and fragments this server's own answers are made of. A secret that is, or is
#: a piece of, one would turn every answer that carries it into ``[vault-secret]`` (a
#: URL reads ``[vault-secret]://a.com``), so none is registered for substring masking
#: and the tool that was handed one refuses (:func:`protocol_word_refusal`). Lower
#: case; compared so.
#: ``tool_registry.section_tool`` adds the name of every tool's parameter
#: (:func:`note_protocol_words`), so the set follows the tool surface and is not a list
#: somebody keeps.
_protocol_words: set[str] = {
    # the answers' own words
    "true",
    "false",
    "null",
    "none",
    "success",
    "error",
    "errors",
    "result",
    "results",
    "status",
    "message",
    "data",
    "type",
    "name",
    "value",
    "values",
    "title",
    "typed",
    "frame_url",
    "file_path",
    # URL and content-type boilerplate every answer and export carries
    "http",
    "https",
    "www",
    "html",
    "json",
    "text",
    "xml",
    "css",
    "plain",
    "javascript",
    "ecmascript",
    "application",
    "image",
    "png",
    "jpeg",
    "gif",
    "svg+xml",
    "webp",
    "charset",
    "utf-8",
    "localhost",
    "about:blank",
    "javascript:",
    "content-type",
    "content-length",
    "user-agent",
    "accept-language",
    "cache-control",
    "application/json",
    "text/html",
    "text/plain",
    "text/css",
    "multipart/form-data",
    "application/x-www-form-urlencoded",
    "resource_type",
    "request_id",
    "instance_id",
    "tab_id",
    "document",
    "stylesheet",
    "script",
    "fetch",
    "xhr",
    "websocket",
    "preflight",
}

#: A value of this many letters or more is not "a short word".
SHORT_WORD_MAX = 8

#: Held in a weaker form: ``_exact`` is masked only when the whole string is the value,
#: ``_tokens`` only as a whole token. See the module docstring.
_exact: frozenset[str] = frozenset()
_tokens: re.Pattern[str] | None = None
#: Whether anything at all is held (one truthiness check for the idle fast path).
_active = False


class Secret:
    """One secret string that cannot be rendered by accident.

    ``repr`` and ``str`` (and therefore ``format`` and every f-string) answer
    ``***``; the only way to the text is :meth:`reveal`, which a reader of the
    code can grep for. It refuses to be pickled or copied, because the debug
    export pickles what it holds.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "***"

    __str__ = __repr__

    def __reduce__(self) -> NoReturn:
        raise TypeError("a Secret cannot be pickled or copied")


def _is_ordinary(value: str) -> str | None:
    """``"vocabulary"`` when ``value`` is, or is a piece of, a word this server's own
    answers are made of; ``"short"`` when it is only 4 to :data:`SHORT_WORD_MAX` - 1
    lowercase ASCII letters; else ``None``."""
    lowered = value.lower()
    if any(lowered in word for word in tuple(_protocol_words)):
        return "vocabulary"
    if value.isascii() and value.isalpha() and value.islower():
        return "short" if len(value) < SHORT_WORD_MAX else None
    return None


def _rebuild() -> None:
    """Set the needles from what is registered and what a block holds. Called with
    ``_lock`` held."""
    global _needles, _exact, _tokens, _active  # noqa: PLW0603  PERMANENT(one process-wide registry, replaced atomically)
    held = _registered | _scoped.keys() | _timed.keys()
    strong: set[str] = set()
    exact: set[str] = set()
    short: set[str] = set()
    for original in held:
        kind = _is_ordinary(original)
        if kind is None:
            strong |= _forms(original)
        elif kind == "vocabulary":
            exact |= _forms(original)
        else:
            short |= _forms(original)
    _needles = tuple(sorted(strong, key=lambda form: (-len(form), form)))
    _exact = frozenset(exact)
    ordered = sorted(short, key=lambda form: (-len(form), form))
    _tokens = (
        re.compile(
            r"(?<![A-Za-z0-9_])(?:"
            + "|".join(map(re.escape, ordered))
            + r")(?![A-Za-z0-9_])"
        )
        if ordered
        else None
    )
    _active = bool(_needles or _exact or _tokens)


def register(value: str) -> None:
    """Start redacting ``value`` and its encoded forms. Values shorter than
    :data:`MIN_LENGTH` are ignored."""
    global _registered  # noqa: PLW0603  PERMANENT(one process-wide registry, replaced atomically)
    if not isinstance(value, str) or len(value) < MIN_LENGTH:
        return
    with _lock:  # an ordinary one is held weakly (_rebuild), never as a substring
        _registered = _registered | {value}
        _rebuild()


def register_for(value: object, seconds: float) -> None:
    """Mask ``value`` and its encoded forms for ``seconds`` and not after.

    For a secret a tool TYPED into a page (``type_secret``) that no vault holds: it
    must not stay registered for the life of the backend (any four-character string a
    file held would be masked in every later answer), and it is masked while a script
    can still read it back or a network record still holds the form's body. A value
    that is not a string, is too short to mask, or is ordinary
    (:func:`protocol_word_refusal`) is ignored. A vault lock (:func:`clear`) leaves it
    masked until its own deadline: it is in the page, not in the vault.
    ``clear(timed=True)`` forgets it."""
    if (
        not isinstance(value, str)
        or len(value) < MIN_LENGTH
        or _is_ordinary(value) is not None
    ):
        return
    deadline = time.monotonic() + seconds
    with _lock:
        _timed[value] = max(_timed.get(value, 0.0), deadline)
        _rebuild()
    timer = threading.Timer(seconds + 0.05, _expire)
    timer.daemon = True
    timer.start()


def _expire() -> None:
    now = time.monotonic()
    with _lock:
        for value in [v for v, deadline in _timed.items() if deadline <= now]:
            del _timed[value]
        _rebuild()


def note_protocol_words(words: Iterable[str]) -> None:
    """Add words (a tool's parameter names) to the set no secret may equal."""
    _protocol_words.update(word.lower() for word in words)


def protocol_word_refusal(value: object, what: str = "a secret") -> str | None:
    """The sentence a tool says when ``value`` is too ordinary to mask (it would rewrite
    this server's own answers), or ``None``. The rule: ``value`` is refused when it is
    4 to 7 lowercase ASCII letters, or is a word or a piece of a word this server uses
    in its own answers (a tool's parameter name, a URL or content-type word). A value
    shorter than :data:`MIN_LENGTH` is never masked, so it is never refused. Call it
    BEFORE registering or storing ``value``: ``type_secret`` does, and ``add_login`` /
    ``edit_login`` call it through ``vault_store.password_problem`` with
    ``what="that password"``. Names no value."""
    if (
        isinstance(value, str)
        and len(value) >= MIN_LENGTH
        and _is_ordinary(value) is not None
    ):
        return (
            f"{what} is too ordinary to mask safely: it is only {MIN_LENGTH} to "
            f"{SHORT_WORD_MAX - 1} lowercase letters, or a word this server uses in "
            "its own answers (or a piece of one: a tool or parameter name, a URL or "
            "content-type word), so masking it would rewrite those answers; choose a "
            "longer one with a capital, a digit or a symbol"
        )
    return None


@contextlib.contextmanager
def scoped(value: object) -> Iterator[None]:
    """Mask ``value`` for the length of a ``with`` block and not after it.

    For a secret a caller GAVE and nothing has kept: a password handed to a write that
    may be refused. Registering it for good first (what ``register`` does) lets a
    caller who is refused turn the registry into an oracle and a nuisance: any string
    of four characters sent as a "password" would be masked in every later answer,
    ``instance_id`` included, for as long as the backend lives. Here it is forgotten on
    EVERY way out of the block (a return, a refusal, any exception); one that the vault
    went on to hold is registered by the vault's own write (``vault_store``), which
    this does not undo, and one registered already stays so. A lock inside the block
    forgets the registered values, not this one, until the block ends. A value that is
    not a string, or is too short to mask, is a no-op."""
    if not isinstance(value, str) or len(value) < MIN_LENGTH:
        yield
        return
    with _lock:
        _scoped[value] = _scoped.get(value, 0) + 1
        _rebuild()
    try:
        yield
    finally:
        with _lock:
            if _scoped[value] <= 1:
                del _scoped[value]
            else:
                _scoped[value] -= 1
            _rebuild()


def clear(*, timed: bool = False) -> None:
    """Forget every value the VAULT registered (it was locked). A value a :func:`scoped`
    block holds is masked until that block ends, and one :func:`register_for` holds
    until its own deadline: a lock does not take a file secret out of the page it was
    typed into. ``timed=True`` forgets those too (a test's reset)."""
    global _registered  # noqa: PLW0603  PERMANENT(one process-wide registry, replaced atomically)
    with _lock:
        _registered = frozenset()
        if timed:
            _timed.clear()
        _rebuild()


def redact(text: str) -> str:
    """``text`` with every registered value (and encoded form) replaced by
    :data:`MASK`. The same object when nothing is registered."""
    if not _active:
        return text
    if text in _exact:
        return MASK
    for needle in _needles:
        if needle in text:
            text = text.replace(needle, MASK)
    tokens = _tokens
    if tokens is not None and tokens.search(text):
        text = tokens.sub(MASK, text)
    return text


def redact_bytes(data: bytes) -> bytes:
    """``data`` with every registered value masked, as bytes: the SAME object when
    nothing matched. For a body that is about to be encoded (base64, a file): a mask
    applied to the encoded form finds nothing. Bytes that are not UTF-8 survive
    unmatched stretches exactly (``surrogateescape``)."""
    if not _active or not data:
        return data
    text = data.decode("utf-8", errors="surrogateescape")
    masked = redact(text)
    return data if masked == text else masked.encode("utf-8", errors="surrogateescape")


def redact_value(value: object, *, keys: bool = True) -> object:
    """:func:`redact` through the containers a log or ring entry holds.

    Strings are redacted; ``dict`` values and (with ``keys``) keys, ``list`` and
    ``tuple`` items are walked; anything else is returned as it is. The same object
    comes back when nothing in it matched, so a caller can keep an identity check, and
    the input is never mutated. A tool's ANSWER is masked with ``keys=False``: its keys
    are the protocol the caller reads it by, and a secret that equalled one would rename
    it in every answer.
    """
    if not _active:
        return value
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, bytes):
        return redact_bytes(value)
    if isinstance(value, dict):
        return _redact_mapping(value, keys)
    if isinstance(value, (list, tuple)):
        return _redact_sequence(value, keys)
    return value


def _redact_mapping(value: dict[object, object], keys: bool) -> dict[object, object]:
    items = [
        (redact_value(k) if keys else k, redact_value(v, keys=keys))
        for k, v in value.items()
    ]
    unchanged = all(
        new_k is old_k and new_v is old_v
        for (new_k, new_v), (old_k, old_v) in zip(items, value.items(), strict=True)
    )
    return value if unchanged else dict(items)


def _redact_sequence(value: list[object] | tuple[object, ...], keys: bool) -> object:
    walked = [redact_value(item, keys=keys) for item in value]
    if all(new is old for new, old in zip(walked, value, strict=True)):
        return value
    return walked if isinstance(value, list) else tuple(walked)


def redact_args(args: tuple[object, ...]) -> tuple[object, ...]:
    """A log record's ``args`` with the secret removed. A non-string argument
    that RENDERS a secret (a dict, an exception) is replaced by its redacted
    text; everything else, numbers included, is left for ``%d`` to format."""
    if not _active:
        return args
    changed = False
    out: list[object] = []
    for arg in args:
        if isinstance(arg, (bool, int, float)) or arg is None:
            out.append(arg)
            continue
        if isinstance(arg, str):
            new: object = redact(arg)
        else:
            try:
                rendered = str(arg)
            except (TypeError, ValueError, AttributeError, RuntimeError):
                # An argument whose own __str__ fails fails again when logging
                # formats it, where the logging module handles it (handleError).
                out.append(arg)
                continue
            redacted = redact(rendered)
            new = arg if redacted == rendered else redacted
        changed = changed or new is not arg
        out.append(new)
    return tuple(out) if changed else args


def redact_record(record: logging.LogRecord) -> None:
    """Mask ``record.msg`` and ``record.args`` in place (a ``logging.LogRecord``).

    Called by the one record factory in ``logging_setup``, so it runs for every
    record in the process, ours and a library's. The message is only touched when
    it is a string; ``args`` as a lone mapping (logging's ``%(name)s`` form) is
    walked like any other container. A traceback is rendered here and masked
    (``exc_text``, which ``logging.Formatter`` reuses), because an exception's
    MESSAGE is in it and is not ``msg`` or ``args``.
    """
    if not _active:
        return
    if record.exc_info and not record.exc_text:
        rendered = "".join(traceback.format_exception(*record.exc_info)).rstrip()
        masked = redact(rendered)
        if masked != rendered:
            record.exc_text = masked
    if isinstance(record.msg, str):
        record.msg = redact(record.msg)
    args = record.args
    if isinstance(args, tuple) and args:
        record.args = redact_args(args)
    elif isinstance(args, dict) and args:
        redacted = redact_value(args)
        if isinstance(redacted, dict):
            record.args = redacted


def _forms(value: str) -> set[str]:
    """``value`` and the spellings it takes in a URL, a form body and JSON."""
    forms = {
        value,
        urllib.parse.quote(value),
        urllib.parse.quote(value, safe=""),
        urllib.parse.quote_plus(value),
        json.dumps(value)[1:-1],
    }
    return {form for form in forms if len(form) >= MIN_LENGTH}
