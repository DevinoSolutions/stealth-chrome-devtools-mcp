"""``stealthy vault add amazon.ca``: ``add`` by site (T-22231).

``add``'s first word is read for what it is (``embedded.vault_site.parse_target``):
an ``https://`` URL is the sign-in page (its host, without ``www.``, is the site), a
word with a dot is a site, anything else is a label, as it always was. When only a
site or a URL was given the label is made from it (``amazon.ca`` is ``amazon``;
``--label`` names it otherwise), and a label that is taken is refused, never
suffixed (at a terminal the person is asked for another). A bare ``add`` asks ONE
question first, the site or the sign-in page, read as the first word would be. What is
then asked for is the vault passphrase FIRST (a wrong one stops the command before
anything else is typed), then the username, then the password. A login given a site
and no sign-in URL stores no ``login_url``: the backend finds the form itself, and the
password may be typed on the site, its ``www.`` and the ``hosts`` recorded in the entry,
and on no other host. **The hosts are recorded here, with a person at the terminal**
(T-23723): when a backend of this release holds the vault unlocked, ``add`` has it walk
to the site's sign-in form BEFORE the username and password are asked for (nothing is
typed on that walk, ``cli_login_pin``), prints the hosts the sign-in used and writes
them into the entry. A walk that finds nothing, or no backend to make it, leaves the
entry with the site and ``www.`` and says so, with the commands that record more
(``stealthy login pin``, ``stealthy login edit LABEL --host``). There is no question
about a sign-in page or about another login: ``--login-url`` gives the page and
``--via`` is the ONE way to a login that signs in through another.

**No passphrase while the vault is unlocked.** At a terminal, when a backend of THIS
release says a vault exists and holds the key, a NEW login (never ``--via``, never with
``--ask-passphrase``) is sent to that backend, which writes it (``vault_store``'s
``add_entry``, add only), and the passphrase is not asked: the username and the
password are, and a dim line says so first. A backend that is locked, expired, of
another release, or that declines for any reason leaves the passphrase prompt as it
always was, and nothing was written. A taken label is the backend's answer, not a read
of the file here.

Its own module because ``cli_login`` is at its line cap, on ``cli_login_device``'s
precedent: ``cli_login`` keeps the parser, the prompts and the vault's file, and this
file the whole of ``add``. Module scope imports only the standard library.
"""

from __future__ import annotations

import sys
import urllib.parse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

    from stealth_chrome_devtools_mcp.embedded.vault_site import Target


#: The one dim line said when the passphrase is not asked.
UNLOCKED_NOTE = "vault is unlocked, no passphrase needed"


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
    ``args.login_url``. Sets ``args.site_only`` (no sign-in page and no ``--via``: the
    backend finds the form) and ``args.derived`` (the label was made, not given)."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError, _store
    from stealth_chrome_devtools_mcp.embedded import vault_site

    target = _target(args)
    args.derived = False
    args.label = args.named_label or target.label
    args.site = args.site or target.site
    args.login_url = args.login_url or target.login_url
    args.site_only = not (args.login_url or args.via)
    args.recorded = None  # the hosts a walk to the sign-in form found, once it has run
    if args.site_only and args.host:
        have = vault_site.default_hosts(args.site) if args.site else []
        edit = vault_site.allow_command("LABEL", have, vault_site.ANY_HOST)
        raise _RefusedError(
            "--host applies to a login that has a sign-in page (--login-url); a login "
            "that names only its site records its hosts (`stealthy login pin`, "
            f"`{edit}`)",
            code=2,
        )
    if args.label is None and args.site:
        try:
            args.label = vault_site.default_label(args.site)
        except vault_site.SiteError as exc:
            raise _RefusedError(f"{exc}; name it with --label NAME", code=2) from None
        args.derived = True
        why = _store().problem("label", args.label)
        if why:
            raise _RefusedError(
                f"{args.label!r} cannot be the label ({why}); use --label NAME", code=2
            )
    if args.home_url and (why := _store().home_url_problem(args.site, args.home_url)):
        raise _RefusedError(why, code=2)
    if target.login_url:  # a typed flag is judged when written, as it always was
        why = _store().problem("login_url", target.login_url)
        if why:
            raise _RefusedError(why, code=2)


HOME_URL_HELP = (
    "the one page that shows you are signed in, when the site's home page does not "
    "(read only: never typed on)"
)

