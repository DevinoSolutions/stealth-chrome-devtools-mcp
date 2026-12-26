"""The ``login`` verb (T-19366): a person's side of the login vault.

``stealthy login init | add | list | edit | remove | unlock | lock | status |
audit | destroy``, ``bind | export`` from ``cli_login_device`` and ``why`` from
``cli_login_why`` and ``try`` from ``cli_login_try``. The vault's
format and the meaning of an entry are ``embedded.vault_crypto``'s and
``embedded.vault_store``'s; this file is the
parser, the prompts and the one HTTP conversation with a running backend (the
unlock routes of ``embedded.vault_routes``). Its own module because ``cli.py`` is
at its line cap, on ``cli_supervise``'s precedent.

**The rule: no command prints a password, a passphrase or a key.** There is no
"show password" verb. Secrets are read from a hidden prompt, or from stdin with
``--password-stdin``, and are never an argument or an environment variable: the
parser has no ``--password VALUE`` option, and abbreviations are off so a
half-typed flag cannot turn into one.

**Vault mode (``embedded.vault_mode``).** While a vault file exists every raw or
unbounded tool capability is refused in every backend: caller Python, raw CDP,
browser switches off a short list, ``file:`` URLs, pickle exports and page
downloads outside one folder. So ``init`` names each in a few words before it asks for a
passphrase, refuses while any backend the registry knows has run caller Python
(or cannot say), and checks again once the file exists (one of the two always sees
the other); ``unlock`` and ``status`` run the same census; ``destroy`` locks every
backend the registry records and deletes the file, which turns the mode off.

**Who may type the passphrase.** ``init`` and ``unlock`` refuse to run unless
stdin is a terminal, so a script or an agent cannot feed them: the passphrase is a
person's, typed once. After that the backend holds the vault open, and ``add``,
``edit`` and ``list`` go through it with NO terminal and no passphrase (a password
comes on stdin, ``--password-stdin``; nothing here ever prints one). With no backend
holding it open a verb that needs the passphrase and has no terminal REFUSES at once
(``secret_prompt`` never waits on a console no pipe can answer), saying a person must
run ``unlock``. ``remove`` and the passphrase path (``--ask-passphrase``) ask for the
passphrase each time and rewrite the file themselves.

Module scope imports only the standard library; every ``embedded`` import is
inside the function that needs it, so building the parser for any other verb
costs nothing.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import urllib.parse
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp import (
    cli_login_account,
    cli_login_device,
    cli_login_edit,
    cli_login_fleet,
    cli_login_pin,
    cli_login_site,
    cli_login_try,
    cli_login_why,
    cli_style,
    secret_prompt,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from types import ModuleType

    import httpx

    from stealth_chrome_devtools_mcp.embedded.vault_crypto import Document

VERB = "login"
#: The same verb under the name of the thing: `stealthy vault unlock`.
ALIAS = "vault"

_DURATION = re.compile(r"(\d+(?:\.\d+)?)([smhd]?)")
_UNIT_SECONDS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
_AUDIT_DEFAULT_LINES = 20
_SHORT_PASSPHRASE = 12


class _RefusedError(Exception):
    """A failure the person is told about in one line (``code`` is the exit code),
    and, when there is something to do about it, one more (``hint``)."""

    def __init__(self, message: str, code: int = 1, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


class _NoBackendError(_RefusedError):
    """No backend answered (exit 3): the one refusal some verbs treat as news."""

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message, code=3, hint=hint)


# --------------------------------------------------------------------- parser


def duration(text: str) -> float:
    found = _DURATION.fullmatch(text.strip().lower())
    if found is None or float(found.group(1)) <= 0:
        raise ValueError(
            f"{text!r} is not a duration: use a number with s, m, h or d (8h)"
        )
    return float(found.group(1)) * _UNIT_SECONDS[found.group(2)]


def _secret_source(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from the first line of stdin instead of a hidden "
        "prompt (the only non-interactive way; never an argument)",
    )


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Contribute ``login`` to ``cli``'s ONE parser tree."""
    login = sub.add_parser(
        VERB,
        aliases=[ALIAS],
        allow_abbrev=False,
        help="the login vault: store logins an agent can use without ever "
        "seeing the password (stealthy login --help)",
        description="Store logins in an encrypted vault, and unlock it so agents "
        "can ask the backend to sign in by label. Nothing here prints a password. "
        "`stealthy vault ...` is the same command.",
    )
    verbs = login.add_subparsers(dest="login_command")
    login.set_defaults(login_help=login.print_help)  # bare `stealthy login`

    def verb(name: str, help_text: str) -> argparse.ArgumentParser:
        return verbs.add_parser(name, help=help_text, allow_abbrev=False)

    verb("init", "create the vault (asks for a new passphrase twice)")

    add = verb("add", "add a login; the password is asked for at a hidden prompt")
    add.epilog = (
        "Whatever is left out is asked for when this runs at a terminal; a bare "
        "`add` asks one question, the site or the sign-in page. "
        "`add amazon.ca` needs only the username and password: the label is the "
        "site's name (amazon), the sign-in form is found on the site, and the "
        "password is typed only on the hosts its sign-in was seen to use, which "
        "`add` prints (amazon.ca and www.amazon.ca at least; `stealthy login pin` "
        "records them later). `--via` is the "
        "one way to a login that signs in through another. While a backend of "
        "this release holds the vault unlocked, a new login is added without the "
        "passphrase (`--ask-passphrase` asks for it anyway)."
    )
    add.add_argument(
        "label",
        nargs="?",
        help="a site (amazon.ca), a sign-in page (https://...) or a label (a-z, 0-9 "
        "and '-'; what agents call it by)",
    )
    add.add_argument(
        "--label",
        dest="named_label",
        metavar="NAME",
        help="the label, when the first word is a site or a page",
    )
    add.add_argument("--site", help="the site this login is for")
    kind = add.add_mutually_exclusive_group()
    kind.add_argument("--login-url", help="https:// page that shows the sign-in form")
    kind.add_argument(
        "--via", metavar="OTHER", help="sign in with that login's account"
    )
    add.add_argument(
        "--host",
        action="append",
        default=[],
        help="a host the password may be typed on (repeat; default: the login "
        "URL's host)",
    )
    cli_login_site.add_flags(add)
    add.add_argument("--user", help="the username (asked for when omitted)")
    add.add_argument(
        "--show-username",
        action="store_true",
        help="let list_logins show this username to an agent",
    )
    add.add_argument(
        "--allow-consent",
        action="store_true",
        help="(--via, --provider) let a provider login press its consent button",
    )
    add.add_argument(
        "--ask-passphrase",
        action="store_true",
        help="ask for the passphrase even when a backend holds the vault unlocked",
    )
    _secret_source(add)

    listing = verb("list", "labels, kinds, sites and hosts; never a password")
    listing.add_argument(
        "--usernames",
        action="store_true",
        help="also print each username (and the hosts): asks for the passphrase",
    )
    cli_login_edit.add_flag(listing)

    edit = verb("edit", "change a login and clear its frozen state")
    edit.add_argument("label", nargs="?")
    edit.add_argument("--site")
    edit.add_argument("--login-url")
    edit.add_argument(
        "--home-url", help=cli_login_site.HOME_URL_HELP + '; "" clears it'
    )
    edit.add_argument(
        "--host",
        action="append",
        default=None,
        help="replace the allowed hosts (repeat); a login that names only its site "
        "is always typed on the site and www. as well",
    )
    edit.add_argument("--user")
    edit.add_argument("--show-username", action=argparse.BooleanOptionalAction)
    cli_login_account.edit_flags(edit)  # --via, --provider, --account, --allow-consent
    edit.add_argument(
        "--password",
        action="store_true",
        help="ask for a new password (a flag, not a value)",
    )
    _secret_source(edit)
    cli_login_edit.add_flag(edit)

    remove = verb("remove", "remove a login")
    remove.add_argument("label", nargs="?")

    unlock = verb(
        "unlock", "put the key in the running backend's memory (a terminal only)"
    )
    unlock.add_argument(
        "--for",
        dest="duration",
        type=duration,
        metavar="DURATION",
        help="lock again after this long (30m, 8h, 1d); default: until the "
        "backend exits",
    )

    verb("lock", "drop the key from the running backend")
    for contributor in (cli_login_device, cli_login_pin, cli_login_try, cli_login_why):
        contributor.add_verbs(verb)
    status = verb("status", "is there a vault, and is it unlocked")
    status.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="also list what vault mode restricts",
    )
    verb(
        "destroy",
        "delete the vault and every stored login (a terminal only); turns vault "
        "mode off, so the tools it restricts work again",
    )

    audit = verb("audit", "print the login attempts the backend recorded")
    audit.add_argument(
        "-n", type=int, default=_AUDIT_DEFAULT_LINES, help="how many lines (20)"
    )
    audit.add_argument("--label", help="only this login's attempts")
    audit.add_argument(
        "--last",
        action="store_true",
        help="only the last attempt, with every step it took and saw",
    )


