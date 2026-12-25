"""``stealthy vault add``: HOW a login signs in, asked instead of flagged.

A site is signed in to with its own username and password, or with an account of
Google, Microsoft or LinkedIn ("Sign in with Google"). The vault has always stored the
second kind (a ``provider`` entry whose ``via`` names the account's own login), but
only ``--via LABEL`` made one, and a person had to know the label. Here ``add`` asks:

    how do you sign in to amazon.ca?
      1  username and password
      2  Google
      3  Microsoft
      4  LinkedIn
      5  Google, already signed in in this browser (no password stored)

``1`` (or Enter) is the login it always was. A provider is then matched to the
account logins the vault holds for it (a password login whose site is the provider's):
at a terminal they are listed with their usernames, with "another account" last, and
Enter is the first (without a terminal the only one is used, and input that ends picks
none); when there is none the account's email and password are asked for and stored as
a login of its own, so the next site that signs in with it asks nothing. An account
whose hosts lack one the provider asks for its password on (``vault add google.com``
has no ``accounts.google.com``) is used as it is, with the command that records it.
``--with NAME`` answers the question on the command line, and is how a script says it.
The last choice stores NO password: it asks for the Google account the browser is signed
in as and adds a provider login that names it (``cli_login_account``, whose flags
``--provider`` and ``--account`` also say it on the command line).

The question is asked only at a terminal and only when the command line has not
already said (``--via``, ``--user``, ``--login-url``, ``--password-stdin``). A provider
login that signs in THROUGH another login is written with the passphrase, never through
an unlocked backend: the backend's passphrase-less add takes a NEW password login or a
provider login with an account and nothing else.

Nothing here changes what the vault stores or how a login runs: the entries are the
``password`` and ``provider`` entries ``vault_store`` always validated. Its own module
because ``cli_login`` is at its line cap. Module scope imports only the standard
library.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from stealth_chrome_devtools_mcp import secret_prompt

if TYPE_CHECKING:
    import argparse

#: ``--with``'s word for a login with its own username and password.
PASSWORD = "password"  # noqa: S105  PERMANENT(the name of a way to sign in, not a secret)


class Provider(NamedTuple):
    """An account a site may be signed in with."""

    name: str  #: what a person reads
    site: str  #: the site a NEW account login of it is stored under
    sites: tuple[str, ...]  #: a password login on any of these is an account of it
    hosts: tuple[str, ...]  #: where its password is typed besides site and www.site


PROVIDERS: dict[str, Provider] = {
    "google": Provider(
        "Google", "google.com", ("google.com", "gmail.com"), ("accounts.google.com",)
    ),
    "microsoft": Provider(
        "Microsoft",
        "microsoft.com",
        ("microsoft.com", "live.com", "outlook.com", "microsoftonline.com"),
        ("login.microsoftonline.com", "login.live.com"),
    ),
    "linkedin": Provider("LinkedIn", "linkedin.com", ("linkedin.com",), ()),
}
CHOICES = (PASSWORD, *PROVIDERS)


def add_flag(parser: argparse.ArgumentParser) -> None:
    """``--with``, on ``add``'s parser."""
    from stealth_chrome_devtools_mcp import cli_login_account

    cli_login_account.add_flags(parser)
    parser.add_argument(
        "--with",
        dest="method",
        choices=CHOICES,
        help="how this login signs in: its own username and password, or an account "
        "of Google, Microsoft or LinkedIn that the vault holds (asked for at a "
        "terminal when left out)",
    )


def _read(prompt: str) -> str | None:
    """One typed line, or ``None`` when there is nothing to read from (Windows calls
    NUL a terminal; its first read ends)."""
    try:
        return input(prompt).strip().lower()
    except EOFError:
        return None


def _pick(answer: str, names: list[str]) -> str | None:
    """The one of *names* that *answer* means: its number (from 1), the name itself or
    the start of exactly one name."""
    if answer.isdigit():
        index = int(answer) - 1
        return names[index] if 0 <= index < len(names) else None
    starts = [name for name in names if name.startswith(answer)]
    return answer if answer in names else starts[0] if len(starts) == 1 else None