#: What an ``add`` asks for when the command line left it out, before any secret.
ADD_QUESTIONS = {
    "label": ("LABEL", "label (a-z, 0-9 and '-'; what agents call it by)"),
    "site": ("--site", "site this login is for (example.com)"),
}


def add_flags(parser: argparse.ArgumentParser) -> None:
    """``add``'s ``--home-url`` and ``--with`` (here because ``cli_login`` is at its
    line cap)."""
    from stealth_chrome_devtools_mcp import cli_login_method

    parser.add_argument("--home-url", help=HOME_URL_HELP)
    cli_login_method.add_flag(parser)


def refuse_stray_edit_flags(args: argparse.Namespace, provider: bool) -> None:
    """``login edit`` takes the flags of its login's kind and refuses the others."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    only_password = {
        "--login-url": args.login_url,
        "--home-url": args.home_url,
        "--host": args.host,
        "--user": args.user,
        "--show-username": args.show_username,
        "--password": args.password or None,
        "--password-stdin": args.password_stdin or None,
    }
    only_provider = {"--via": args.via, "--allow-consent": args.allow_consent}
    wrong = only_provider if not provider else only_password
    stray = [flag for flag, given in wrong.items() if given is not None]
    if stray:
        kind = "provider" if provider else "password"
        raise _RefusedError(f"{', '.join(stray)} do not apply to a {kind} login", 2)


def hosts_shown(entry: dict[str, object]) -> list[str]:
    """The hosts a password login may be typed on, for ``login list``: none when its
    site cannot bound a password (a vault edited by hand)."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    try:
        return vault_site.hosts_of(entry)
    except (vault_site.SiteError, KeyError):
        return []


def gate_line(entry: dict[str, object]) -> str:
    """One sentence for a person: where a site-only login may be typed."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    return vault_site.gate_text(str(entry["site"]), hosts_shown(entry))


def apply_hosts(
    args: argparse.Namespace, entry: dict[str, object], old_site: object
) -> None:
    """``--host``, ``--login-url`` and ``--site`` on ``login edit``, for a login that
    names only its site (``old_site``: its site before the edit, ``None`` for any other
    login, which keeps the exact-host rule it always had).

    A page (``--login-url``) makes it a login with a sign-in page, typed on that page's
    host unless ``--host`` names them. ``--host`` REPLACES what was recorded, and the
    site and ``www.`` are always allowed as well. A new ``--site`` forgets what was
    recorded for the old one."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    if old_site is None:
        return
    if args.login_url:
        if not args.host:
            entry["hosts"] = [urllib.parse.urlsplit(args.login_url).hostname]
        return
    if args.host or (args.site and args.site != old_site):
        named = [h.lower() for h in args.host or ()]
        site = str(entry["site"])
        entry["hosts"] = list(dict.fromkeys([*vault_site.default_hosts(site), *named]))