# --------------------------------------------------------------------- prompts


def _require_terminal(what: str) -> None:
    if not secret_prompt.has_terminal():
        raise _RefusedError(
            f"`stealthy login {what}` asks for the passphrase at a terminal and "
            "will not take it from a pipe or a script",
            code=2,
        )


def _hidden(prompt: str) -> str:
    """THE one prompt for a secret: ``*`` per character at a terminal (see
    ``secret_prompt``). Without a terminal it is a refusal that says what to do, never
    a wait: the passphrase is a person's, typed once at ``stealthy login unlock``; a
    password is given with ``--password-stdin``."""
    try:
        return secret_prompt.read_secret(prompt)
    except secret_prompt.NoTerminalError:
        if "passphrase" in prompt:
            raise _RefusedError(
                "no terminal to type the vault passphrase at: a person must run "
                "`stealthy login unlock` once at a terminal, then run this again "
                "(while the backend holds the vault unlocked, `add`, `edit` and "
                "`list` need no passphrase)",
                code=2,
            ) from None
        raise _RefusedError(
            "no terminal to type a password at",
            code=2,
            hint="give it on stdin: --password-stdin",
        ) from None


def _missing(flags: Iterable[str]) -> _RefusedError:
    return _RefusedError(
        f"missing {', '.join(flags)}",
        code=2,
        hint="there is no terminal to ask at: pass each on the command line",
    )


