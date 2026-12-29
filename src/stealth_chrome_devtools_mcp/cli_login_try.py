"""``stealthy login try LABEL --watch`` (T-22231): sign a stored login in, in a window
the person can see, narrating each step as it happens, and keep what it found.

For the time a login "just says needs_user". It needs the vault UNLOCKED (it does not
ask for the passphrase itself: ``stealthy login unlock`` does, once) and NO terminal:
every line it prints goes to stdout, so an agent can run it and read the narration.
It spawns its own disposable browser (a clone, headed), runs the ordinary ``login``
tool in it, and while that runs reads the backend's live trace (``login_trace.live``,
the same scrubbed steps the result will carry) to print each step. The sign-in itself
happens in the login's own sealed tab, exactly as for an agent: this verb adds no way
to read it, and it never sees the password.

**On anything but a sign-in the window is left open**, on the last page the login
reached (a fresh load of its scheme, host and path), so the person can look at it;
the verb says how to close it. After a sign-in the browser is closed.

**The debug bundle** (``<state dir>/login-debug/<label>-<time>/``, owner-only):

- ``trace.json``: label, time, outcome, cause, next, the sentence and every step. The
  trace never holds the password, a code, a field's value, a cookie, a query string or
  page HTML, and the username only for a ``--show-username`` login: it is safe to
  hand to an agent.
- with ``--share``, after a FAILURE only, also ``first-page.jpg`` and
  ``last-page.jpg``: screenshots of a FRESH load, in the person's own tab, of the
  first and the last page of the trace (scheme, host and path only). After a sign-in
  none is taken: that page could show the account's name, which an entry that does not
  show its username has not chosen to share. Nothing was typed into that tab, and
  the sealed tab,
  where the credentials were typed, cannot be photographed by any tool, so a
  screenshot cannot carry a typed secret or a one-time code. Without ``--share`` no
  screenshot is written, and the bundle is the trace alone.

Module scope imports only the standard library, as ``cli_login`` does.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from stealth_chrome_devtools_mcp import cli_style

if TYPE_CHECKING:
    import argparse

POLL_S = 0.7
_SAFE_LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_GOOD = ("logged_in", "already_logged_in")
Call = Callable[[str, dict[str, object]], Awaitable[object]]
Poll = Callable[[], Awaitable[list[dict[str, object]]]]


def add_verbs(verb: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Contribute ``try`` to ``cli_login``'s verbs."""
    watch = verb(
        "try",
        "sign a login in, in a window you can see, narrating each step; on a "
        "failure the window stays open and a debug bundle is written (the vault "
        "must be unlocked)",
    )
    watch.add_argument("label", help="the login's label")
    watch.add_argument(
        "--watch",
        action="store_true",
        required=True,
        help="show the sign-in in a visible window and narrate it",
    )
    watch.add_argument(
        "--share",
        action="store_true",
        help="also save screenshots of the first and last page (a fresh load; "
        "nothing typed) so the bundle can be handed over whole",
    )


class Narrator:
    """Prints a trace as it grows: a step's first line when it appears, its facts
    when the next step starts (a step learns what it saw while it runs)."""

    def __init__(self, out: Callable[[str], None]) -> None:
        self.out = out
        self.headed = 0
        self.faced = 0

    def show(self, steps: list[dict[str, object]], *, final: bool = False) -> None:
        from stealth_chrome_devtools_mcp.embedded import login_trace

        for index in range(self.headed, len(steps)):
            self._facts(steps, index)  # the step before this one is complete
            self.out(cli_style.dim(login_trace.head_of(steps[index])))
        self.headed = max(self.headed, len(steps))
        if final:
            self._facts(steps, len(steps))

    def _facts(self, steps: list[dict[str, object]], upto: int) -> None:
        from stealth_chrome_devtools_mcp.embedded import login_trace

        for index in range(self.faced, upto):
            for line in login_trace.facts_of(steps[index]):
                self.out(cli_style.dim(line))
        self.faced = max(self.faced, upto)


