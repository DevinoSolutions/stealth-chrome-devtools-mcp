"""The login vault's entries, its in-memory unlock, freeze and audit (T-19366).

:mod:`vault_crypto` owns the file format; this module owns what the plaintext
MEANS and the one fact that makes the vault safe to leave on a machine an agent
can run a shell on: **the key exists only in this process's memory**, put there
by a person typing the passphrase (``stealthy login unlock``) and gone when the
process exits, when :func:`lock` is called, or when the unlock's ``--for`` period
passes.

**Plaintext, version 1** (see the design's §3)::

    {"entries": {"<label>": {"kind": "password", "site", "login_url", "hosts",
                             "username", "password", "show_username", "frozen"},
                 "<label>": {"kind": "provider", "site", "via", "allow_consent"}}}

A password entry may leave out ``login_url`` (T-22231): it then names only its
``site`` and the backend finds the sign-in form itself. Its ``hosts`` (T-23723) are the
hosts the password may be typed on besides ``site`` and ``www.site``, which are always
allowed: the ones a person's ``add``, ``login pin`` or ``login edit --host`` recorded,
and an exact match, never a subdomain by default (:mod:`vault_site`). An entry written
before that has no ``hosts``; it reads as the site and ``www.site`` alone, and the first
write of the vault, by the CLI or by the backend (:func:`upgrade_entries`), gives it
``hosts`` holding exactly those two. **There is no new file format version:** ``v`` is
the container's (:mod:`vault_crypto`), an entry's keys are optional, and an older
release still opens and lists an entry that has ``hosts`` but ignores them (its
``login`` of a site-only entry still lets a subdomain join, as it did) and its CLI
refuses every write to the vault, naming the entry, until it is upgraded.

**What this module hands out.** Never a password as text: :func:`entry` wraps it
in :class:`secret_registry.Secret`; :func:`public_entries` (what ``list_logins``
shows a model) has no ``password`` key and has a ``username`` only for an entry
whose owner set ``show_username``. :func:`unlock` registers every password with
:mod:`secret_registry` so Sentry, the logs and the debug ring mask it from then
until :func:`lock`.

**The file is the truth.** Entries are read from ``vault.json`` on every call,
decrypted with the held key (no KDF, so cheap), so an edit by the CLI is seen by
the next login without a second unlock. A key that no longer opens the file (the
passphrase was changed) locks the vault. The backend writes the file through ONE
function, :func:`_rewrite`, for exactly three changes: :func:`freeze`, :func:`add_entry`
(a NEW password login, never an overwrite) and :func:`edit_entry` (what
:mod:`vault_edit` says an edit changes; never a stored password's destination).

The paths are module attributes read at call time, so a test points them at a
temporary directory.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import (
    backend_registry,
    backend_token,
    secret_registry,
    vault_crypto,
    vault_edit,
    vault_mode,
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Callable

VAULT_PATH = backend_registry.STATE_DIR / "vault.json"
AUDIT_PATH = backend_registry.STATE_DIR / "vault-audit.jsonl"

#: ``http://127.0.0.1`` passes the login URL and origin checks only while
#: ``STEALTH_MCP_VAULT_ALLOW_HTTP_LOOPBACK`` is true (the test suite; unsafe).
LOOPBACK_HOST = "127.0.0.1"

#: The most logins :func:`add_entry` lets the vault hold (a person with the passphrase
#: has no such limit): a flood through the passphrase-less route is bounded.
MAX_ENTRIES = 256
#: The audit line's ``caller`` for a login added or edited through the unlocked backend
#: by the CLI (``stealthy login add`` / ``edit``) and by the two tools.
ADD_CALLER = "stealthy vault add (unlocked backend)"
EDIT_CALLER = "stealthy login edit (unlocked backend)"
TOOL_ADD_CALLER = "add_login tool"
TOOL_EDIT_CALLER = "edit_login tool"

#: The length of a password the backend takes without the passphrase (the tools and
#: the routes; a person at the CLI has no such limit): at least what
#: :mod:`secret_registry` can mask, at most what any site takes.
PASSWORD_MIN = secret_registry.MIN_LENGTH
PASSWORD_MAX = 1024

_LABEL_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_HOST_RE = vault_site.HOST_RE
_KINDS = ("password", "provider")
_AUDIT_KEYS = ("label", "instance", "caller", "outcome")
#: The longest sentence an audit line keeps of what a login said.
_DETAIL_CAP = 600

_logger = logging.getLogger("stealth.vault_store")
_lock = threading.RLock()
_audit_lock = threading.Lock()
_key: bytes | None = None
_deadline: float | None = None  # time.monotonic(); None = until the process exits


class LabelTakenError(Exception):
    """:func:`add_entry` was given a label the vault already has."""


class VaultFullError(Exception):
    """:func:`add_entry` would pass :data:`MAX_ENTRIES`."""


class LabelMissingError(Exception):
    """:func:`edit_entry` was given a label the vault does not have."""


class HostsWidenedError(Exception):
    """:func:`edit_entry` would let a password the caller did not supply be typed on a
    host its login did not allow."""


class VaultLocked(Exception):  # noqa: N818  PERMANENT(the name the login tools and the plan share)
    """The vault has no key in memory (never unlocked, locked, or expired)."""


Entry = dict[str, object]


def loopback_allowed() -> bool:
    """Whether ``http://127.0.0.1`` is acceptable (the test-suite variable)."""
    return get_settings().vault_allow_http_loopback