def _ask(name: str, flag: str, question: str, *, optional: bool = False) -> str:
    """One visible question, asked until its answer fits *name*'s rule (an empty
    one too, unless *optional*). Never a secret: those go through ``_hidden``."""
    while True:
        try:
            answer = input(f"{question}: ").strip()
        except EOFError:  # Windows calls NUL a terminal; its first read ends
            raise _missing([flag]) from None
        problem = _store().problem(name, answer) if answer else None
        if problem:
            print(f"  {problem}")
        elif answer or optional:
            return answer


def _fill(
    args: argparse.Namespace,
    questions: dict[str, tuple[str, str]],
    also: Iterable[str] = (),
) -> None:
    """Ask for each of *questions* (attribute -> its flag and its question) that
    the command line left out. Without a terminal nothing can be asked, so the
    refusal names every one that is missing, and *also* what a later question
    would have asked for."""
    missing = {name: q for name, q in questions.items() if not getattr(args, name)}
    flags = [flag for flag, _question in missing.values()] + list(also)
    if flags and not secret_prompt.has_terminal():
        raise _missing(flags)
    for name, (flag, question) in missing.items():
        setattr(args, name, _ask(name, flag, question))


_LABEL = ("LABEL", "label")


def _new_secret(what: str) -> str:
    """A secret typed twice, so a typo cannot be stored unnoticed."""
    first = _hidden(f"{what}: ")
    if not first:
        raise _RefusedError(f"{what} cannot be empty")
    if _hidden(f"{what} (again): ") != first:
        raise _RefusedError(f"the two {what} entries differ; nothing was changed")
    return first


def _password(args: argparse.Namespace) -> str:
    """The new password, typed twice or read from stdin. The tools refuse an ordinary
    one at the door; a person is let keep it and told once (naming no value)."""
    if args.password_stdin:
        try:
            password = secret_prompt.read_stdin_line()
        except secret_prompt.StdinTimeoutError:
            raise _RefusedError(
                f"--password-stdin: no password arrived on stdin in "
                f"{secret_prompt.STDIN_TIMEOUT_S:g}s (stdin is open and silent; "
                "nothing was changed)",
                hint="send the password as the first line, then it is read at once",
            ) from None
        except UnicodeDecodeError:
            raise _RefusedError(
                "--password-stdin: the first line of stdin is not text in this "
                "terminal's encoding"
            ) from None
        if not password:
            raise _RefusedError(
                "--password-stdin: stdin had no password on its first line"
            )
    else:
        password = _new_secret(f"password for {args.label}")
    from stealth_chrome_devtools_mcp.embedded import secret_registry

    if secret_registry.protocol_word_refusal(password):
        print(
            cli_style.warn(
                "warning: this password is an ordinary word, so it will be masked "
                "wherever it appears in tool answers (URLs and page text that "
                "contain it will read [vault-secret]); a longer one with a capital, "
                "a digit or a symbol avoids that",
                sys.stderr,
            ),
            file=sys.stderr,
        )
    return password