async def _narrate(poll: Poll, narrator: Narrator, stop: asyncio.Event) -> None:
    while not stop.is_set():
        with contextlib.suppress(
            Exception
        ):  # a narration that cannot be read never stops the login it describes
            narrator.show(await poll())
        with_timeout = asyncio.ensure_future(stop.wait())
        await asyncio.wait({with_timeout}, timeout=POLL_S)
        with_timeout.cancel()


def _refusal(label: str, message: str) -> dict[str, object]:
    """A tool that raised is an outcome too: ``refused``, with its cause and command."""
    from stealth_chrome_devtools_mcp.embedded import login_cause

    cause = login_cause.of("refused", message)
    return {
        "outcome": "refused",
        "detail": message,
        "cause": cause,
        "next": login_cause.fix(cause, label, message),
    }


def _answer_of(raw: object) -> dict[str, object]:
    return raw if isinstance(raw, dict) else {"outcome": "error", "detail": str(raw)}


async def run(
    call: Call, poll: Poll, out: Callable[[str], None], label: str
) -> tuple[dict[str, object], str]:
    """Spawn a headed browser, run ``login`` in it narrating, and return
    ``(result, instance id)``. A refusal (the tool raised) is a result too:
    ``outcome: refused``, its message as the detail."""
    spawned = await call("spawn_browser", {"headless": False})
    instance = str(spawned["instance_id"]) if isinstance(spawned, dict) else ""  # type: ignore[index]
    out(cli_style.dim(f"opened a browser (instance {instance}); the sign-in starts"))
    narrator, stop = Narrator(out), asyncio.Event()
    watcher = asyncio.ensure_future(_narrate(poll, narrator, stop))
    try:
        result = _answer_of(
            await call("login", {"instance_id": instance, "label": label})
        )
    except Exception as error:  # noqa: BLE001  PERMANENT(a refusal is the answer being explained, not a crash)
        result = _refusal(label, str(error))
    finally:
        stop.set()
        await watcher
    trace = result.get("trace")
    if isinstance(trace, list):
        narrator.show([step for step in trace if isinstance(step, dict)], final=True)
    return result, instance


def _pages(result: dict[str, object]) -> tuple[str, str]:
    """The first and the last page the trace names (``""`` for none)."""
    trace = result.get("trace")
    pages = [
        str(step["page"])
        for step in (trace if isinstance(trace, list) else [])
        if isinstance(step, dict) and step.get("page")
    ]
    return (pages[0], pages[-1]) if pages else ("", "")


def _take(path: Path) -> bytes:
    data = path.read_bytes()
    path.unlink(missing_ok=True)
    return data


async def _shot(call: Call, instance: str, url: str) -> bytes | None:
    """A screenshot of a fresh load of ``url`` in the caller's own tab."""
    if not url.startswith(("http://", "https://")):
        return None
    await call("navigate", {"instance_id": instance, "url": url})
    await asyncio.sleep(2.0)
    shot = await call("take_screenshot", {"instance_id": instance, "format": "jpeg"})
    if isinstance(shot, str):
        return base64.b64decode(shot)
    saved = shot.get("file_path") if isinstance(shot, dict) else None
    if not isinstance(saved, str):
        return None
    # a large screenshot is saved by the backend: take the bytes and remove its copy
    return await asyncio.to_thread(_take, Path(saved))


def bundle_dir(label: str) -> Path:
    """The directory a bundle goes in: owner-only, under the state dir. The label is
    a vault label (``a-z``, ``0-9``, ``-``): nothing else may reach a path."""
    from stealth_chrome_devtools_mcp.embedded import backend_registry, backend_token

    if not _SAFE_LABEL.fullmatch(label):
        raise ValueError("a login label is 1-63 characters of a-z, 0-9 and '-'")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = backend_registry.STATE_DIR / "login-debug" / f"{label}-{stamp}"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "nt":
        backend_token.owner_only(path)
    return path


