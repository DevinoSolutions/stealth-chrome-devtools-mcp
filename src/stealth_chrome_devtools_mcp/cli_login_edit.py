"""``stealthy login edit`` and ``stealthy login list`` with no terminal.

Both used to ask for the vault passphrase every time, which made them a person's
alone: with no terminal the hidden prompt blocked for ever. Now, like ``add``
(``cli_login_site``), a backend of THIS release that holds the vault unlocked does the
work and the passphrase is not asked:

* ``edit`` sends the change to the backend (``cli_login_fleet.edit_through``, route
  ``vault_routes.EDIT_PATH``), which writes it through ``vault_store.edit_entry``, the
  one home of a change made while unlocked (the ``edit_login`` tool calls the same).
  A new password comes from ``--password-stdin``. Two changes stay a person's, with the
  passphrase: ``--site`` and ``--show-username``. So does a sign-in page or host list
  that would let the login's STORED password be typed on a host it was not allowed on
  (the backend refuses it, and says so): a password is never sent anywhere new on the
  say of whoever has no passphrase. ``--ask-passphrase`` takes the passphrase path
  anyway, and so does ``--passphrase-stdin``, which gives the passphrase on stdin when
  there is no terminal (``cli_login_passphrase``): then every change is allowed.
* ``list`` asks the backend for exactly what the ``list_logins`` tool shows a model
  (``vault_store.public_entries``). ``--usernames`` and ``--ask-passphrase`` need the
  passphrase (the hosts and every username are in the encrypted file only).

With no backend holding the vault open, no terminal and no ``--passphrase-stdin`` both
REFUSE at once (``cli_login._hidden``), naming the flag and ``stealthy login unlock``;
they never wait. What a change MEANS is ``embedded.vault_edit``'s, for the passphrase
path and the backend alike. Its own module because ``cli_login`` is at its line cap.
Module scope imports only the standard library.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp import cli_login_passphrase, secret_prompt

if TYPE_CHECKING:
    import argparse

#: Each field an edit changes, and the flag that gives it (a refusal names the flag).
FLAGS = {
    "site": "--site",
    "login_url": "--login-url",
    "home_url": "--home-url",
    "hosts": "--host",
    "username": "--user",
    "show_username": "--show-username",
    "via": "--via",
    "provider": "--provider",
    "account": "--account",
    "allow_consent": "--allow-consent",
    "password": "--password",
}
#: What only the passphrase may change (the backend takes neither).
_PASSPHRASE_ONLY = ("site", "show_username")


def add_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--ask-passphrase",
        action="store_true",
        help="ask for the passphrase even when a backend holds the vault unlocked",
    )


def _changes(args: argparse.Namespace, password: str | None) -> dict[str, object]:
    """Every field the command line gave (``None``: not given), and ``unfreeze``: an
    edit has always cleared a password login's frozen state."""
    return {
        "site": args.site,
        "login_url": args.login_url,
        "home_url": args.home_url,
        "hosts": [h.lower() for h in args.host] if args.host else None,
        "username": args.user,
        "show_username": args.show_username,
        "via": args.via,
        "provider": args.provider,
        "account": args.account,
        "allow_consent": args.allow_consent,
        "password": password,
        "unfreeze": True,
    }