# ----------------------------------------------------------------------- vault


def _store() -> ModuleType:
    from stealth_chrome_devtools_mcp.embedded import vault_store

    return vault_store


def _read_header() -> Document:
    from stealth_chrome_devtools_mcp.embedded import vault_crypto

    try:
        return vault_crypto.read_file(_store().VAULT_PATH)
    except vault_crypto.VaultError as exc:
        raise _RefusedError(f"{exc}; `stealthy login init` creates one") from None


def _open() -> tuple[Document, bytes, dict[str, dict[str, object]]]:
    """``(header, key, entries)``: ask for the passphrase and decrypt the file."""
    from stealth_chrome_devtools_mcp.embedded import vault_crypto

    document = _read_header()
    try:
        key = vault_crypto.derive_key(_hidden("vault passphrase: "), document)
        plaintext = vault_crypto.open_sealed(key, document)
    except vault_crypto.VaultError as exc:
        raise _RefusedError(vault_crypto.refusal(exc)) from None
    entries = plaintext.get("entries")
    if not isinstance(entries, dict):
        raise _RefusedError("the vault file is not a valid vault document")
    # The nonce names the version of the file this was read from: `_write` passes
    # it back, so a freeze the backend made meanwhile is refused, not erased.
    header = {**vault_crypto.header_of(document), "nonce": document["nonce"]}
    return header, key, entries


def _write(header: Document, key: bytes, entries: dict[str, dict[str, object]]) -> None:
    """Validate, then replace the file. Nothing is written for a bad entry."""
    from stealth_chrome_devtools_mcp.embedded import vault_crypto

    store = _store()
    store.upgrade_entries(entries)
    try:
        store.validate(entries)
    except ValueError as exc:
        raise _RefusedError(f"{exc}; nothing was changed") from None
    try:
        vault_crypto.write_file(
            store.VAULT_PATH,
            vault_crypto.seal(key, header, {"entries": entries}),
            expect=header.get("nonce"),
        )
    except vault_crypto.VaultChanged:
        raise _RefusedError(
            "the vault file changed while you were editing it; nothing was written",
            hint="a login was frozen or another edit landed: run the command again",
        ) from None


# --------------------------------------------------------------------- backend


def _request(method: str, path: str, body: object = None) -> tuple[int, dict]:
    """One request to the running backend's vault routes: ``(status, json)``.

    Raises :class:`_NoBackendError` when no backend answers. Never started on
    demand: starting a backend is not this verb's business, and an unlock has
    nothing to unlock in one that does not exist. ``trust_env=False`` because the
    body can carry the key and nothing may route it through ``HTTP_PROXY``.
    """
    import httpx

    from stealth_chrome_devtools_mcp.embedded import (
        backend_probe,
        backend_token,
        singleton,
    )

    with backend_probe.withhold_token():  # nothing is sent to a port before it proves
        status, port = singleton._probe_backend_status()
    if status not in ("responsive", "refusing") or port is None:
        raise _NoBackendError(
            f"no backend is serving this shell (state: {status})",
            hint="any `stealthy` tool call starts one",
        )
    base = singleton._backend_http_url(port)
    url = urllib.parse.urlsplit(base)._replace(path=path)
    try:
        with httpx.Client(trust_env=False, timeout=10.0) as client:
            who = f"the listener on port {port}"
            if refused := backend_token.prove(client, base, who):  # before ANY secret
                raise _NoBackendError(refused, hint="`stealthy restart` starts yours")
            reply = client.request(
                method, url.geturl(), json=body, headers=backend_token.auth_headers()
            )
    except httpx.HTTPError as exc:
        raise _NoBackendError(
            f"could not reach the backend ({type(exc).__name__})"
        ) from None
    try:
        payload = reply.json()
    except ValueError:
        payload = {}
    return reply.status_code, payload if isinstance(payload, dict) else {}