# ---------------------------------------------------------------- validation


def validate(entries: dict[str, Entry]) -> None:
    """Raise ``ValueError`` naming the label and the rule for the first problem.

    The message never echoes a username or password."""
    if not isinstance(entries, dict):
        raise ValueError(  # noqa: TRY004  PERMANENT(validate's contract is one ValueError for every rule)
            "the vault's entries must be an object keyed by label"
        )
    for label, entry in entries.items():
        if not isinstance(label, str) or not _LABEL_RE.fullmatch(label):
            raise ValueError(
                f"entry {label!r}: label must be 1-63 characters of a-z, 0-9 and "
                "'-', starting with a letter or digit"
            )
        if not isinstance(entry, dict):
            raise _fail(label, "must be an object")
        kind = entry.get("kind")
        if kind not in _KINDS:
            raise ValueError(f"entry {label!r}: kind must be 'password' or 'provider'")
        _require_text(label, entry, "site")
        _check_flags(label, entry)
        if kind == "password":
            _validate_password_entry(label, entry)
        else:
            _validate_provider_entry(label, entry, entries)


def _fail(label: str, rule: str) -> ValueError:
    return ValueError(f"entry {label!r}: {rule}")


def _require_text(label: str, entry: Entry, field: str) -> None:
    value = entry.get(field)
    if not isinstance(value, str) or not value.strip():
        raise _fail(label, f"{field} must be a non-empty string")


def _check_flags(label: str, entry: Entry) -> None:
    for field in ("show_username", "allow_consent"):
        if field in entry and not isinstance(entry[field], bool):
            raise _fail(label, f"{field} must be true or false")
    if entry.get("frozen") is not None and not isinstance(entry["frozen"], str):
        raise _fail(label, "frozen must be null or a timestamp string")


def _validate_password_entry(label: str, entry: Entry) -> None:
    _require_text(label, entry, "username")
    _require_text(label, entry, "password")
    if why := home_url_problem(entry.get("site"), entry.get("home_url")):
        raise _fail(label, why)
    if entry.get("login_url") is None:
        _validate_site_entry(label, entry)
        return
    host = login_url_host(entry.get("login_url"))
    if host is None:
        raise _fail(
            label,
            "login_url must be an https:// URL without credentials "
            "(http://127.0.0.1 only when the test variable is set)",
        )
    hosts = entry.get("hosts")
    if (
        not isinstance(hosts, list)
        or not hosts
        or not all(isinstance(h, str) and _HOST_RE.fullmatch(h) for h in hosts)
    ):
        raise _fail(
            label,
            "hosts must be a non-empty list of bare lowercase hostnames "
            "(no scheme, port, path or wildcard)",
        )
    if host not in hosts:
        raise _fail(label, f"hosts must include the login URL's host {host}")


def _validate_site_entry(label: str, entry: Entry) -> None:
    """A password entry with no sign-in URL: its site, and the ``hosts`` a person
    recorded besides it, decide where it is typed."""
    why = vault_site.site_problem(entry.get("site"))
    if why:
        raise _fail(label, why)
    if "hosts" in entry and (why := vault_site.hosts_problem(entry["hosts"])):
        raise _fail(label, why)


