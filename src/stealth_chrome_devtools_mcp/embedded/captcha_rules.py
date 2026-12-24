"""The user's own captcha rules: ``~/.stealth-mcp/captcha-rules.json``.

The clicker finds a provider's iframe and a plain "I'm not a robot" checkbox on
its own (``captcha_clicker``, ``captcha_checkbox``). A widget neither finds -- a
site's own button, a checkbox that does not say what it is -- is named here by the
person who knows the site::

    [
      {"host": "example.com", "selector": "button.verify", "note": "example's gate"},
      {"host": "127.0.0.1", "selector": "#go"}
    ]

``host`` is a bare host name; it matches that host and every subdomain of it
(``example.com`` matches ``www.example.com``, not ``notexample.com``). ``selector``
is a CSS selector; on a page of a matching host the first VISIBLE element it matches
(in the page or a same-origin frame) is clicked by the clicker's own path, with its
retry rules. ``note`` is optional and is shown as the click's ``label``.

**Nothing writes this file.** The product never learns a rule, edits or creates the
file; a missing file is the normal state. A file that cannot be used is logged ONCE
(per version of the file, as a warning naming the problem) and ignored, and an entry
that cannot be used is skipped and named in the same warning: it never raises into
the scan. The file is re-read when its modification time or size changes, so an edit
takes effect without a restart.

The directory is ``backend_registry.STATE_DIR`` read at call time, so a test that
redirects it redirects this file too.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import backend_registry
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from pathlib import Path

RULES_FILE = "captcha-rules.json"


def rules_path() -> Path:
    return backend_registry.STATE_DIR / RULES_FILE


@dataclass(frozen=True)
class Rule:
    host: str
    selector: str
    note: str = ""

    @property
    def label(self) -> str:
        return self.note or self.selector


def host_matches(page_host: str, rule_host: str) -> bool:
    """Whether a page at *page_host* is on *rule_host*: that host or a subdomain."""
    page, rule = page_host.lower().rstrip("."), rule_host.lower().rstrip(".")
    return bool(rule) and (page == rule or page.endswith("." + rule))


def _entry(index: int, item: object) -> tuple[Rule | None, str | None]:
    """``(rule, None)`` for a usable entry, ``(None, why)`` for one that is not."""
    where = f"rule {index + 1}"
    if not isinstance(item, dict):
        return None, f"{where} is not an object"
    host, selector, note = item.get("host"), item.get("selector"), item.get("note", "")
    if not isinstance(host, str) or not host.strip():
        return None, f'{where} has no "host" (a host name such as example.com)'
    host = host.strip().lower()
    if any(mark in host for mark in "/:*? ") or host.startswith("."):
        return None, (
            f'{where}: "host" must be a bare host name such as example.com, '
            f"not {host!r} (no scheme, path, port or wildcard)"
        )
    if not isinstance(selector, str) or not selector.strip():
        return None, f'{where} has no "selector" (a CSS selector)'
    if not isinstance(note, str):
        return None, f'{where}: "note" must be a string'
    return Rule(host=host, selector=selector.strip(), note=note.strip()), None


def parse(text: str) -> tuple[list[Rule], list[str]]:
    """``(rules, problems)`` of the file's *text*. A top level that is not a JSON
    list gives no rule; an entry that is unusable is skipped and named."""
    try:
        data = json.loads(text)
    except ValueError as err:
        return [], [f"not valid JSON ({err})"]
    if not isinstance(data, list):
        return [], ["the top level must be a list of {host, selector, note} objects"]
    rules: list[Rule] = []
    problems: list[str] = []
    for index, item in enumerate(data):
        rule, why = _entry(index, item)
        if rule is not None:
            rules.append(rule)
        elif why is not None:
            problems.append(why)
    return rules, problems


class RuleBook:
    """The rules of the file as it is now, read again when it changes."""

    def __init__(self) -> None:
        self._stamp: object = ()
        self._rules: list[Rule] = []

    def rules_for(self, host: str) -> list[Rule]:
        """The rules whose host *host* is on or under."""
        self._refresh()
        return [rule for rule in self._rules if host_matches(host, rule.host)]

    def _refresh(self) -> None:
        path = rules_path()
        try:
            seen = path.stat()
            stamp: object = (str(path), seen.st_mtime_ns, seen.st_size)
        except OSError:
            stamp = (str(path), None)  # no file: the normal state
        if stamp == self._stamp:
            return
        self._stamp, self._rules = stamp, []
        if stamp == (str(path), None):
            return
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as err:
            self._warn(path, [f"cannot be read ({type(err).__name__})"])
            return
        self._rules, problems = parse(text)
        if problems:
            self._warn(path, problems)

    @staticmethod
    def _warn(path: Path, problems: list[str]) -> None:
        debug_logger.log_warning(
            "captcha_rules",
            "load",
            f"{path} is not used as written: {'; '.join(problems)}",
        )


book = RuleBook()
