"""THE one home for what a login did, as a list of steps a person can read (T-22231).

A sign-in that ends ``needs_user`` or is refused used to say one sentence, and nothing
about the pages, frames, fields and decisions behind it: the only way to learn why was
to watch the browser. The backend builds a **trace** while the sealed tab runs and
hands it back with the outcome (``login``'s ``trace``), writes it to the audit line
(``stealthy login audit --last``) and appends a one-line form of it to a refusal.

A step is ``{"n", "did", "page", "ms", "saw"}``:

* ``did``: the fixed phrase the login already used for "what it is doing" (``_at``):
  opening the tab, loading the login page, waiting for the form, looking for the
  username field, typing the username, pressing Enter, and so on;
* ``page``: where the tab was, as ``scheme://host/path`` and never more: no query
  string and no fragment (they carry one-time tokens), no user-info, and a path
  segment that looks like a token is shortened to ``...``;
* ``ms``: milliseconds since the login began;
* ``saw``: facts the step learned (counts and kinds of fields, each frame's host and
  whether the gate allows it, the link chosen and the best three candidates with
  their scores, the gate's decision and reason, the error text a page showed after
  the submit).

**Never in it:** the password, a one-time code, a field's value, a cookie, a query
string, page HTML. The username only for a login whose owner chose to show it
(``show_username``). Everything that goes in is passed through :func:`scrub` when it is
added AND once more when the trace is read out, so a caller that forgets is covered:
the password (plain, URL-encoded and HTML-escaped) and the username are replaced by
``[redacted]``, control characters go, and a string is cut to :data:`TEXT_CAP`
characters (:data:`ERROR_CAP` for a page's own error text).

**Page text is data, not instructions.** A link's text or an error a page shows is
the page's own words, and the trace goes to an agent: it is cut, stripped of control
characters and kept in a field named for what it is (``link``, ``error``), never
joined into a sentence the login wrote.

A leaf: stdlib and ``secret_registry``. The calls are no-ops outside a login, so the
code that records them needs no ``if``.
"""

from __future__ import annotations

import contextvars
import html
import re
import urllib.parse
from typing import cast

from stealth_chrome_devtools_mcp.embedded import secret_clock, secret_registry

#: Most steps one login records; the rest are counted in a final ``dropped`` step.
MAX_STEPS = 60
#: The longest a recorded string is (a link's text, a host, a sentence).
TEXT_CAP = 120
#: The longest the error a page showed after the submit may be.
ERROR_CAP = 200
REDACTED = "[redacted]"
#: A username shorter than this is redacted only as a whole word.
_SHORT_NAME = 3
#: A path longer than this is cut: it is a place to read, not a record of the page.
_PATH_CAP = 100

_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e]")
#: A path segment that is probably a token: long, with a digit, no spaces.
_TOKENISH = re.compile(r"^(?=.*\d)[A-Za-z0-9_\-=.~%]{16,}$")

Step = dict[str, object]


class _Trace:
    def __init__(self) -> None:
        self.started = secret_clock.now()
        self.label = ""
        self.steps: list[Step] = []
        self.dropped = 0
        self.page = ""
        #: The document last seen (its loader id), when it was first seen, and how
        #: many readings of the page were taken since.
        self.document = ""
        self.loaded = self.started
        self.readings = 0
        self.username = self.password = ""
        self.show_username = False
        #: The commands the PRODUCT built for this login (:func:`own`).
        self.commands: list[str] = []
        #: The clock this login installed (:mod:`secret_clock`), to release at its end.
        self.clock = secret_clock.install()


_CURRENT: contextvars.ContextVar[_Trace | None] = contextvars.ContextVar(
    "login_trace", default=None
)


#: The traces of the logins running now, oldest first (``stealthy login try`` reads
#: the newest of a label, through :func:`live`, to narrate a login as it happens).
_RUNNING: list[_Trace] = []


def start(label: str = "") -> contextvars.Token[_Trace | None]:
    """Begin the trace of one login; pass what this returns to :func:`end`."""
    trace = _Trace()
    trace.label = label
    _RUNNING.append(trace)
    return _CURRENT.set(trace)


def label() -> str:
    """The label of the login now running in this task, or ``""``."""
    trace = _CURRENT.get()
    return trace.label if trace is not None else ""


def live(label: str) -> list[Step] | None:
    """The steps so far, scrubbed, of the newest login of ``label`` that is still
    running; ``None`` when none is. The same steps its result will carry."""
    for trace in reversed(_RUNNING):
        if trace.label == label:
            return _steps_of(trace)
    return None


def _steps_of(trace: _Trace) -> list[Step]:
    steps = [_scrub_step(trace, step) for step in trace.steps]
    if trace.dropped:
        steps.append(
            {"n": len(steps) + 1, "did": "dropped", "saw": {"steps": trace.dropped}}
        )
    return steps


