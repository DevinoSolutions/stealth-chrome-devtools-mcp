"""Where a site-only login's sign-in goes, recorded by a person (T-23723).

A login that names only its site (``stealthy vault add amazon.ca``) may be typed on that
site and its ``www.`` and on the ``hosts`` recorded in its entry, and on no other host:
no login admits one while it runs (``embedded.vault_site``). This module is how a person
records them, in the two places one is at the terminal:

* ``stealthy vault add SITE`` calls :func:`walk` before it asks for the username and
  the password (``cli_login_site``): the backend spawns a browser, walks from the site's
  home page to its sign-in form, TYPES NOTHING, and answers which hosts of the site the
  sign-in used. :func:`show` prints them, and the entry is written with them.
* ``stealthy login pin LABEL`` does the same for a login that exists (one written before
  hosts were recorded, or whose sign-in moved) and ADDS what it found to the entry's
  hosts; it never removes one (``login edit LABEL --host HOST ...`` does that).

Both need a backend of this release (the walk is the backend's: a browser and a sealed
tab) and, for ``pin``, the passphrase, because it writes the vault: typed at a terminal
or on stdin with ``--passphrase-stdin``. The ``login`` TOOL has no way to record a host,
which is the point: the hosts are the decision of whoever holds the passphrase, and
whoever runs the command is shown the list (``vault add`` walks only where a person can
see it, so an agent uses ``pin``).

Module scope imports only the standard library, like ``cli_login_site``.
"""

from __future__ import annotations

import asyncio
import contextlib
from http import HTTPStatus
from typing import TYPE_CHECKING, NamedTuple

from stealth_chrome_devtools_mcp import cli_style

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

#: The longest the backend is given to walk one site (its own budget is 45 s).
WALK_TIMEOUT_S = 150.0


class Walked(NamedTuple):
    """The hosts of the site a sign-in used (``site`` and ``www.site`` first), the host
    its form is on, and what the person should know that is not a host (a form that
    submits to another domain, which was not recorded)."""

    hosts: list[str]
    form_host: str
    notes: list[str]