def _validate_provider_entry(
    label: str, entry: Entry, entries: dict[str, Entry]
) -> None:
    if "password" in entry or "username" in entry:
        raise _fail(label, "a provider entry holds no secret and no username")
    via = entry.get("via")
    target = entries.get(via) if isinstance(via, str) else None
    if not isinstance(target, dict) or target.get("kind") != "password":
        raise _fail(label, "via must name a password entry")


#: Words this server's own answers are made of. A password equal to one would be masked
#: out of every answer for as long as the backend lives, so a caller who sent one would
#: break the tools' output for everyone. Compared lower case.
# T-28747: switch this to the shared helper that owns "words of this server's own
# answers" (the one the secret registry refuses) when it lands; this is the one place.
_PROTOCOL_WORDS = frozenset(
    [
        "instance_id",
        "tab_id",
        "success",
        "error",
        "status",
        "message",
        "result",
        "data",
        "label",
        "site",
        "hosts",
        "fields",
        "logins",
        "added",
        "edited",
        "true",
        "false",
        "none",
        "null",
    ]
)


def password_problem(value: object) -> str | None:
    """Why *value* cannot be a password the backend takes without the passphrase, else
    ``None``: not text, not :data:`PASSWORD_MIN` to :data:`PASSWORD_MAX` characters
    (shorter cannot be masked from a log; longer is not a password), or a word the
    server's own answers are made of (masking it would blank those answers). The
    sentence names the rule, never the value, so it may be told to a caller whatever
    was sent."""
    if not isinstance(value, str) or not PASSWORD_MIN <= len(value) <= PASSWORD_MAX:
        return f"a password must be {PASSWORD_MIN} to {PASSWORD_MAX} characters"
    if value.lower() in _PROTOCOL_WORDS:
        return (
            "that password is a word the server's own answers are made of "
            "(it would be hidden from every answer); choose another"
        )
    return None


def problem(field: str, value: str) -> str | None:
    """Why *value* cannot be an entry's ``label`` or ``login_url`` (or a bare ``add``'s
    first word, ``target``), else ``None``:
    the CLI asks again at once, not after the secrets were typed."""
    if field == "label" and not _LABEL_RE.fullmatch(value):
        return "a label is 1-63 characters of a-z, 0-9 and '-', not starting with '-'"
    if field == "login_url" and login_url_host(value) is None:
        return "the sign-in page must be an https:// URL without credentials"
    if field == "target":  # a bare `add`'s one question: read as its first word is
        try:
            word = vault_site.parse_target(value)
        except vault_site.SiteError as exc:
            return str(exc)
        if word.login_url:
            return problem("login_url", word.login_url)
        return problem("label", word.label) if word.label else None
    return None


def home_url_problem(site: object, url: object) -> str | None:
    """Why *url* cannot be a password login's ``home_url`` (the one page that shows the
    account, asked once a sign-in was typed), else ``None``; ``None`` or ``""`` is
    "none". An address on the login's own site (or a subdomain), https, with no
    credentials, query or fragment. It is only ever READ: never typed into, never added
    to the hosts a password may be typed on."""
    if url is None or url == "":
        return None
    host = login_url_host(url)
    if host is None or not isinstance(url, str):
        return "home_url must be an https:// page address without credentials"
    parts = urllib.parse.urlsplit(url)
    if parts.query or parts.fragment:
        return "home_url is a page address: no query string or fragment"
    base = str(site or "").removeprefix("www.")
    if not base or not vault_site.host_in_site(host, base):
        return (
            f"home_url must be on {base or 'the login'}'s site (or a subdomain of it)"
        )
    return None


def login_url_host(url: object) -> str | None:
    """The lower-case host of an acceptable login URL, else ``None``."""
    if not isinstance(url, str):
        return None
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    host = parts.hostname
    if not host or parts.username is not None or parts.password is not None:
        return None
    if parts.scheme == "https":
        return host
    if parts.scheme == "http" and host == LOOPBACK_HOST and loopback_allowed():
        return host
    return None


# ---------------------------------------------------------------- the key