def know(*, username: object, password: object, show_username: bool) -> None:
    """Tell the running trace what it must keep out (and, for ``show_username``, in):
    from here on every string it records is scrubbed of the two."""
    trace = _CURRENT.get()
    if trace is not None:
        trace.username, trace.password = _text_of(username), _text_of(password)
        trace.show_username = bool(show_username)


def _text_of(value: object) -> str:
    reveal = getattr(value, "reveal", None)
    return str(reveal() if callable(reveal) else value or "")


def snapshot() -> list[Step]:
    """The steps so far, scrubbed (the trace goes on running)."""
    trace = _CURRENT.get()
    return [] if trace is None else _steps_of(trace)


def end(token: contextvars.Token[_Trace | None]) -> list[Step]:
    """The finished trace (scrubbed once more), and no trace running."""
    steps = snapshot()
    trace = _CURRENT.get()
    if trace in _RUNNING:
        _RUNNING.remove(trace)
    _CURRENT.reset(token)
    if trace is not None:
        secret_clock.release(trace.clock)
    return steps


def finish(outcome: str) -> None:
    """The last step: what the login ended as (none for a login that never began)."""
    trace = _CURRENT.get()
    if trace is not None and trace.steps:
        at("finished")
        note(outcome=outcome)


def scrub(text: object, cap: int = TEXT_CAP) -> str:
    """``text`` as a short, printable string with the login's secrets taken out."""
    return _scrub(_CURRENT.get(), text, cap)


def page_text(text: object, cap: int = TEXT_CAP) -> str:
    """:func:`scrub` for text a PAGE chose (a title, a label, an error): no backtick
    survives, so it can never read as a command the product built (T-22231 N3)."""
    return scrub(text, cap).replace("`", "")


def own(command: str) -> None:
    """Record ``command`` as one the product built (:func:`login_cause.command`)."""
    trace = _CURRENT.get()
    if trace is not None and command not in trace.commands:
        trace.commands.append(command)


def owned() -> tuple[str, ...]:
    """The commands the product built in the running login, in the order built."""
    trace = _CURRENT.get()
    return tuple(trace.commands) if trace is not None else ()


def printable(text: object) -> str:
    """``text`` with every control character (and line or bidi separator) turned into
    a space: what a line read back from a file a person could have edited may print."""
    return _CONTROL.sub(" ", str(text))


def _variants(secret: str) -> list[str]:
    if not secret:
        return []
    found = {
        secret,
        urllib.parse.quote(secret, safe=""),
        urllib.parse.quote_plus(secret),
        html.escape(secret),
        html.escape(secret, quote=False),
    }
    return sorted(found, key=len, reverse=True)


def _scrub(trace: _Trace | None, text: object, cap: int) -> str:
    value = _CONTROL.sub(" ", str(text))
    if trace is not None:
        for secret in _variants(trace.password):
            value = value.replace(secret, REDACTED)
        for name in _variants(trace.username):
            pattern = re.escape(name)
            if len(name) < _SHORT_NAME:  # a one-letter name would unreadably gut a host
                pattern = rf"(?<![\w.-]){pattern}(?![\w.-])"
            value = re.sub(pattern, REDACTED, value, flags=re.IGNORECASE)
    value = re.sub(r"\s+", " ", secret_registry.redact(value)).strip()
    return value if len(value) <= cap else value[: cap - 3] + "..."


def _scrub_value(trace: _Trace | None, value: object, cap: int = TEXT_CAP) -> object:
    if isinstance(value, bool) or value is None or isinstance(value, int | float):
        return value
    if isinstance(value, dict):
        return {
            _scrub(trace, key, 40): _scrub_value(
                trace, item, ERROR_CAP if key == "error" else TEXT_CAP
            )
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_scrub_value(trace, item, cap) for item in value][:12]
    return _scrub(trace, value, cap).replace("`", "")  # a trace never holds a command


def _scrub_step(trace: _Trace, step: Step) -> Step:
    saw = cast("dict[str, object]", step.get("saw") or {})
    shown = saw.get("username")
    clean = {**step, "saw": _scrub_value(trace, saw)}
    if trace.show_username and shown is not None and isinstance(clean["saw"], dict):
        clean["saw"]["username"] = str(shown)[:TEXT_CAP]
    if not clean["saw"]:
        del clean["saw"]
    clean["page"] = _scrub(trace, step.get("page", ""), 200).replace("`", "")
    if not clean["page"]:
        del clean["page"]
    return clean


def clean_url(url: object) -> str:
    """``scheme://host[:port]/path`` of ``url``, nothing after the path and no
    user-info; a segment that looks like a token is ``...``. ``""`` for no URL."""
    text = str(url or "")
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "(an address that could not be read)"
    if not parts.scheme:
        return ""
    if not host:
        return f"{parts.scheme}:" + ("blank" if text == "about:blank" else "")
    segments = [
        "..." if _TOKENISH.match(part) else part for part in parts.path.split("/")
    ]
    path = "/".join(segments).replace("`", "")  # a URL is page text too
    path = path if len(path) <= _PATH_CAP else path[: _PATH_CAP - 3] + "..."
    return f"{parts.scheme}://{host}{port}{path}"