# -------------------------------------------------------------------- commands


@dataclass
class _Answer:
    """What one recorded backend said to one request."""

    port: object
    entry: dict[str, object]
    reply: httpx.Response


def _registry_problem() -> str | None:
    """Why the backend registry cannot list the running backends, or ``None``. A
    missing file is no backends (documented); one that is there and cannot be read
    is "cannot say"."""
    from stealth_chrome_devtools_mcp.embedded import backend_registry

    path = backend_registry.SERVER_STATE_FILE
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        pass  # there, and not even readable: the same answer as a corrupt file
    if backend_registry.read_record(path) is None:
        return (
            "the backend registry (server.json) is unreadable, so the running "
            "backends cannot be listed"
        )
    return None


def _backend_gone(entry: dict[str, object]) -> bool:
    """Whether a recorded backend that refused a connection is DEAD: its process is
    gone, or the pid now belongs to something that is not this product. A process
    that is still running (or cannot be read) is "cannot say", never "gone"."""
    import psutil

    from stealth_chrome_devtools_mcp.embedded import pid_alive

    pid = entry.get("pid")
    if not isinstance(pid, int):
        return False
    # THE one liveness question (T-19642); a pid that cannot be asked about is
    # "cannot say", so unknown=True (never read as dead)
    if not pid_alive.alive(pid, unknown=True):
        return True
    # alive: is it still this product, or a pid something else reused? NOT
    # ``pid_alive.same_process`` / ``identified``: they identify a process by the
    # pid PLUS the start time that was recorded with it, and a ``server.json`` entry
    # (``backend_registry.record_backend``: port, version, pid, source_fingerprint,
    # display_context) records no start time, so there is nothing to compare. The
    # command line is the one identity this record can be checked against (audit 7
    # F3); when the entry gains a start time, replace this with ``same_process``
    # (``unknown=True``).
    try:
        return not any(
            "stealth" in part.lower() for part in psutil.Process(pid).cmdline()
        )
    except psutil.NoSuchProcess:
        return True
    except (psutil.Error, OSError, SystemError):
        return False


def _census() -> tuple[list[dict[str, object]], list[str]]:
    """THE one census of backends: ``(entries, problems)``, every backend the registry
    records (with a port) and the sentence when the registry cannot be read. ``lock``,
    ``destroy``, the caller-Python gate, ``unlock``, ``status`` and the re-key after a
    write all ask these and no other."""
    from stealth_chrome_devtools_mcp.embedded import backend_registry

    problem = _registry_problem()
    entries = [
        dict(entry)
        for entry in backend_registry.read_backends(backend_registry.SERVER_STATE_FILE)
        if isinstance(entry.get("port"), int)
    ]
    return entries, [problem] if problem else []


def _ask_one(
    entry: dict[str, object], path: str, method: str = "GET", body: object = None
) -> _Answer | str | None:
    """One request to one recorded backend: its :class:`_Answer`; ``None`` when it is
    DEAD; else the sentence saying nobody can vouch for it (it did not answer, or
    refused a connection while its process runs)."""
    import httpx

    from stealth_chrome_devtools_mcp.embedded import backend_token, singleton

    port = entry["port"]
    base = singleton._backend_http_url(port)
    url = urllib.parse.urlsplit(base)._replace(path=path)
    sent: dict[str, object] = {"headers": backend_token.auth_headers()}
    if body is not None:
        sent["json"] = body
    who = f"the backend on port {port} (release {entry.get('version', '?')})"
    try:
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            if refused := backend_token.prove(client, base, who):
                return refused
            reply = client.request(method, url.geturl(), **sent)
    except httpx.ConnectError:
        if _backend_gone(entry):
            return None
        return (
            f"{who} (pid {entry.get('pid', '?')}) refused a connection but its "
            "process is still running"
        )
    except httpx.HTTPError as exc:
        return f"{who} did not answer ({type(exc).__name__})"
    return _Answer(port, entry, reply)