def unlock(key: bytes, ttl_seconds: float | None) -> int:
    """Hold ``key`` in memory, after proving it opens the vault file.

    Raises :class:`vault_crypto.VaultError` (and changes nothing) for a missing
    file, a wrong key or a damaged file, and :class:`vault_mode.CallerError` when this
    backend has run caller Python (T-19366, A4). Registers every password with
    :mod:`secret_registry`. Returns the number of entries.
    """
    if ttl_seconds is not None and not ttl_seconds > 0:
        raise ValueError("ttl_seconds must be a positive number of seconds")
    # A4: a backend that ran caller Python holds nothing a key may be given to; this
    # is the one place a key enters a backend, so a direct POST cannot skip it.
    taint = vault_mode.ran()
    if taint is not None:
        raise vault_mode.CallerError(vault_mode.TAINTED.format(tool=taint))
    entries = _entries_of(vault_crypto.open_sealed(key, _read_document()))
    with _lock:
        global _key, _deadline  # noqa: PLW0603  PERMANENT(the key lives only in this module's memory)
        _key = bytes(key)
        _deadline = None if ttl_seconds is None else time.monotonic() + ttl_seconds
    _register_passwords(entries)
    return len(entries)


def is_unlocked() -> bool:
    """Whether a key is held (an expired unlock is dropped first)."""
    _expire()
    with _lock:
        return _key is not None


def lock() -> None:
    """Drop the key and forget every registered secret."""
    global _key, _deadline  # noqa: PLW0603  PERMANENT(the key lives only in this module's memory)
    with _lock:
        _key = None
        _deadline = None
    secret_registry.clear()


def vault_id() -> str | None:
    """Which vault file this is: 16 hex characters of the digest of its key-derivation
    salt (public, and kept by every rewrite), or ``None`` without a readable file. A
    CLI and a backend with different home directories read different files, and this is
    how they tell."""
    try:
        kdf = vault_crypto.read_file(VAULT_PATH).get("kdf")
    except vault_crypto.VaultError:
        return None
    salt = kdf.get("salt") if isinstance(kdf, dict) else None
    if not isinstance(salt, str):
        return None
    return hashlib.sha256(str(salt).encode("utf-8")).hexdigest()[:16]


def status() -> dict[str, object]:
    """``{"exists", "unlocked", "expires_in", "vault"}``; locks first if the unlock
    expired. ``exists`` is vault mode's own question (:func:`vault_mode.vault_exists`),
    ``vault`` is :func:`vault_id`."""
    _expire()
    with _lock:
        unlocked = _key is not None
        expires_in = (
            None
            if _deadline is None or not unlocked
            else max(0.0, _deadline - time.monotonic())
        )
    return {
        "exists": vault_mode.vault_exists(),
        "unlocked": unlocked,
        "expires_in": expires_in,
        "vault": vault_id(),
    }


def _expire() -> None:
    with _lock:
        expired = _deadline is not None and time.monotonic() >= _deadline
    if expired:
        lock()


# ---------------------------------------------------------------- reading


def public_entries() -> list[dict[str, object]]:
    """What a model may see: label, kind, site, ``hosts`` and ``login_url_host`` (a
    password login: where its password may be typed, and the host of its sign-in page,
    so a host an agent planted is SEEN), ``via`` (providers), ``frozen`` and, only when
    the owner set ``show_username``, the username. Never a password. Raises
    :class:`VaultLocked`."""
    _header, entries = _load()
    rows: list[dict[str, object]] = []
    for label in sorted(entries):
        entry = entries[label]
        row: dict[str, object] = {
            "label": label,
            "kind": entry.get("kind"),
            "site": entry.get("site"),
        }
        if entry.get("kind") == "provider":
            row["via"] = entry.get("via")
        if entry.get("kind") == "password":
            row.update(where_typed(entry))
        row["frozen"] = entry.get("frozen")
        if entry.get("kind") == "password" and entry.get("show_username") is True:
            row["username"] = entry.get("username")
        rows.append(row)
    return rows


def hosts_shown(entry: Entry) -> list[str]:
    """Where *entry*'s password may be typed, in order: none for a login with no
    password, and for one whose site cannot say (a hand-edited file). The ONE reading
    of that for a list, an answer and the widening check."""
    if entry.get("kind") != "password":
        return []
    try:
        return vault_site.hosts_of(entry)
    except (vault_site.SiteError, KeyError, TypeError):
        return []