def add_verbs(verb: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Contribute ``pin`` to ``cli_login``'s verbs."""
    pin = verb(
        "pin",
        "record the hosts a site-only login's sign-in uses, by walking to its sign-in "
        "form (nothing is typed; the vault must be unlocked; the passphrase: a "
        "terminal or --passphrase-stdin)",
    )
    pin.add_argument("label", nargs="?", help="the login's label")


def _strings(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _answer(status: int, body: dict[str, object]) -> Walked | str:
    """What the route said: the hosts, or one sentence saying why there are none."""
    if status == HTTPStatus.OK and body.get("found") is True:
        return Walked(
            _strings(body.get("hosts")),
            str(body.get("form_host") or ""),
            _strings(body.get("notes")),
        )
    if status == HTTPStatus.OK:
        return str(body.get("reason") or "no sign-in form was found")
    if isinstance(body.get("error"), str):
        return str(body["error"])
    return f"the backend answered HTTP {status}"


async def _walk(backend: dict[str, object], site: str) -> Walked | str:
    from stealth_chrome_devtools_mcp.cli_login_try import reach
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    call, route = reach(backend)
    spawned = await call("spawn_browser", {})
    instance = str(spawned["instance_id"]) if isinstance(spawned, dict) else ""
    if not instance:
        return "the backend did not open a browser"
    try:
        status, body = await route(
            "POST",
            vault_routes.DISCOVER_PATH,
            body={"instance_id": instance, "site": site},
            patience=WALK_TIMEOUT_S,
        )
    finally:
        with contextlib.suppress(Exception):  # a browser left open is only a window
            await call("close_instance", {"instance_id": instance})
    return _answer(status, body)


def _storable(site: str, walked: Walked | str) -> Walked | str:
    """What of the backend's answer an entry can store: only bare host names of the
    site. The backend judges this too; it is asked again HERE, before the hosts are
    shown and before any secret is asked for, so nothing that would make the write
    refuse the entry is first met after a password was typed."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    if isinstance(walked, str):
        return walked
    ok = [
        h
        for h in walked.hosts
        if vault_site.hosts_problem([h]) is None and vault_site.host_in_site(h, site)
    ]
    hosts = list(dict.fromkeys([*vault_site.default_hosts(site), *ok]))
    notes = list(walked.notes)
    if lost := len(set(walked.hosts) - set(hosts)):
        notes.append(f"{lost} host name(s) cannot be recorded for {site}; not recorded")
    return Walked(hosts, walked.form_host, notes)


def walk(backend: dict[str, object], site: str) -> Walked | str:
    """Ask ``backend`` (one of this release that holds the vault unlocked) to walk to
    ``site``'s sign-in form with nothing typed: the hosts it used (:func:`_storable`),
    or the sentence saying why it could not (never an exception: a person's ``add``
    goes on without)."""
    import httpx

    from stealth_chrome_devtools_mcp.cli_login import _RefusedError
    from stealth_chrome_devtools_mcp.embedded import backend_client, backend_trust

    try:
        return _storable(site, asyncio.run(_walk(backend, site)))
    except _RefusedError as refused:  # the backend could not be shown to be ours
        return str(refused)
    except (
        httpx.HTTPError,
        backend_client.BackendCallError,
        backend_trust.UntrustedBackendError,
        OSError,
        ValueError,
    ) as exc:
        return f"the backend could not be asked ({type(exc).__name__})"


def show(site: str, walked: Walked | str, out: Callable[[str], None] = print) -> None:
    """Say what the walk found, so the person can judge it: the hosts a password will be
    typed on, those beyond the site and ``www.`` to look at twice, and any note."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    if isinstance(walked, str):
        out(cli_style.warn(f"the sign-in of {site} could not be looked at: {walked}"))
        return
    extra = [h for h in walked.hosts if h not in vault_site.default_hosts(site)]
    where = f" (its form is on {walked.form_host})" if walked.form_host else ""
    out(f"sign-in hosts of {site}: {', '.join(walked.hosts)}{where}")
    if extra:
        out(
            cli_style.warn(
                f"  {', '.join(extra)} {'is' if len(extra) == 1 else 'are'} not "
                f"{site} or www.{site}: check that the site itself runs "
                f"{'it' if len(extra) == 1 else 'them'} (a platform whose users own "
                "subdomains does not)"
            )
        )
    for note in walked.notes:
        out(cli_style.warn(f"  {note}"))


def edit_command(label: str, hosts: list[str]) -> str:
    """The command that names one more host, in backticks: ``--host`` REPLACES what is
    recorded, so it carries every host the login has now (``vault_site.allow_command``,
    the one that builds it for a refusal too)."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    return f"`{vault_site.allow_command(label, hosts, vault_site.ANY_HOST)}`"


def advice(label: str, site: str, hosts: list[str]) -> str:
    """What to say when the hosts were NOT looked at: where the login may be typed now
    and the commands that record more."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    return (
        f"{vault_site.gate_text(site, hosts)}; `stealthy login pin {label}` records "
        f"where its sign-in goes, {edit_command(label, hosts)} names one"
    )


def cmd_pin(args: argparse.Namespace) -> int:
    """``stealthy login pin LABEL``; see the module docstring."""
    from stealth_chrome_devtools_mcp import cli_login_fleet
    from stealth_chrome_devtools_mcp.cli_login import (
        _LABEL,
        _fill,
        _open,
        _RefusedError,
        _require_terminal,
        _write,
    )
    from stealth_chrome_devtools_mcp.embedded import vault_site

    _require_terminal("pin")
    _fill(args, {"label": _LABEL})
    header, key, entries = _open()
    entry = entries.get(args.label)
    if entry is None:
        raise _RefusedError(f"there is no login {args.label!r}")
    if entry.get("kind") != "password" or entry.get("login_url") is not None:
        raise _RefusedError(
            f"{args.label} has a sign-in page of its own, so it is typed only on its "
            "hosts; `stealthy login list` shows them and "
            f"{edit_command(args.label, vault_site.hosts_of(entry))} changes them"
        )
    backend = cli_login_fleet.unlocked_backend()
    if backend is None:
        raise _RefusedError(
            "no backend of this release holds the vault unlocked, so no browser can "
            "look at the site",
            hint="`stealthy login unlock` first (`--passphrase-stdin` takes the "
            "passphrase from the first line of stdin)",
        )
    site = str(entry["site"]).removeprefix("www.")
    print(cli_style.dim(f"looking at how {site} signs in; nothing is typed"))
    walked = walk(backend, site)
    show(site, walked)
    if isinstance(walked, str):
        held = vault_site.gate_text(site, vault_site.hosts_of(entry))
        raise _RefusedError(
            f"nothing was changed; {held}",
            hint=f"{edit_command(args.label, vault_site.hosts_of(entry))} names a host "
            "by hand",
        )
    kept = vault_site.hosts_of(entry)
    entry["hosts"] = list(dict.fromkeys([*walked.hosts, *kept]))
    _write(header, key, entries)
    cli_login_fleet.refresh(key)
    print(f"{cli_style.ok('pinned')} {cli_style.bold(args.label)}")
    print(cli_style.dim(f"{args.label}: {vault_site.gate_text(site, entry['hosts'])}"))
    return 0


#: Verb name -> body, merged into ``cli_login``'s command table.
COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {"pin": cmd_pin}