def _ask_each_backend(
    path: str, method: str = "GET"
) -> tuple[list[_Answer], list[str]]:
    """Ask every backend of the census: ``(answers, problems)``. A problem is a
    backend nobody can vouch for, or the registry itself being unreadable."""
    entries, problems = _census()
    answers: list[_Answer] = []
    for entry in entries:
        got = _ask_one(entry, path, method)
        if isinstance(got, str):
            problems.append(got)
        elif got is not None:
            answers.append(got)
    return answers, problems


def _backend_problems() -> list[str]:
    """One sentence per backend the registry knows that has run caller Python, or
    cannot say it has not. Empty means every backend is clean."""
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    answers, problems = _ask_each_backend(vault_routes.CALLER_PYTHON_PATH)
    for answer in answers:
        ran: object = 0  # anything but a clear answer is "cannot say"
        if answer.reply.status_code == HTTPStatus.OK:
            with contextlib.suppress(ValueError):
                payload = answer.reply.json()
                if isinstance(payload, dict) and "ran" in payload:
                    ran = payload["ran"]
        if ran is None:
            continue
        problems.append(
            f"the backend on port {answer.port} has run {ran} in this session"
            if isinstance(ran, str)
            else f"the backend on port {answer.port} (release "
            f"{answer.entry.get('version', '?')}) cannot say whether it has run "
            f"caller Python (HTTP {answer.reply.status_code}); a release before "
            "vault mode has no such gate"
        )
    return problems


def _refuse_while_resident(problems: list[str], outcome: str) -> None:
    if problems:
        raise _RefusedError(
            f"{outcome}: " + "; ".join(problems),
            hint="restart each backend (`stealth-chrome-devtools restart`), then run "
            "this again: code those tools ran could read the vault's key",
        )


#: Said once, in words, when ``init`` is interrupted after the file was written.
_LEFT_BEHIND = (
    "the vault file was created at {path} and could not be removed ({reason}); "
    "`stealthy login destroy` removes it"
)


def _cmd_init(_args: argparse.Namespace) -> int:
    from stealth_chrome_devtools_mcp.embedded import vault_crypto, vault_mode

    _require_terminal("init")
    path = _store().VAULT_PATH
    if vault_mode.vault_exists():
        raise _RefusedError(f"a vault already exists at {path}; nothing was changed")
    _refuse_while_resident(_backend_problems(), "no vault was created")
    print(vault_mode.notice())
    passphrase = _new_secret("new passphrase")
    if len(passphrase) < _SHORT_PASSPHRASE:
        print(
            cli_style.warn(
                f"warning: this passphrase has fewer than {_SHORT_PASSPHRASE} "
                "characters; a copy of the vault file can be guessed at offline",
                sys.stderr,
            ),
            file=sys.stderr,
        )
        print("  to start over: `stealthy login destroy`, then `init`", file=sys.stderr)
    header = vault_crypto.new_header()  # after the prompts: it may store a key
    try:
        _write(header, vault_crypto.derive_key(passphrase, header), {})
        # The file exists now, so every tool admitted from here on is refused. One
        # that was admitted before it is seen here: take the vault back rather than
        # keep a key's worth of secrets next to code that is already running.
        problems = _backend_problems()
        if problems:
            path.unlink(missing_ok=True)
            _refuse_while_resident(problems, "no vault was created")
    except BaseException:
        # An interrupt, or a crash, between writing the file and finishing the
        # check: the file goes, or the person is told it stays.
        if vault_mode.vault_exists():
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                raise _RefusedError(
                    _LEFT_BEHIND.format(
                        path=path, reason=exc.strerror or type(exc).__name__
                    )
                ) from None
        cli_login_device.forget_unused(header)
        raise
    print(f"{cli_style.ok('created')} {path}")
    print(cli_login_device.describe(header))
    print(
        cli_style.dim(
            "next: `stealthy login add` stores a login, then `stealthy login "
            "unlock` lets agents use it"
        )
    )
    return 0


def _lock_everywhere() -> list[str]:
    """Drop the key in every backend the registry records and in the one this shell
    resolves; the sentences are the ones that could not be locked."""
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    answers, warnings = _ask_each_backend(vault_routes.LOCK_PATH, "POST")
    warnings.extend(
        f"the backend on port {a.port} did not lock (HTTP {a.reply.status_code})"
        for a in answers
        if a.reply.status_code != HTTPStatus.OK
    )
    try:
        code, _ = _request("POST", vault_routes.LOCK_PATH)  # the resolved one
    except _NoBackendError:
        return warnings
    if code != HTTPStatus.OK:
        warnings.append(f"the backend this shell resolves did not lock (HTTP {code})")
    return warnings