def where_typed(entry: Entry) -> dict[str, object]:
    """``{"hosts": [...], "login_url_host": host | None}`` of a password login: every
    place its password may be typed and the host of its sign-in page. What
    ``list_logins``, ``stealthy login list`` and the answers of ``add_login`` and
    ``edit_login`` show, so a host that was planted is seen. No secret.

    When any host is a subdomain other than ``www`` (``accounts.example.com``), two more
    keys say so: ``subdomains`` and a ``note``. The rule takes a subdomain of the site,
    and on a site that gives its users subdomains (a blogging or hosting site) another
    person runs ``anyone.that-site.com``: that is the one case the rule cannot tell from
    the site's own ``accounts.`` host, so it is shown, not decided."""
    hosts = hosts_shown(entry)
    shown: dict[str, object] = {
        "hosts": hosts,
        "login_url_host": login_url_host(entry.get("login_url")),
    }
    site = str(entry.get("site", "")).removeprefix("www.")
    subdomains = [h for h in hosts if site and h not in (site, f"www.{site}")]
    if subdomains:
        shown["subdomains"] = subdomains
        shown["note"] = (
            f"{', '.join(subdomains)} is a subdomain of {site}: if {site} gives its "
            "users their own subdomains, check that it is the one meant"
        )
    return shown


def where_typed_now(label: str) -> dict[str, object]:
    """:func:`where_typed` of the login *label* as the vault holds it now. Raises
    :class:`VaultLocked`, or ``KeyError`` for an unknown label."""
    _header, entries = _load()
    return where_typed(entries[label])


def entry(label: str) -> Entry:
    """A COPY of the full entry, its password wrapped in a ``Secret``.

    Raises :class:`VaultLocked`, or ``KeyError`` for an unknown label."""
    _header, entries = _load()
    found = copy.deepcopy(entries[label])
    if isinstance(found.get("password"), str):
        found["password"] = secret_registry.Secret(found["password"])
    return found


def _load() -> tuple[dict[str, object], dict[str, Entry]]:
    """``(header, entries)`` from the file under the held key, or VaultLocked."""
    _expire()
    key = _key
    if key is None:
        raise VaultLocked("the login vault is locked")
    try:
        document = _read_document()
        entries = _entries_of(vault_crypto.open_sealed(key, document))
    except vault_crypto.VaultError as exc:
        lock()
        raise VaultLocked("the login vault no longer opens with the held key") from exc
    _register_passwords(entries)
    return vault_crypto.header_of(document), entries


def _read_document() -> vault_crypto.Document:
    return vault_crypto.read_file(VAULT_PATH)


def _entries_of(plaintext: vault_crypto.Document) -> dict[str, Entry]:
    entries = plaintext.get("entries")
    if not isinstance(entries, dict):
        raise vault_crypto.VaultError("the vault file is not a valid vault document")
    return entries


def _register_passwords(entries: dict[str, Entry]) -> None:
    for entry_ in entries.values():
        password = entry_.get("password") if isinstance(entry_, dict) else None
        if isinstance(password, str):
            secret_registry.register(password)


# ---------------------------------------------------------------- writing


def upgrade_entries(entries: dict[str, Entry]) -> int:
    """Give every site-only password entry that has no ``hosts`` the two it always
    meant (``site`` and ``www.site``); how many were changed. Run by every write of the
    vault, the CLI's and the backend's, so an entry written before ``hosts`` were
    recorded is upgraded by the first write after it and a person can read what it
    allows (``stealthy login list``). It never widens an entry: those two are what the
    gate already was, and an entry whose site cannot bound a password is left for
    :func:`validate` to refuse."""
    changed = 0
    for found in entries.values():
        if (
            isinstance(found, dict)
            and found.get("kind") == "password"
            and found.get("login_url") is None
            and "hosts" not in found
            and vault_site.site_problem(found.get("site")) is None
        ):
            found["hosts"] = vault_site.default_hosts(str(found["site"]))
            changed += 1
    return changed


_REWRITE_ATTEMPTS = 5


def _rewrite(change: Callable[[dict[str, Entry]], None], gave_up: str) -> None:
    """THE one write the backend makes to the vault file: read it, open it under the
    held key, let *change* alter the entries, and replace it.

    **It never overwrites someone else's write.** The file is replaced only if it
    still is the version that was read (:func:`vault_crypto.write_file`'s ``expect``,
    under the lock the CLI's writes take too); when a ``stealthy login edit`` landed
    in between, *change* is applied again to what that edit wrote. Every top-level key
    of the plaintext is kept, not only ``entries``. An exception *change* raises
    leaves the file alone. Raises :class:`VaultLocked`, or
    :class:`vault_crypto.VaultError` (*gave_up*) when the file will not hold still."""
    for _attempt in range(_REWRITE_ATTEMPTS):
        with _lock:
            _expire()
            key = _key
            if key is None:
                raise VaultLocked("the login vault is locked")
            try:
                document = _read_document()
                plaintext = vault_crypto.open_sealed(key, document)
            except vault_crypto.VaultError as exc:
                lock()
                raise VaultLocked(
                    "the login vault no longer opens with the held key"
                ) from exc
            entries = _entries_of(plaintext)
            _register_passwords(entries)
            change(entries)
            upgrade_entries(entries)  # the entry just added too
            header = vault_crypto.header_of(document)
            try:
                vault_crypto.write_file(
                    VAULT_PATH,
                    vault_crypto.seal(key, header, plaintext),
                    expect=document.get("nonce"),
                )
            except vault_crypto.VaultChanged:
                continue
            _register_passwords(entries)  # a new password is masked from here on
            return
    raise vault_crypto.VaultError(gave_up)