def _menu(question: str, rows: list[tuple[str, str]]) -> str | None:
    """Ask *question* over *rows* (the name an answer means, and its line for a
    person) until one is chosen; Enter is the first. ``None`` without a terminal."""
    names = [name for name, _line in rows]
    print(question)
    for number, (_name, line) in enumerate(rows, start=1):
        print(f"  {number}  {line}")
    while True:
        answer = _read(f"choice (1-{len(rows)}; Enter is 1): ")
        if answer is None:
            return None
        chosen = names[0] if not answer else _pick(answer, names)
        if chosen:
            return chosen
        print(f"  choose a number from 1 to {len(rows)}")


def _stray(args: argparse.Namespace) -> list[str]:
    """The flags that say a login has its own username and password."""
    given = (
        ("--via", args.via),
        ("--provider", args.provider),
        ("--account", args.account),
        ("--login-url", args.login_url),
        ("--host", args.host),
        ("--home-url", args.home_url),
        ("--user", args.user),
        ("--show-username", args.show_username),
        ("--password-stdin", args.password_stdin),
    )
    return [flag for flag, value in given if value]


def ask(args: argparse.Namespace) -> str | None:
    """The provider this login signs in with, or ``None`` for a login of its own.

    ``--with`` decides when given (and refuses the flags of the other kind); else the
    question is asked, at a terminal, when the command line has not already said."""
    from stealth_chrome_devtools_mcp import cli_login_account, cli_login_site
    from stealth_chrome_devtools_mcp.cli_login import _fill, _RefusedError

    method = getattr(args, "method", None)
    if method == PASSWORD and args.via:
        raise _RefusedError(
            f"--with {PASSWORD} and --via exclude each other: --via signs in through "
            "another login, which is not a username and password of its own",
            code=2,
        )
    if method in PROVIDERS:
        if stray := _stray(args):
            raise _RefusedError(
                f"{', '.join(stray)} do not apply to a login that signs in with "
                f"{PROVIDERS[method].name}",
                code=2,
            )
        return str(method)
    said = method or args.via or args.user or args.login_url or args.password_stdin
    if said or cli_login_account.wanted(args) or not secret_prompt.has_terminal():
        return None
    _fill(args, cli_login_site.ADD_QUESTIONS)  # the site first: the question names it
    rows = [(PASSWORD, "username and password")]
    rows += [(key, provider.name) for key, provider in PROVIDERS.items()]
    rows.append((cli_login_account.CHOICE, cli_login_account.ROW))  # last: 1-4 stay put
    chosen = _menu(f"how do you sign in to {args.site}?", rows)
    if chosen == cli_login_account.CHOICE:
        cli_login_account.ask_account(args)  # the way in is told by args.provider
    return chosen if chosen in PROVIDERS else None


def accounts(provider: Provider, entries: dict[str, dict[str, object]]) -> list[str]:
    """The labels of the password logins that are accounts of *provider*."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    found = []
    for label, entry in entries.items():
        site = str(entry.get("site") or "").removeprefix("www.")
        if entry.get("kind") == "password" and any(
            vault_site.host_in_site(site, known) for known in provider.sites
        ):
            found.append(label)
    return sorted(found)


_NEW = "\0new"  # a menu row no label can be (a label is a-z, 0-9 and '-')


def _account(
    args: argparse.Namespace, key: str, entries: dict[str, dict[str, object]]
) -> str:
    """The label of the *key* account this login signs in through: the only one, the
    one chosen, or one added now (into *entries*, written with the login)."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    provider = PROVIDERS[key]
    have = accounts(provider, entries)
    if (
        not secret_prompt.has_terminal()
    ):  # nobody to ask: the only account, else a refusal
        if len(have) == 1:
            return _warn_hosts(provider, have[0], entries)
        if have:
            names = ", ".join(have)
            raise _RefusedError(
                f"the vault has {len(have)} {provider.name} accounts ({names})",
                hint="name the one to sign in through: --via LABEL",
            )
        raise _RefusedError(
            f"the vault has no {provider.name} account",
            hint=f"add it first: stealthy vault add {provider.site}",
        )
    chosen = _NEW
    if have:  # Enter is the first account, even when it is the only one
        rows = [
            (label, f"{label}  ({entries[label].get('username')})") for label in have
        ]
        rows.append((_NEW, f"another {provider.name} account"))
        chosen = _menu(f"which {provider.name} account?", rows)
        if chosen is None:  # input ended: no account is a guess
            raise _RefusedError(
                f"no answer to which {provider.name} account",
                hint="name the one to sign in through: --via LABEL",
            )
    if chosen == _NEW:
        return _new_account(args, key, entries)
    return _warn_hosts(provider, chosen, entries)