def apply_home_url(args: argparse.Namespace, entry: dict[str, object]) -> None:
    """``--home-url`` on ``login edit``: set the page, or clear it with ``""``. Judged
    against the login's site before anything is written."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError, _store

    if args.home_url is None:
        return
    if why := _store().home_url_problem(entry.get("site"), args.home_url):
        raise _RefusedError(f"{why}; nothing was changed", code=2)
    if args.home_url:
        entry["home_url"] = args.home_url
    else:
        entry.pop("home_url", None)


def _check_add(args: argparse.Namespace) -> None:
    """Refuse a flag that does not fit the kind BEFORE asking for a passphrase."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    if args.via:
        stray = [
            flag
            for flag, given in (
                ("--host", args.host),
                ("--home-url", args.home_url),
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


def _ask_first_word(args: argparse.Namespace) -> None:
    """A bare ``add``: the ONE question, the site or the sign-in page, which becomes
    the first word (so it is read, judged and turned into a label exactly as one typed
    on the command line is). Without a terminal nothing can be asked: it is named."""
    from stealth_chrome_devtools_mcp.cli_login import _ask, _missing

    if args.label or args.named_label or args.site or args.login_url or args.via:
        return
    if not sys.stdin.isatty():
        need = ["SITE (amazon.ca or https://...)"] + ([] if args.user else ["--user"])
        raise _missing(need)
    args.label = _ask(
        "target", "SITE", "site or sign-in page (amazon.ca or https://...)"
    )


def _ask_add(args: argparse.Namespace) -> None:
    """Ask for what an ``add`` was not given: its label (only when none can be made
    from the site) and its site, then, once the vault is open, its username. The
    passphrase comes next (``cmd_add`` opens the vault), then the username, then the
    password; every refusal that needs no secret comes before the passphrase."""
    from stealth_chrome_devtools_mcp.cli_login import _fill, _RefusedError, _store

    _check_add(args)  # what the flags alone decide, before any question
    _fill(args, ADD_QUESTIONS, also=[] if args.via or args.user else ["--user"])
    if args.via:  # what the file cannot change: a label, and not this login's own
        why = _store().problem("label", args.via)
        if why or args.via == args.label:
            raise _RefusedError(
                f"--via {args.via!r} cannot be the login to sign in through "
                f"({why or 'a login cannot sign in through itself'})",
                code=2,
            )


def _check_via(args: argparse.Namespace, entries: dict[str, dict[str, object]]) -> None:
    """``--via`` names a password login that exists: known only once the vault is
    open, and said with the labels that would do."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    if not args.via:
        return
    target = entries.get(args.via)
    if isinstance(target, dict) and target.get("kind") == "password":
        return
    passwords = sorted(k for k, e in entries.items() if e.get("kind") == "password")
    have = (
        f"logins: {', '.join(passwords)}"
        if passwords
        else "the vault has no password logins"
    )
    if args.via in entries:
        raise _RefusedError(f"{args.via} is not a password login; {have}")
    raise _RefusedError(f"no login named {args.via}; {have}")


def _ask_user(args: argparse.Namespace) -> None:
    """The username, asked once the vault is open and the label is known free, so a
    wrong passphrase or a taken label costs nothing typed."""
    from stealth_chrome_devtools_mcp.cli_login import _fill

    if not args.via:
        _fill(args, {"user": ("--user", "username")})


def _taken(
    args: argparse.Namespace, entries: dict[str, dict[str, object]] | None = None
) -> str:
    """Why the label is refused; *entries* (when the vault was read) names the site."""
    if not args.derived:
        return f"{args.label!r} already exists; `stealthy login edit` changes it"
    where = f" (for {entries[args.label].get('site')})" if entries else ""
    return (
        f"a login named {args.label!r} already exists{where}; to add this one as "
        "well, name it with --label NAME"
    )


def _free_label(
    args: argparse.Namespace, entries: dict[str, dict[str, object]]
) -> None:
    """A label made from the site that is taken is asked for again at a terminal (once:
    a second collision is the plain refusal); a given one, or no terminal, refuses."""
    from stealth_chrome_devtools_mcp import cli_style
    from stealth_chrome_devtools_mcp.cli_login import _ask, _RefusedError

    if args.label in entries and args.derived and sys.stdin.isatty():
        print(
            cli_style.warn(
                f"a login named {args.label!r} already exists "
                f"(for {entries[args.label].get('site')})"
            )
        )
        args.label = _ask("label", "--label", "label for this one (a-z, 0-9 and '-')")
        args.derived = False
    if args.label in entries:
        raise _RefusedError(_taken(args, entries))


def _entry(args: argparse.Namespace) -> dict[str, object]:
    from stealth_chrome_devtools_mcp.cli_login import _password
    from stealth_chrome_devtools_mcp.embedded import vault_site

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
    else:  # the hosts a walk saw its sign-in use, else the two it is always typed on
        entry["hosts"] = args.recorded or vault_site.default_hosts(args.site)
    if args.home_url:
        entry["home_url"] = args.home_url
    entry.update(
        {
            "username": args.user,
            "password": _password(args),
            "show_username": args.show_username,
            "frozen": None,
        }
    )
    return entry


def _unlocked_backend(args: argparse.Namespace) -> dict[str, object] | None:
    """The backend that may take this add without the passphrase, or ``None``: only a
    person at a terminal, only a new login of its own (not ``--via``), never when
    ``--ask-passphrase`` says otherwise, and only for a vault file that is here."""
    from stealth_chrome_devtools_mcp import cli_login_fleet
    from stealth_chrome_devtools_mcp.embedded import vault_mode

    if getattr(args, "ask_passphrase", False) or args.via or not sys.stdin.isatty():
        return None
    if not vault_mode.vault_exists():
        return None
    return cli_login_fleet.unlocked_backend()


def _add_through(
    args: argparse.Namespace, backend: dict[str, object], entry: dict[str, object]
) -> bool:
    """Send the new login to *backend*. ``True``: it took it. ``False``: it declined
    (nothing was written, a dim line says why) and the passphrase path follows. A taken
    label is refused, or asked for again once when it was made from the site."""
    from stealth_chrome_devtools_mcp import cli_login_fleet, cli_style
    from stealth_chrome_devtools_mcp.cli_login import _ask, _RefusedError, _store

    try:
        _store().validate({args.label: entry})
    except ValueError as exc:
        raise _RefusedError(f"{exc}; nothing was changed") from None
    while True:
        outcome, why = cli_login_fleet.add_through(backend, args.label, entry)
        if outcome == cli_login_fleet.ADDED:
            return True
        if outcome == cli_login_fleet.EXISTS:
            if not (args.derived and sys.stdin.isatty()):
                raise _RefusedError(_taken(args))
            print(cli_style.warn(f"a login named {args.label!r} already exists"))
            args.label = _ask(
                "label", "--label", "label for this one (a-z, 0-9 and '-')"
            )
            args.derived = False  # a second collision is the plain refusal
            continue
        if outcome == cli_login_fleet.FULL:
            raise _RefusedError(why, hint="add it with --ask-passphrase")
        print(cli_style.dim(f"{why}; asking for the passphrase"))
        return False


def _add_with_passphrase(
    args: argparse.Namespace, entry: dict[str, object] | None
) -> None:
    """The passphrase path, as it always was; *entry* is already built when a backend
    declined after the username and the password were typed."""
    from stealth_chrome_devtools_mcp import cli_login_fleet
    from stealth_chrome_devtools_mcp.cli_login import _open, _write

    header, key, entries = _open()
    _free_label(args, entries)
    _check_via(args, entries)
    if entry is None:
        _ask_user(args)
        entry = _entry(args)
    entries[args.label] = entry
    _write(header, key, entries)
    cli_login_fleet.refresh(key)


def _look(args: argparse.Namespace, backend: dict[str, object]) -> None:
    """A login that names only its site: have ``backend`` walk to the site's sign-in
    form (nothing is typed) and show the person the hosts it used, before any secret
    is asked for. What it found goes into the entry; when it found nothing the entry
    keeps the site and ``www.`` and the person is told how to record more."""
    from stealth_chrome_devtools_mcp import cli_login_pin, cli_style

    if not args.site_only:
        return
    print(
        cli_style.dim(
            f"looking at how {args.site} signs in (a browser opens; nothing is typed)"
        )
    )
    walked = cli_login_pin.walk(backend, args.site)
    cli_login_pin.show(args.site, walked)
    if not isinstance(walked, str):
        args.recorded = walked.hosts


def cmd_add(args: argparse.Namespace) -> int:
    """``stealthy login add``; see the module docstring."""
    from stealth_chrome_devtools_mcp import cli_login_method, cli_style

    _ask_first_word(args)
    _resolve(args)
    if provider := cli_login_method.ask(args):  # "Sign in with Google": its own path
        return cli_login_method.add(args, provider)
    _ask_add(args)
    entry = None
    backend = _unlocked_backend(args)
    if backend is not None:
        print(cli_style.dim(UNLOCKED_NOTE))
        _look(args, backend)
        _ask_user(args)
        entry = _entry(args)
        if _add_through(args, backend, entry):
            _added(args)
            return 0
    _add_with_passphrase(args, entry)
    _added(args)
    return 0


def _added(args: argparse.Namespace) -> None:
    from stealth_chrome_devtools_mcp import cli_login_pin, cli_style
    from stealth_chrome_devtools_mcp.embedded import vault_site

    print(
        f"{cli_style.ok('added')} {cli_style.bold(args.label)} "
        + cli_style.dim(f"({args.site})")
    )
    if args.site_only and args.recorded:
        print(cli_style.dim(f"  {vault_site.gate_text(args.site, args.recorded)}"))
    elif args.site_only:  # no walk was made, or it found no form
        hosts = vault_site.default_hosts(args.site)
        print(cli_style.dim("  " + cli_login_pin.advice(args.label, args.site, hosts)))