def freeze(label: str) -> None:
    """Mark ``label`` frozen (a login was rejected) and rewrite the vault file under
    the held key (:func:`_rewrite`). ``KeyError`` for an unknown label."""

    def mark(entries: dict[str, Entry]) -> None:
        stamp = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
        entries[label]["frozen"] = stamp

    _rewrite(mark, "the vault file kept changing; nothing was frozen")


#: What a refusal says when a sign-in page or a host is of another site: the one thing
#: an agent cannot do, and the one command a person runs.
PAGE_ELSEWHERE = (
    "the sign-in page must be on the login's site (or a subdomain of it): a person "
    "adds a login for a page on another site with `stealthy login add` at a terminal"
)
HOST_ELSEWHERE = (
    "every host a password may be typed on must be the login's site or a subdomain of "
    "it: a person records any other with `stealthy login add` or `stealthy login "
    "edit` at a terminal"
)


def entry_site_problem(entry: Entry, kept: frozenset[str] = frozenset()) -> str | None:
    """Why the entry's site cannot hold what it says (a sign-in page on another site, a
    recorded host of another site), else ``None``. Judged for every login the backend
    adds or edits without the passphrase, so a login cannot be created that sends a
    password somewhere its site does not own.

    **Every** host the entry records is judged, with a sign-in page or without one (a
    page's host was judged alone before, and ``hosts`` beside it could name any site).
    *kept* is what a person already allowed (an edit passes the login's hosts from
    before it): those stay, whatever they are, and nothing of another site is ever
    added to them."""
    site = str(entry["site"]).removeprefix("www.")
    host = login_url_host(entry.get("login_url"))
    if (
        host
        and host not in kept
        and (
            vault_site.site_problem(entry["site"])
            or not vault_site.host_in_site(host, site)
        )
    ):
        return PAGE_ELSEWHERE
    named = entry.get("hosts")
    if isinstance(named, list) and not all(
        str(h) in kept or vault_site.host_in_site(str(h), site) for h in named
    ):
        return HOST_ELSEWHERE
    return None


def add_entry(label: str, entry: Entry, caller: str = ADD_CALLER) -> int:
    """Add a NEW password login under the held key, through :func:`_rewrite`; returns
    how many logins the vault holds. **Add only**: a label that is there raises
    :class:`LabelTakenError` and the file is not touched, so no login can be replaced,
    edited or unfrozen this way. Raises :class:`VaultLocked`,
    :class:`vault_mode.CallerError` (this backend ran caller Python),
    :class:`VaultFullError`, ``ValueError`` (the entry is not valid, by
    :func:`validate`) or :class:`vault_crypto.VaultError`. The add is audited, with
    the label and who it came through, never a secret."""
    taint = vault_mode.ran()
    if taint is not None:
        raise vault_mode.CallerError(vault_mode.TAINTED.format(tool=taint))
    validate({label: entry})
    if entry.get("kind") != "password":
        raise ValueError("only a password login is added this way")
    if why := password_problem(entry.get("password")) or entry_site_problem(entry):
        raise ValueError(why)
    count = 0

    def append(entries: dict[str, Entry]) -> None:
        nonlocal count
        if label in entries:
            raise LabelTakenError(label)
        if len(entries) >= MAX_ENTRIES:
            raise VaultFullError(MAX_ENTRIES)
        entries[label] = copy.deepcopy(entry)
        count = len(entries)

    _rewrite(append, "the vault file kept changing; nothing was added")
    where = f"site {entry['site']}; hosts {', '.join(vault_site.hosts_of(entry))}"
    audit(label, "-", caller, "added", facts={"detail": where})
    return count