def _warn_hosts(
    provider: Provider, label: str, entries: dict[str, dict[str, object]]
) -> str:
    """*label*, after saying so when its login cannot be typed on one of *provider*'s
    sign-in hosts (a login added as ``vault add google.com`` has only google.com and
    www.google.com). Nothing is changed: the command that records them is printed."""
    from stealth_chrome_devtools_mcp import cli_style
    from stealth_chrome_devtools_mcp.embedded import vault_site

    try:
        have = vault_site.hosts_of(entries[label])
    except vault_site.SiteError:
        return label  # a hand-edited entry: the vault's own check says so
    missing = [host for host in provider.hosts if host not in have]
    if missing:
        edit = vault_site.allow_command(label, [*have, *missing[:-1]], missing[-1])
        print(
            cli_style.warn(
                f"{label!r} cannot be typed on {', '.join(missing)}, where "
                f"{provider.name} asks for its password"
            )
        )
        print(cli_style.dim(f"  to allow it: {edit}"))
    return label


def _new_account(
    args: argparse.Namespace, key: str, entries: dict[str, dict[str, object]]
) -> str:
    """Ask for a *key* account's email and password and put its login in *entries*."""
    from stealth_chrome_devtools_mcp import cli_style
    from stealth_chrome_devtools_mcp.cli_login import _ask, _new_secret
    from stealth_chrome_devtools_mcp.embedded import vault_site

    provider = PROVIDERS[key]
    label = key
    if label in entries:
        print(cli_style.warn(f"a login named {label!r} already exists"))
    while label in entries or label == args.label:
        label = _ask(
            "label",
            "--label",
            f"label for this {provider.name} account (a-z, 0-9, '-')",
        )
    print(cli_style.dim(f"adding the {provider.name} account as {label!r}"))
    user = _ask("user", "--user", f"{provider.name} email")
    hosts = [*vault_site.default_hosts(provider.site), *provider.hosts]
    entries[label] = {
        "kind": "password",
        "site": provider.site,
        "hosts": hosts,
        "username": user,
        "password": _new_secret(f"password for {label}"),
        "show_username": False,
        "frozen": None,
    }
    print(cli_style.dim(f"  {vault_site.gate_text(provider.site, hosts)}"))
    return label


def add(args: argparse.Namespace, key: str) -> int:
    """Add a login that signs in with the *key* provider: the passphrase, the account
    (chosen, or added now), and one write of the vault."""
    from stealth_chrome_devtools_mcp import cli_login_fleet, cli_login_site, cli_style
    from stealth_chrome_devtools_mcp.cli_login import _fill, _open, _write

    _fill(args, cli_login_site.ADD_QUESTIONS)
    header, vault_key, entries = _open()
    cli_login_site._free_label(args, entries)
    known = set(entries)
    args.via = _account(args, key, entries)
    entries[args.label] = {
        "kind": "provider",
        "site": args.site,
        "via": args.via,
        "allow_consent": args.allow_consent,
    }
    _write(header, vault_key, entries)
    cli_login_fleet.refresh(vault_key)
    if args.via not in known:
        account = entries[args.via]
        print(
            f"{cli_style.ok('added')} {cli_style.bold(args.via)} "
            + cli_style.dim(f"({account['site']})")
        )
    print(
        f"{cli_style.ok('added')} {cli_style.bold(args.label)} "
        + cli_style.dim(f"({args.site})")
    )
    name = PROVIDERS[key].name
    print(cli_style.dim(f"  signs in with {name}, through the login {args.via!r}"))
    return 0