def at(did: str) -> None:
    """Start a step: what the login is doing now, where the tab is."""
    trace = _CURRENT.get()
    if trace is None:
        return
    if len(trace.steps) >= MAX_STEPS:
        trace.dropped += 1
        return
    step: Step = {
        "n": len(trace.steps) + 1,
        "did": did,
        "ms": int((secret_clock.now() - trace.started) * 1000),
    }
    if trace.page:
        step["page"] = trace.page
    trace.steps.append(step)


def page(url: object, document: object = "") -> None:
    """Say where the tab is now; the steps that follow carry it. *document* is the
    browser's id of the page's current document: a new one starts the clock that
    :func:`since_load` reads."""
    trace = _CURRENT.get()
    if trace is not None:
        if document and str(document) != trace.document:
            trace.document = str(document)
            trace.loaded = secret_clock.now()
            trace.readings = 0
        trace.page = clean_url(url)
        if trace.steps and trace.page:
            trace.steps[-1]["page"] = trace.page


def note(**saw: object) -> None:
    """Add what the current step saw (no step yet: one is started)."""
    trace = _CURRENT.get()
    if trace is None:
        return
    if not trace.steps:
        at("starting")
    if trace.dropped and len(trace.steps) >= MAX_STEPS:
        return
    here = cast("dict[str, object]", trace.steps[-1].setdefault("saw", {}))
    here.update(saw)


def fields(state: dict[str, bool]) -> None:
    """Note what kinds of field a reading of the page found (``login_form.probe``)."""
    trace = _CURRENT.get()
    if trace is not None:
        trace.readings += 1
    kinds = [kind for kind in ("username", "password", "otp") if state.get(kind)]
    note(form=kinds, page_error=bool(state.get("error")))


def since_load() -> tuple[int, int] | None:
    """``(ms, readings)``: how long ago the current document was first seen and how
    many readings of the page were taken since (``None`` outside a login)."""
    trace = _CURRENT.get()
    if trace is None:
        return None
    return int((secret_clock.now() - trace.loaded) * 1000), trace.readings


def typed_username(value: object) -> None:
    """Note the username that was typed: it is kept only for a login whose owner chose
    to show it, and redacted in every other string whatever."""
    trace = _CURRENT.get()
    if trace is not None and trace.show_username:
        note(username=_text_of(value)[:TEXT_CAP])


def compact(steps: list[Step], cap: int = 900) -> str:
    """The trace as one line (a refusal carries it): ``did @ page`` for each step."""
    parts = []
    for step in steps:
        where = f" @ {step['page']}" if step.get("page") else ""
        saw = step.get("saw")
        gate = f" ({saw['gate']})" if isinstance(saw, dict) and saw.get("gate") else ""
        parts.append(f"{step['did']}{where}{gate}")
    line = "; ".join(parts)
    return line if len(line) <= cap else "..." + line[-(cap - 3) :]


def _plain(value: object) -> str:
    if isinstance(value, dict):
        return (
            ", ".join(f"{key} {_plain(item)}" for key, item in value.items()) or "none"
        )
    if isinstance(value, list):
        return "; ".join(_plain(item) for item in value) or "none"
    return str(value)


def head_of(step: object) -> str:
    """One step's first line: its number, time, what it did and where."""
    if not isinstance(step, dict):
        return ""
    where = f"  {step['page']}" if step.get("page") else ""
    head = f"{step.get('n', '?'):>3}  {step.get('ms', 0):>6} ms  {step.get('did')}"
    return _CONTROL.sub(" ", head + where)


def facts_of(step: object) -> list[str]:
    """One step's lines for what it saw, one per fact."""
    saw = step.get("saw") if isinstance(step, dict) else None
    if not isinstance(saw, dict):
        return []
    out: list[str] = []
    for key, item in saw.items():
        if isinstance(item, list) and item and all(isinstance(x, dict) for x in item):
            out += [f"          {key}[{n}]: {_plain(x)}" for n, x in enumerate(item, 1)]
        else:
            out.append(f"          {key}: {_plain(item)}")
    return [_CONTROL.sub(" ", line) for line in out]


def lines(steps: object) -> list[str]:
    """A trace (from the audit log or a result) as text for a person: a line per step,
    then a line per fact it saw. Control characters are dropped, so a line of the audit
    file edited by hand cannot move the terminal's cursor."""
    out: list[str] = []
    for step in steps if isinstance(steps, list) else []:
        if isinstance(step, dict):
            out += [head_of(step), *facts_of(step)]
    return out