def _cmd_destroy(_args: argparse.Namespace) -> int:
    from stealth_chrome_devtools_mcp.embedded import vault_mode

    _require_terminal("destroy")
    path = _store().VAULT_PATH
    if not vault_mode.vault_exists():
        raise _RefusedError("there is no vault to delete")
    if path.is_dir() and not path.is_symlink():
        raise _RefusedError(
            f"{path} is a directory, not a vault file",
            hint="remove it yourself; vault mode stays on while anything is there",
        )
    print(
        cli_style.warn(
            f"this deletes {path} and every login in it (the audit log stays), and "
            "turns vault mode off in every backend"
        )
    )
    if input("type DESTROY to go on: ").strip() != "DESTROY":
        raise _RefusedError("nothing was deleted")
    warnings = _lock_everywhere()  # drop every key a backend still holds, first
    forget = cli_login_device.forgetter()
    try:
        path.unlink()
    except OSError as exc:
        raise _RefusedError(
            f"could not delete {path} ({exc.strerror or type(exc).__name__}); "
            "vault mode stays on"
        ) from None
    forget()
    for warning in warnings:
        print(
            cli_style.warn(
                f"warning: {warning}; it may still hold the key until it restarts",
                sys.stderr,
            ),
            file=sys.stderr,
        )
    print(cli_style.ok("deleted the vault"))
    return 0


def _cmd_remove(args: argparse.Namespace) -> int:
    _fill(args, {"label": _LABEL})
    header, key, entries = _open()
    if args.label not in entries:
        raise _RefusedError(f"there is no login {args.label!r}")
    del entries[args.label]
    _write(header, key, entries)
    cli_login_fleet.refresh(key)
    print(f"{cli_style.ok('removed')} {cli_style.bold(args.label)}")
    return 0


def _cmd_unlock(args: argparse.Namespace) -> int:
    from stealth_chrome_devtools_mcp.embedded import vault_crypto

    _require_terminal("unlock")
    document = _read_header()
    # A vault restored from a backup, or copied here, never went through ``init``:
    # the census runs here too, before a passphrase is typed.
    _refuse_while_resident(_backend_problems(), "nothing was unlocked")
    try:
        key = vault_crypto.derive_key(_hidden("vault passphrase: "), document)
        vault_crypto.open_sealed(key, document)
    except vault_crypto.VaultError as exc:
        raise _RefusedError(vault_crypto.refusal(exc)) from None
    # a backend that started while the passphrase was typed: checked again, at the send
    _refuse_while_resident(_backend_problems(), "nothing was unlocked")
    reports = cli_login_fleet.hand_key(key, args.duration)
    if not reports:
        raise _NoBackendError(
            "no backend is registered on this machine",
            hint="any `stealthy` tool call starts one",
        )
    got = [r for r in reports if r.state == cli_login_fleet.UNLOCKED]
    if any(r.own for r in got):
        until = f" for {args.duration:g}s" if args.duration else " until it exits"
        count = f"{len(got)}" + (
            f" of {len(reports)}" if len(got) < len(reports) else ""
        )
        noun = "backends" if len(reports) > 1 else "backend"
        what = {r.detail for r in got}
        held = cli_style.dim(f" ({what.pop()})") if len(what) == 1 else ""
        print(f"{cli_style.ok('unlocked')} {count} {noun}{held}{until}")
        if len({(r.state, r.detail) for r in reports}) > 1:  # only when they differ
            print("\n".join(r.line() for r in reports))
        return 0
    if got:
        print("\n".join(r.line() for r in reports))
        raise _RefusedError(
            f"unlocked {len(got)} backend(s), but none is release "
            f"{cli_login_fleet.own_release()}, this shell's own",
            hint="the session you use may be one of the others",
        )
    why = "; ".join(r.detail for r in reports if r.detail)
    raise _RefusedError(f"no backend was unlocked: {why}")


