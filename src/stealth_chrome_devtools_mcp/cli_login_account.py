"""``stealthy vault add SITE --provider google --account EMAIL``: a login that stores no
password at all.

A site with a "Continue with Google" button is signed in to by the browser's OWN Google
session, which a person set up by hand, once, in the browser profile the agents use. The
vault then needs to know only which site, which provider and which of the provider's
accounts to pick in its chooser (``embedded.login_providers``): that is a ``provider``
entry with ``provider`` and ``account`` and no ``via`` (``vault_store`` validates it).
Nothing here is secret, so a backend holding the vault unlocked takes it without the
passphrase, exactly as it takes a new password login (``cli_login_site._add_through``),
and without a terminal nothing is asked: the flags name everything or the command
refuses.

At a terminal ``add``'s "how do you sign in" question has a last choice for it (see
``cli_login_method``); ``stealthy vault edit LABEL --account / --provider`` changes one,
and naming ``--via`` on it makes it a login that signs in through another (the vault
keeps exactly one way).

Its own module because ``cli_login`` and ``cli_login_site`` are at their line caps.
Module scope imports only the standard library.
"""

from __future__ import annotations

import argparse

from stealth_chrome_devtools_mcp import secret_prompt

#: What ``add``'s question calls this way in, and the answer it returns for it.
CHOICE = "signed-in"
ROW = "Google, already signed in in this browser (no password stored)"
PROVIDER_HELP = (
    "sign in with this provider's account that the browser is ALREADY signed in to "
    "(google): no password is stored. With --account"
)
ACCOUNT_HELP = (
    "the email or username the provider's account chooser shows for the account to pick"
)


def add_flags(parser: argparse.ArgumentParser) -> None:
    """``--provider`` and ``--account`` on ``add``'s parser."""
    parser.add_argument("--provider", help=PROVIDER_HELP)
    parser.add_argument("--account", help=ACCOUNT_HELP)


def edit_flags(parser: argparse.ArgumentParser) -> None:
    """The flags of a provider login on ``edit``'s parser: ``--via``, ``--provider``,
    ``--account`` and ``--allow-consent``."""
    parser.add_argument("--via")
    parser.add_argument("--allow-consent", action=argparse.BooleanOptionalAction)
    parser.add_argument("--provider", help="change the provider (google)")
    parser.add_argument("--account", help="change the account: " + ACCOUNT_HELP)


def wanted(args: argparse.Namespace) -> bool:
    """Whether this ``add`` is a provider login with an account."""
    return bool(args.provider or args.account)


def _refuse(message: str, code: int = 2) -> None:
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    raise _RefusedError(message, code=code)


def _check(args: argparse.Namespace) -> None:
    """Every refusal the flags alone decide, before a question or a passphrase."""
    from stealth_chrome_devtools_mcp.embedded import login_providers

    stray = [
        flag
        for flag, given in (
            ("--via", args.via),
            ("--host", args.host),
            ("--home-url", args.home_url),
            ("--user", args.user),
            ("--show-username", args.show_username),
            ("--password-stdin", args.password_stdin),
            ("--with", getattr(args, "method", None)),
        )
        if given
    ]
    if stray:
        _refuse(
            f"{', '.join(stray)} do not apply to a login that signs in with a "
            "provider account that the browser is already signed in to"
        )
    if args.provider and (why := login_providers.provider_problem(args.provider)):
        _refuse(f"--provider: {why}")
    if args.account and (why := login_providers.account_problem(args.account)):
        _refuse(f"--account: {why}")


def _complete(args: argparse.Namespace) -> None:
    """Ask, at a terminal, for the account that was left out; without one name it."""
    from stealth_chrome_devtools_mcp.cli_login import _ask, _missing

    if not args.provider:
        if not secret_prompt.has_terminal():
            raise _missing(["--provider"])
        args.provider = "google"
    if not args.account:
        if not secret_prompt.has_terminal():
            raise _missing(["--account"])
        args.account = _ask(
            "account", "--account", f"the {args.provider} account (email) to pick"
        )


def ask_account(args: argparse.Namespace) -> None:
    """The menu chose this way in: google, and the account is asked for."""
    args.provider = args.provider or "google"
    _complete(args)


def add(args: argparse.Namespace) -> int:
    """Add the login; see the module docstring."""
    from stealth_chrome_devtools_mcp import cli_login_site, cli_style
    from stealth_chrome_devtools_mcp.cli_login import _fill, _RefusedError, _store
    from stealth_chrome_devtools_mcp.embedded import vault_edit

    _check(args)
    if args.provider and not args.account and not secret_prompt.has_terminal():
        _refuse("a provider login needs --account (the email the provider shows)")
    if args.account and not args.provider:
        _refuse("--account needs --provider (google)")
    _fill(args, cli_login_site.ADD_QUESTIONS)
    _complete(args)
    entry = vault_edit.new_provider_entry(
        args.site,
        args.provider,
        args.account,
        login_url=args.login_url,
        allow_consent=args.allow_consent,
    )
    try:
        _store().validate({args.label: entry})
    except ValueError as exc:
        raise _RefusedError(f"{exc}; nothing was added", code=2) from None
    if why := _store().entry_site_problem(entry):
        raise _RefusedError(f"{why}; nothing was added", code=2)
    backend = cli_login_site._unlocked_backend(args)
    if backend is not None:
        print(cli_style.dim(cli_login_site.UNLOCKED_NOTE))
    if backend is None or not cli_login_site._add_through(args, backend, entry):
        cli_login_site._add_with_passphrase(args, entry)
    print(
        f"{cli_style.ok('added')} {cli_style.bold(args.label)} "
        + cli_style.dim(f"({args.site})")
    )
    print(
        cli_style.dim(
            f"  signs in with {args.provider} as {args.account}; no password is "
            "stored. The browser must already be signed in there (by hand, once)"
        )
    )
    return 0