def _stray(entry: dict[str, object], changes: dict[str, object], wants: bool) -> None:
    """Refuse a flag that does not fit the login's kind, before a password is asked."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError
    from stealth_chrome_devtools_mcp.embedded import vault_edit

    given = [field for field, value in changes.items() if value is not None]
    if wants and "password" not in given:
        given.append("password")
    try:
        vault_edit.check_kind(entry, given)
    except vault_edit.EditError as exc:
        flags = ", ".join(FLAGS.get(field, field) for field in exc.fields)
        raise _RefusedError(
            f"{flags} do not apply to a {exc.kind} login", code=2
        ) from None


def _backend(args: argparse.Namespace) -> dict[str, object] | None:
    """The backend that may take this edit without the passphrase, or ``None``."""
    from stealth_chrome_devtools_mcp import cli_login_fleet
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError
    from stealth_chrome_devtools_mcp.embedded import vault_mode

    if args.ask_passphrase or not vault_mode.vault_exists():
        return None
    only = [FLAGS[f] for f in _PASSPHRASE_ONLY if getattr(args, f) is not None]
    if only and not secret_prompt.has_terminal():
        raise _RefusedError(
            f"{', '.join(only)} change where the stored password is typed or what a "
            "model may see, so they need the passphrase, which is typed at a terminal "
            "or given on stdin",
            code=2,
            hint=(
                f"give it: stealthy login edit {args.label} ... --passphrase-stdin "
                "(a person at a terminal: --ask-passphrase)"
            ),
        )
    if only:
        return None
    return cli_login_fleet.unlocked_backend()


def _said(args: argparse.Namespace) -> None:
    from stealth_chrome_devtools_mcp import cli_style

    print(f"{cli_style.ok('updated')} {cli_style.bold(args.label)}")


def _through(
    args: argparse.Namespace, backend: dict[str, object], password: str | None
) -> str | None:
    """Send the edit to *backend*. A string: it took it (the sentence saying where the
    password may now be typed, ``""`` when the backend did not say). ``None``: it
    declined (nothing was written, a dim line says why) and the passphrase path
    follows."""
    from stealth_chrome_devtools_mcp import cli_login_fleet, cli_style
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    outcome, why = cli_login_fleet.edit_through(
        backend, args.label, _changes(args, password)
    )
    if outcome == cli_login_fleet.EDITED:
        return why
    if outcome == cli_login_fleet.MISSING:
        raise _RefusedError(f"there is no login {args.label!r}")
    if outcome in (cli_login_fleet.WIDENS, cli_login_fleet.INVALID):
        raise _RefusedError(
            f"{why}; nothing was changed",
            code=2,
            hint=(
                f"with the passphrase: stealthy login edit {args.label} ... "
                "--passphrase-stdin (a person at a terminal: --ask-passphrase)"
                if outcome == cli_login_fleet.WIDENS
                else None
            ),
        )
    print(cli_style.dim(f"{why}; asking for the passphrase"))
    return None


def _with_passphrase(
    args: argparse.Namespace, wants: bool, password: str | None
) -> None:
    from stealth_chrome_devtools_mcp import cli_login_fleet, cli_style
    from stealth_chrome_devtools_mcp.cli_login import (
        _open,
        _password,
        _RefusedError,
        _write,
    )
    from stealth_chrome_devtools_mcp.embedded import vault_edit

    header, key, entries = _open()
    entry = entries.get(args.label)
    if entry is None:
        raise _RefusedError(f"there is no login {args.label!r}")
    _stray(entry, _changes(args, None), wants)
    if wants and password is None:
        password = _password(args)
    try:
        vault_edit.apply_changes(entry, _changes(args, password))
    except vault_edit.EditError as exc:
        raise _RefusedError(f"{exc}; nothing was changed", code=2) from None
    _write(header, key, entries)
    cli_login_fleet.refresh(key)
    _said(args)
    if entry.get("kind") != "provider":
        from stealth_chrome_devtools_mcp import cli_login_site

        print(cli_style.dim(f"{args.label}: {cli_login_site.gate_line(entry)}"))


def cmd_edit(args: argparse.Namespace) -> int:
    """``stealthy login edit``; see the module docstring."""
    from stealth_chrome_devtools_mcp import cli_style
    from stealth_chrome_devtools_mcp.cli_login import _LABEL, _fill, _password

    _fill(args, {"label": _LABEL})
    wants = bool(args.password or args.password_stdin)
    backend = _backend(args)
    password = None
    if backend is not None:
        password = _password(args) if wants else None
        where = _through(args, backend, password)
        if where is not None:
            _said(args)
            if where:  # what the backend says it holds: the hosts, as they are now
                print(cli_style.dim(f"{args.label}: {where}"))
            return 0
    _with_passphrase(args, wants, password)
    return 0


def _row(label: str, entry: dict[str, object], usernames: bool) -> str:
    from stealth_chrome_devtools_mcp import cli_login_site, cli_style

    kind = entry.get("kind")
    if kind == "provider":
        detail = (
            f"via {entry['via']}"
            if "via" in entry
            else f"{entry.get('provider')} as {entry.get('account')}"
        )
    else:
        names = cli_login_site.hosts_shown(entry)
        detail = f"hosts {','.join(names)}" if names else "no usable host"
        if usernames:
            detail += f"  user {entry.get('username')}"
        detail += f"  home {entry['home_url']}" if entry.get("home_url") else ""
    state = (
        cli_style.warn(f"FROZEN {entry['frozen']}")
        if entry.get("frozen")
        else cli_style.ok("ok")
    )
    return f"{cli_style.bold(label)}  {kind}  {entry.get('site')}  {detail}  {state}"


def _public_row(row: dict[str, object]) -> str:
    from stealth_chrome_devtools_mcp import cli_style

    detail = f"  via {row['via']}" if "via" in row else ""
    if row.get("provider"):  # already signed in there: no password, the account shown
        detail = f"  {row['provider']} as {row.get('account')}"
    hosts = row.get("hosts")
    if isinstance(
        hosts, list
    ):  # where the password may be typed: a planted one is seen
        detail += f"  hosts {','.join(str(h) for h in hosts) or '(none)'}"
        if page := row.get("login_url_host"):
            detail += f"  sign-in page {page}"
    detail += f"  user {row['username']}" if row.get("username") else ""
    state = (
        cli_style.warn(f"FROZEN {row['frozen']}")
        if row.get("frozen")
        else cli_style.ok("ok")
    )
    return (
        f"{cli_style.bold(str(row['label']))}  {row.get('kind')}  {row.get('site')}"
        f"{detail}  {state}"
    )


def cmd_list(args: argparse.Namespace) -> int:
    """``stealthy login list``; see the module docstring."""
    from stealth_chrome_devtools_mcp import cli_login_fleet, cli_style
    from stealth_chrome_devtools_mcp.cli_login import _open, _RefusedError
    from stealth_chrome_devtools_mcp.embedded import vault_mode

    if args.usernames and not cli_login_passphrase.available():
        raise _RefusedError(
            "--usernames reads the usernames and hosts from the encrypted file, which "
            "needs the passphrase: give it on stdin with --passphrase-stdin (there is "
            "no terminal to type it at)",
            code=2,
            hint="`stealthy login list` shows what the list_logins tool shows",
        )
    if not (args.usernames or args.ask_passphrase) and vault_mode.vault_exists():
        backend = cli_login_fleet.unlocked_backend()
        rows = cli_login_fleet.list_through(backend) if backend else None
        if rows is not None:
            if not rows:
                print(cli_style.dim("the vault has no logins"))
            for row in rows:
                print(_public_row(row))
            return 0
    _header, _key, entries = _open()
    if not entries:
        print(cli_style.dim("the vault has no logins"))
    for label in sorted(entries):
        print(_row(label, entries[label], args.usernames))
    return 0