def _put(path: Path, data: bytes) -> None:
    """Write ``data`` to a new owner-only file (mode on POSIX, a protected DACL on
    Windows, where a mode does nothing)."""
    from stealth_chrome_devtools_mcp.embedded import backend_token

    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    backend_token.owner_only(path)


async def write_bundle(
    call: Call, instance: str, result: dict[str, object], where: Bundle
) -> list[str]:
    """Write ``trace.json`` (and, when ``where.share``, two screenshots): the names."""
    record = {
        "label": where.label,
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        **{
            key: result.get(key)
            for key in ("outcome", "cause", "next", "detail", "trace")
        },
    }
    _put(where.directory / "trace.json", json.dumps(record, indent=2).encode())
    written = ["trace.json"]
    if where.share and result.get("outcome") not in _GOOD:
        # Only after a failure: a fresh load in this browser after a sign-in could show
        # the signed-in page, and with it an account name the entry did not
        # choose to show.
        first, last = _pages(result)
        for name, url in (("first-page.jpg", first), ("last-page.jpg", last)):
            data = None
            with contextlib.suppress(Exception):  # a failed screenshot costs one file
                data = await _shot(call, instance, url)
            if data:
                _put(where.directory / name, data)
                written.append(name)
    return written


class Bundle(NamedTuple):
    """Where a bundle goes, whose it is and whether it carries screenshots."""

    directory: Path
    label: str
    share: bool


async def _keep(
    call: Call,
    instance: str,
    result: dict[str, object],
    where: Bundle,
    good: bool,
) -> list[str]:
    """Park a failed sign-in's window on its last page, then write the bundle."""
    if not good and instance:
        _first, last = _pages(result)
        if last.startswith(("http://", "https://")):
            with contextlib.suppress(Exception):  # parking the window is a courtesy
                await call("navigate", {"instance_id": instance, "url": last})
    return await write_bundle(call, instance, result, where)


class _Printer:
    """``out`` that remembers its first failure instead of raising it, so a print that
    fails (an encoding, a closed pipe) cannot cut the verb short: the window is dealt
    with and the trace is written first, then :func:`try_it` raises what it kept."""

    def __init__(self, out: Callable[[str], None]) -> None:
        self.out, self.failed = out, None

    def __call__(self, text: str) -> None:
        if self.failed is None:
            try:
                self.out(text)
            except Exception as error:  # noqa: BLE001  PERMANENT(kept, raised by try_it once the verb's work is done)
                self.failed = error


async def try_it(
    call: Call,
    poll: Poll,
    out: Callable[[str], None],
    where: Bundle,
) -> tuple[dict[str, object], str, list[str]]:
    """The whole verb against a backend reached by ``call`` and ``poll``: run, report,
    keep or close the browser, write the bundle. ``(result, instance, files)``. What
    printing raises is raised at the end, after the bundle and the close."""
    out = printer = _Printer(out)
    files: list[str] = []
    result: dict[str, object] = {}
    instance, good = "", False
    try:
        result, instance = await run(call, poll, out, where.label)
        good = result.get("outcome") in _GOOD
        outcome = str(result.get("outcome"))
        out("")
        out(
            f"{(cli_style.ok if good else cli_style.warn)(outcome)}: "
            f"{result.get('detail')}"
        )
        if result.get("cause"):
            out(f"cause: {result['cause']}")
        if result.get("next"):
            out(f"next: {result['next']}")
    finally:
        # Whatever printing did (it can fail on an encoding or a closed pipe): the
        # trace is written, and a window whose sign-in worked is closed.
        try:
            if result:
                files = await _keep(call, instance, result, where, good)
        finally:
            if good and instance:
                await call("close_instance", {"instance_id": instance})
    if good and instance:
        out(cli_style.dim("its browser is closed"))
    elif instance:
        out(
            f"the window is left open for you to look at; close it with "
            f'`stealthy call close_instance --json \'{{"instance_id": "{instance}"}}\'`'
        )
    out(f"debug bundle: {where.directory}  ({', '.join(files)})")
    if where.share and good:
        out(
            cli_style.dim(
                "  no screenshots after a sign-in: that page could show the "
                "account's name"
            )
        )
    if not where.share:
        out(
            cli_style.dim(
                "  trace.json holds no secret and may be handed to an agent; "
                "--share adds screenshots"
            )
        )
    if printer.failed is not None:
        raise printer.failed
    return result, instance, files


