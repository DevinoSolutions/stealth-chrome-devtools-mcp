"""``stealthy vault add amazon.ca``: ``add`` by site (T-22231).

``add``'s first word is read for what it is (``embedded.vault_site.parse_target``):
an ``https://`` URL is the sign-in page (its host, without ``www.``, is the site), a
word with a dot is a site, anything else is a label, as it always was. When only a
site or a URL was given the label is made from it (``amazon.ca`` is ``amazon``;
``--label`` names it otherwise), and a label that is taken is refused, never
suffixed. What is then asked for is the vault passphrase FIRST (a wrong one stops
the command before anything else is typed), then the username, then the password. A
login given a site and no sign-in URL stores no ``login_url``: the backend finds the
form itself, and the password may be typed on that site and its ``www.`` only
(plus a host a redirect from there reaches inside the site).

Its own module because ``cli_login`` is at its line cap, on ``cli_login_device``'s
precedent: ``cli_login`` keeps the parser, the prompts and the vault's file, and this
file the whole of ``add``. Module scope imports only the standard library.
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

    from stealth_chrome_devtools_mcp.embedded.vault_site import Target


def _target(args: argparse.Namespace) -> Target:
    """The first word, read; and what it may not be combined with."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError
    from stealth_chrome_devtools_mcp.embedded import vault_site

    try:
        target = vault_site.parse_target(args.label.strip()) if args.label else None
    except vault_site.SiteError as exc:
        raise _RefusedError(str(exc), code=2) from None
    target = target or vault_site.Target()
    twice = (
        (target.label and args.named_label, "the label is given twice"),
        (target.site and args.site, "the site is given twice (a word and --site)"),
        (
            target.login_url and args.login_url,
            "the sign-in page is given twice (a word and --login-url)",
        ),
        (target.login_url and args.via, "a sign-in page and --via exclude each other"),
    )
    for given, message in twice:
        if given:
            raise _RefusedError(message, code=2)
    return target


def _resolve(args: argparse.Namespace) -> None:
    """Turn the first word and ``--label`` into ``args.label``, ``args.site`` and
    ``args.login_url``. Sets ``args.site_only`` (a site and no sign-in page, so no
    question about one) and ``args.derived`` (the label was made, not given)."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError, _store
    from stealth_chrome_devtools_mcp.embedded import vault_site

    target = _target(args)
    args.derived = False
    args.label = args.named_label or target.label
    args.site = args.site or target.site
    args.login_url = args.login_url or target.login_url
    args.site_only = bool(target.site and not target.login_url) and not (
        args.login_url or args.via
    )
    if args.site_only and args.host:
        raise _RefusedError(
            "--host applies to a login that has a sign-in page (--login-url)", code=2
        )
    if args.label is None and target.site:
        try:
            args.label = vault_site.default_label(target.site)
        except vault_site.SiteError as exc:
            raise _RefusedError(f"{exc}; name it with --label NAME", code=2) from None
        args.derived = True
        why = _store().problem("label", args.label)
        if why:
            raise _RefusedError(
                f"{args.label!r} cannot be the label ({why}); use --label NAME", code=2
            )
    if target.login_url:  # a typed flag is judged when written, as it always was
        why = _store().problem("login_url", target.login_url)
        if why:
            raise _RefusedError(why, code=2)


def _check_add(args: argparse.Namespace) -> None:
    """Refuse a flag that does not fit the kind BEFORE asking for a passphrase."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    if args.via:
        stray = [
            flag
            for flag, given in (
                ("--host", args.host),
                ("--user", args.user),
                ("--show-username", args.show_username),
                ("--password-stdin", args.password_stdin),
            )
            if given
        ]
        if stray:
            raise _RefusedError(f"{', '.join(stray)} do not apply to a --via login", 2)
    elif args.allow_consent:
        raise _RefusedError("--allow-consent applies to a --via login", code=2)
    elif args.password_stdin and not args.user:
        raise _RefusedError("--password-stdin reads stdin, so give --user", code=2)


def _ask_add(args: argparse.Namespace) -> None:
    """Ask for what an ``add`` was not given: its label, its site, how it signs
    in (an empty sign-in page means through another login) and its username.
    The passphrase comes next (``cmd_add`` opens the vault), then the username,
    then the password; every refusal that needs no secret comes before the
    passphrase. A site with no sign-in page asks for the username only."""
    from stealth_chrome_devtools_mcp.cli_login import _ask, _fill

    kind_known = bool(args.login_url or args.via or args.site_only)
    if kind_known:
        _check_add(args)  # what the flags alone decide, before any question
    later = [] if kind_known else ["--login-url or --via"]
    if (args.login_url or args.site_only) and not args.user:
        later.append("--user")
    _fill(
        args,
        {
            "label": ("LABEL", "label (a-z, 0-9 and '-'; what agents call it by)"),
            "site": ("--site", "site this login is for (example.com)"),
        },
        also=later,
    )
    if not kind_known:
        args.login_url = _ask(
            "login_url",
            "--login-url or --via",
            "sign-in page, https://... (empty: sign in through another login)",
            optional=True,
        )
        if not args.login_url:
            _fill(args, {"via": ("--via", "label of the login to sign in through")})
    _check_add(args)


def _ask_user(args: argparse.Namespace) -> None:
    """The username, asked once the vault is open and the label is known free, so a
    wrong passphrase or a taken label costs nothing typed."""
    from stealth_chrome_devtools_mcp.cli_login import _fill

    if not args.via:
        _fill(args, {"user": ("--user", "username")})


def _taken(args: argparse.Namespace, entries: dict[str, dict[str, object]]) -> str:
    if not args.derived:
        return f"{args.label!r} already exists; `stealthy login edit` changes it"
    return (
        f"a login named {args.label!r} already exists (for "
        f"{entries[args.label].get('site')}); to add this one as well, name it with "
        "--label NAME"
    )


def _entry(args: argparse.Namespace) -> dict[str, object]:
    from stealth_chrome_devtools_mcp.cli_login import _password

    if args.via:
        return {
            "kind": "provider",
            "site": args.site,
            "via": args.via,
            "allow_consent": args.allow_consent,
        }
    entry: dict[str, object] = {"kind": "password", "site": args.site}
    if args.login_url:
        host = urllib.parse.urlsplit(args.login_url).hostname
        entry["login_url"] = args.login_url
        entry["hosts"] = [h.lower() for h in args.host] or ([host] if host else [])
    entry.update(
        {
            "username": args.user,
            "password": _password(args),
            "show_username": args.show_username,
            "frozen": None,
        }
    )
    return entry


def cmd_add(args: argparse.Namespace) -> int:
    """``stealthy login add``; see the module docstring."""
    from stealth_chrome_devtools_mcp import cli_login_fleet
    from stealth_chrome_devtools_mcp.cli_login import (
        _open,
        _RefusedError,
        _write,
    )

    _resolve(args)
    _ask_add(args)
    header, key, entries = _open()
    if args.label in entries:
        raise _RefusedError(_taken(args, entries))
    _ask_user(args)
    entries[args.label] = _entry(args)
    _write(header, key, entries)
    cli_login_fleet.refresh(key)
    print(f"added {args.label}")
    return 0