def _cmd_lock(_args: argparse.Namespace) -> int:
    warnings = _lock_everywhere()
    for warning in warnings:
        print(cli_style.warn(f"warning: {warning}", sys.stderr), file=sys.stderr)
    if warnings:
        raise _RefusedError("not every backend could be locked")
    print(cli_style.ok("locked"))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    """A compact block: the vault, its mode, its second factor, one line per backend
    (and, with ``--verbose``, what vault mode restricts)."""
    from stealth_chrome_devtools_mcp.embedded import vault_mode

    path = _store().VAULT_PATH
    here = vault_mode.vault_exists()
    print(f"vault: {path} ({'exists' if here else 'not created'})")
    if not here:
        print(f"vault mode: {cli_style.dim('OFF')}")
    elif args.verbose:
        print(f"vault mode: {cli_style.warn('ON')}")
        for line in vault_mode.describe():
            print(f"  - {line}")
    else:
        print(
            f"vault mode: {cli_style.warn('ON')} "
            + cli_style.dim("(some tools restricted; --verbose lists them)")
        )
    if here:
        print(cli_login_device.describe_file())
    for problem in _backend_problems():
        print(cli_style.warn(f"backends: ! {problem}"))
    reports = cli_login_fleet.status_reports(here)
    if not reports:
        print(
            "backends: none registered "
            + cli_style.dim("(any `stealthy` tool call starts one)")
        )
    for report in reports:
        print(report.line())
    return 0


def _outcome(word: str) -> str:
    """An audit row's outcome: green when it signed in, yellow otherwise."""
    good = word in ("logged_in", "already_logged_in", "added", "edited")
    return (cli_style.ok if good else cli_style.warn)(word)


def _cmd_audit(args: argparse.Namespace) -> int:
    path = _store().AUDIT_PATH
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        print(cli_style.dim("no login has been attempted yet"))
        return 0
    if args.label:
        lines = [line for line in lines if _label_of(line) == args.label]
    for line in lines[-1:] if args.last else lines[-args.n :] if args.n > 0 else []:
        try:
            row = json.loads(line)
            print(
                f"{row['time']}  {row['label']}  {row['instance']}  "
                f"{row['caller']}  {_outcome(str(row['outcome']))}"
                + (f"  form on {row['host']}" if row.get("host") else "")
            )
            if args.last:
                from stealth_chrome_devtools_mcp.embedded import login_trace

                steps = login_trace.lines(row.get("trace"))
                for step in steps or ["  (this attempt recorded no steps)"]:
                    print(cli_style.dim(step))
        except (ValueError, KeyError, TypeError):
            print(line)
    if args.last and not lines:
        print(cli_style.dim("no such attempt has been recorded"))
    return 0


def _label_of(line: str) -> object:
    try:
        return json.loads(line).get("label")
    except (ValueError, AttributeError):
        return None


_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "init": _cmd_init,
    "add": cli_login_site.cmd_add,
    "list": cli_login_edit.cmd_list,
    "edit": cli_login_edit.cmd_edit,
    "remove": _cmd_remove,
    "unlock": _cmd_unlock,
    "lock": _cmd_lock,
    "status": _cmd_status,
    "audit": _cmd_audit,
    "destroy": _cmd_destroy,
    **cli_login_device.COMMANDS,
    **cli_login_pin.COMMANDS,
    **cli_login_try.COMMANDS,
    **cli_login_why.COMMANDS,
}


def cmd_login(args: argparse.Namespace) -> int:
    """Run one ``login`` subcommand; a refusal is one line on stderr and its code."""
    from stealth_chrome_devtools_mcp import cli_call

    if args.login_command is None:
        args.login_help()
        return 0
    try:
        return _COMMANDS[args.login_command](args)
    except _RefusedError as exc:
        print(f"{cli_style.error('error:')} {exc}", file=sys.stderr)
        if exc.hint:
            print(f"  {exc.hint}", file=sys.stderr)
        return exc.code
    except (KeyboardInterrupt, EOFError):
        print(
            cli_style.warn("cancelled; nothing was changed", sys.stderr),
            file=sys.stderr,
        )
        return cli_call.EXIT_INTERRUPTED


#: Verb name -> body, for ``cli``'s ``_DISPATCH`` (``cli_supervise.DISPATCH``'s shape).
DISPATCH: dict[str, Callable[[argparse.Namespace], int]] = dict.fromkeys(
    (VERB, ALIAS), cmd_login
)