Route = Callable[..., Awaitable[tuple[int, dict[str, object]]]]


def reach(backend: dict[str, object]) -> tuple[Call, Route]:
    """Prove ``backend`` is the one that holds this shell's token, strictly, and give
    back what talks to it: ``call(tool, arguments)`` and ``route(method, path, body=...,
    params=..., patience=...)``, which answers ``(HTTP status, JSON object)``. The proof
    is made again at every send, and the token goes to the listener only while it is the
    one that proved itself. ``stealthy login try`` and ``stealthy login pin`` (and the
    walk ``vault add`` makes) all reach a backend this way."""
    import httpx

    from stealth_chrome_devtools_mcp.cli_login import _RefusedError
    from stealth_chrome_devtools_mcp.embedded import (
        backend_client,
        backend_token,
        backend_trust,
        singleton,
    )

    port = int(str(backend["port"]))
    url = singleton._backend_http_url(port)
    root = url.split("/mcp")[0]
    who = f"the backend on port {port}"
    with httpx.Client(trust_env=False, timeout=5.0) as probe:  # again, at the send
        if refused := backend_token.prove(probe, url, who):  # strict, every time
            raise _RefusedError(refused, hint="`stealthy restart` starts your own")

    async def call(name: str, arguments: dict[str, object]) -> object:
        return await backend_client.call_tool(
            url, name, arguments, budget_seconds=240.0
        )

    async def route(
        method: str,
        path: str,
        *,
        body: object = None,
        params: dict[str, str] | None = None,
        patience: float = 5.0,
    ) -> tuple[int, dict[str, object]]:
        proved = await backend_trust.avouch(url, who)
        if isinstance(proved, str):
            raise backend_trust.UntrustedBackendError(proved)
        async with httpx.AsyncClient(trust_env=False, timeout=patience) as client:
            reply = await client.request(
                method,
                root + path,
                params=params,
                json=body,
                headers=backend_trust.token_headers(root + path, proved),
            )
        answer = reply.json()
        return reply.status_code, answer if isinstance(answer, dict) else {}

    return call, route


def cmd_try(args: argparse.Namespace) -> int:
    """``stealthy login try LABEL --watch``; see the module docstring."""
    from stealth_chrome_devtools_mcp import cli_login_fleet
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    backend = cli_login_fleet.unlocked_backend()
    if backend is None:
        raise _RefusedError(
            "no backend of this release holds the vault unlocked, so nothing can "
            "be signed in",
            hint="`stealthy login unlock` first (`--passphrase-stdin` takes the "
            "passphrase from the first line of stdin)",
        )
    call, route = reach(backend)

    async def poll() -> list[dict[str, object]]:
        _status, body = await route(
            "GET", vault_routes.TRACE_PATH, params={"label": args.label}
        )
        steps = body.get("steps", [])
        return steps if isinstance(steps, list) else []

    print(cli_style.dim(f"signing {args.label} in, in a window you can watch"))
    result, _instance, _files = asyncio.run(
        try_it(
            call,
            poll,
            print,
            Bundle(bundle_dir(args.label), args.label, args.share),
        )
    )
    return 0 if result.get("outcome") in _GOOD else 1


#: Verb name -> body, merged into ``cli_login``'s command table.
COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {"try": cmd_try}