def edit_entry(
    label: str, changes: dict[str, object], caller: str = EDIT_CALLER
) -> list[str]:
    """Change an EXISTING login under the held key, through :func:`_rewrite`; returns
    the names of the fields that were changed. What an edit means is
    :mod:`vault_edit`'s; what the backend takes without the passphrase is
    :data:`vault_edit.BACKEND_FIELDS`.

    **It never moves a password somewhere new on the caller's say-so, and a new
    password does not change that.** A change that would let the login be typed on a
    host it did not allow before (a sign-in page or ``hosts`` on another host, or a
    subdomain not recorded) is refused with :class:`HostsWidenedError`, whether or not
    the same change replaces the password: a host left behind by an edit that swapped in
    a junk password would receive the real one when its owner restored it. Narrowing,
    or choosing among the hosts already allowed, is taken. Raises
    :class:`LabelMissingError`, :class:`VaultLocked`, :class:`vault_mode.CallerError`
    (this backend ran caller Python), ``ValueError`` (:class:`vault_edit.EditError`,
    or the result is not a valid vault by :func:`validate`) or
    :class:`vault_crypto.VaultError`. Audited with the label, who it came through
    and the NAMES of the fields, never a value."""
    taint = vault_mode.ran()
    if taint is not None:
        raise vault_mode.CallerError(vault_mode.TAINTED.format(tool=taint))
    given = {
        field: value
        for field, value in changes.items()
        if value is not None and not (field == vault_edit.UNFREEZE and value is False)
    }
    if "password" in given and (why := password_problem(given["password"])):
        raise vault_edit.EditError(why, ("password",))
    outside = sorted(set(given) - vault_edit.BACKEND_FIELDS)
    if outside or not given:
        raise vault_edit.EditError(
            f"{', '.join(outside)}: not something this changes without the passphrase"
            if outside
            else "nothing to change"
        )

    def alter(entries: dict[str, Entry]) -> None:
        if label not in entries:
            raise LabelMissingError(label)
        target = entries[label]
        before = frozenset(hosts_shown(target))
        vault_edit.apply_changes(target, given)
        validate(entries)
        if frozenset(hosts_shown(target)) - before:
            raise HostsWidenedError(label)
        if why := entry_site_problem(target, before):
            raise ValueError(why)

    _rewrite(alter, "the vault file kept changing; nothing was edited")
    fields = sorted(given)
    audit(
        label, "-", caller, "edited", facts={"detail": f"fields: {', '.join(fields)}"}
    )
    return fields


def _audit_facts(facts: dict[str, str] | None) -> dict[str, str]:
    """The login's ``cause``, ``next`` command and ``detail`` sentence for the audit
    line (only those three keys, as text, the sentence cut to 600 characters)."""
    given = facts or {}
    return {
        key: str(given[key])[:_DETAIL_CAP]
        for key in ("cause", "next", "detail")
        if given.get(key)
    }


def audit(  # noqa: PLR0913  PERMANENT(the audit line's fields are its signature; callers pass them by keyword)
    label: str,
    instance_id: str,
    caller: str,
    outcome: str,
    host: str | None = None,
    trace: list[dict[str, object]] | None = None,
    facts: dict[str, str] | None = None,
) -> None:
    """Append one line to the audit log: time, label, instance, caller, outcome, the
    ``host`` a sign-in form was found on when a walk of the site found it, and the
    login's ``trace`` (T-22231: ``login_trace``, the steps the sealed tab took).

    Never a secret; a username only inside the trace of a login whose owner chose
    ``show_username``. Best effort: a log that cannot be written is reported (without
    detail) and does not break the login."""
    record = {
        "time": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        **dict(zip(_AUDIT_KEYS, (label, instance_id, caller, outcome), strict=True)),
        **({"host": host} if host else {}),
        **({"trace": trace} if trace else {}),
        **_audit_facts(facts),
    }
    line = secret_registry.redact(json.dumps(record, separators=(",", ":"))) + "\n"
    try:
        with _audit_lock:
            created = not AUDIT_PATH.exists()
            AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(
                AUDIT_PATH, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
            )
            with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
                if created:
                    backend_token.owner_only(AUDIT_PATH)
                handle.write(line)
    except (OSError, ToolError) as exc:
        _logger.warning(
            "a vault audit line could not be written (%s)", type(exc).__name__
        )
