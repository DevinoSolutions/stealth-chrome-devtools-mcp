"""The ``browser-management`` tools. See ``tool_sections/__init__.py`` for the contract.

plan_SERVERSPLIT slice 10 — the second-largest section and the one that owns the
BROWSER's own lifecycle: ``spawn_browser`` (the plan's largest single tool),
``close_instance``, the three history verbs and ``navigate``.

Two things make this section different from the nine before it, and both are
reasons the mechanism had to be proven elsewhere first:

* ``spawn_browser`` carries the F-808/F-810 headed-visibility guard, which runs
  BEFORE the ``try`` and outside it, so a spawn nobody could ever see refuses
  without first cloning a profile dir onto disk. It reads
  ``rt.display_context.display_context()`` for the refusal message and calls
  ``desktop_launch.can_deliver_headed_window()`` through a function-local import
  — both carried verbatim, including the local import, which is what keeps
  ``desktop_launch`` off this module's import graph.
* ``spawn_browser`` and ``close_instance`` are the two ends of the on-disk
  profile/clone lifecycle, so six of this module's calls land in
  ``rt.clone_storage`` — the disk subsystem, resolved at call time like every
  other singleton, which is what keeps
  ``tests/test_clone_storage.py``'s "patch it THERE, not on server" pin true of a
  body that no longer lives in ``server.py``.

Bodies moved verbatim: the only edits are the dropped registration decorator
(contract rule 2 — registration is driven from ``server.py``'s binding loop, once
per execution of that module body) and the rewrite of the singleton/knob reads to
``rt.<name>``, resolved at CALL time against the one patchable home (contract
rule 3). Docstrings and signatures are byte-identical — FastMCP surfaces them and
``tests/goldens/tool_surface.json`` is a HARD golden for this migration — and so
is ``get_instance_state``'s ``# F-164 non-CDP`` marker comment, which
``tests/test_cdp_timeout.py`` follows into this file through
``tests/source_scan.py``.
"""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from stealth_chrome_devtools_mcp.embedded import (
    clone_protection,
    profile_target,
    tab_identity,
    tool_errors,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as rt
from stealth_chrome_devtools_mcp.embedded.models import BrowserOptions
from stealth_chrome_devtools_mcp.embedded.platform_utils import (
    is_running_as_root,
    is_running_in_container,
)
from stealth_chrome_devtools_mcp.embedded.proxy_utils import require_valid_proxy
from stealth_chrome_devtools_mcp.embedded.tool_errors import (
    ToolError,
    _require_landing_ok,
    _require_tab,
)
from stealth_chrome_devtools_mcp.settings import get_settings

if TYPE_CHECKING:  # pragma: no cover - typing only
    # Quoted at the one use site rather than `from __future__ import
    # annotations`: that import would stringify EVERY annotation in this module,
    # including the eight tool signatures FastMCP builds `tool_surface.json`'s
    # HARD golden from.
    from stealth_chrome_devtools_mcp.embedded.models import BrowserInstance

SECTION = "browser-management"

# How many times a spawn drives a profile selection before giving up. Named
# rather than inline because the LAST attempt is now a decision: it must not ask
# for a re-selection, since nothing will ever drive one (F-834 stage 1).
_SPAWN_ATTEMPTS = 3


async def spawn_browser(
    headless: bool = False,
    user_agent: str | None = None,
    viewport_width: int = 1920,
    viewport_height: int = 1080,
    proxy: str | None = None,
    browser_args: list[str] | None = None,
    timezone_id: str | None = None,
    idle_timeout_seconds: int | None = None,
    block_resources: list[str] | None = None,
    extra_headers: dict[str, str] | None = None,
    session: str | None = None,
    seed_from: str | None = None,
    user_data_dir: str | None = None,
    sandbox: Any | None = None,
) -> dict[str, Any]:
    """
    Spawn a new browser instance.

    Args:
        headless (bool): Run in headless mode.
        user_agent (Optional[str]): Custom user agent string.
        viewport_width (int): Requested browser WINDOW width in pixels (outer, not
            the CSS viewport). Best-effort: a headed window is clamped to the work
            area of the LAUNCHING context's desktop — the user's monitor only when
            the backend runs on it (F-808), not the caller's screen — so a request
            larger than that desktop lands smaller.
        viewport_height (int): Requested browser WINDOW height in pixels, same
            best-effort clamping as viewport_width.
        proxy (Optional[str]): Proxy server URL. Schemes: http, https, socks4 (not with credentials), socks5, socks, socks5h; a bare host:port is http. Write a username or password containing `/`, `?` or `#` percent-encoded, and a literal `%` as `%25` (a `%` plus two hex digits is an escape); `@` and `:` in a password work either way, a `:` in a username must be `%3A`.
        browser_args (Optional[List[str]]): Additional browser launch args. While a login vault exists only --window-size, --window-position, --start-maximized, --lang, --accept-lang, --user-agent, --disable-blink-features=AutomationControlled (that one value) and http(s) start pages are accepted (the other feature-list switches --disable-features, --enable-features and --enable-blink-features are not); any other switch is refused (`stealthy login destroy` removes the vault).
        timezone_id (Optional[str]): IANA timezone ID applied via CDP timezone override.
        idle_timeout_seconds (Optional[int]): Idle timeout override in seconds for automatic instance cleanup.
        block_resources (Optional[List[str]]): List of resource types to block (e.g., ['image', 'font', 'stylesheet']).
        extra_headers (Optional[Dict[str, str]]): Additional HTTP headers.
        session (Optional[str]): The NAME of a persistent browser session — THE
            one documented way to ask for a profile, and the only one to use.
            Leave UNSET for normal use: an unnamed spawn ALWAYS gets a disposable
            copy of the shared ``default`` session and deletes it as soon as the
            browser closes, so you never manage or clean up sessions. It never
            opens ``default`` itself, whether or not anything has it open (F-966),
            so closing your instance cannot close the shared browser; on a
            brand-new install with nothing to copy it starts EMPTY and says so in
            ``seed_warning``. Set it only when the user has EXPLICITLY asked to
            keep a login: a named
            session is NOT auto-cleaned and persists on disk indefinitely, so
            treat creating one as a deliberate, space-consuming action, and do
            not invent names. ``session="default"`` opens the SHARED session
            itself — the profile every new session is seeded from and the one a
            human logs in to; it is reserved and is never a session of your own,
            and ``close_instance`` will not close its browser (or ``fleet``'s)
            unless it is given that ``session`` name too.
            A session is a NAME, not a path: pass ``user_data_dir`` to open a
            directory by path.
            A named session is never deleted by close_instance, by the clone GC,
            by `cleanup --apply` or by `kill-orphans`, and since F-888 its
            BROWSER survives the backend too: a
            backend that stops, restarts, heals or crashes leaves such a browser
            RUNNING, and it is RE-ATTACHED to over CDP rather than replaced, so a
            human's logged-in session is not lost. Two paths reach it and you need
            neither by name: a new backend adopts the browsers it finds recorded
            at its own startup (same instance_id as before), and spawning with a
            session a live browser still holds re-attaches to THAT browser
            instead of walking to a sibling directory. The answer then
            carries ``spawn_diagnostics["reattached"]: true`` plus the holder's
            pid, and the page is the one that was already open — not a fresh tab
            on the same cookies. A spawn naming NOTHING never re-attaches and is
            never handed a browser that is already running (F-966): it asked for
            a browser of its own, so it gets a disposable copy of the seed, with
            the live cookies of the ``default`` session handed over when this
            backend drives it. So to recover a logged-in browser whose backend
            died, just spawn with the same session. On that path the
            arguments that describe a LAUNCH cannot apply to a browser already
            running: headless, user_agent, viewport, proxy, browser_args,
            timezone_id and extra_headers are IGNORED rather than refused, and the
            ones you passed are listed in
            ``spawn_diagnostics["ignored_spawn_args"]`` — refusing over a viewport
            would send the spawn to a different directory and lose the login.
            ``block_resources`` IS applied. What the dead backend held and nobody
            can read back off a running browser is named in
            ``spawn_diagnostics["not_restored"]``. The one case that refuses is a
            browser this backend does not DRIVE — another backend's Chrome, or
            the human's own — because its cookies can only come over a CDP
            connection of ours and there is none: a copy of a profile Chrome is
            writing to carries none of them. Since F-915 that REFUSES the whole
            spawn rather than starting a new browser beside it. Nothing is
            created, that browser is left running and untouched, and the error
            names the holder and both ways on — close it (``stealthy close
            <instance> --session NAME``, or stop the backend that owns it:
            RUNBOOK, "Recover a stranded login")
            and spawn again, or pass a free ``session`` name for a new session
            of your own.
        seed_from (Optional[str]): The NAME of an existing session to copy when
            ``session`` names one that does not exist yet — so a new session
            starts with that session's cookies and logins instead of the
            shared ``default`` session's. Leave UNSET for normal use; unset
            means ``default``, which is exactly what every session has always
            been seeded from.
            It applies ONLY at creation: passing it with a ``session`` that
            already exists is an ERROR naming where that session was actually
            seeded from, never a silent no-op and never a re-seed — opening a
            session keeps what it holds, and overwriting a login a human typed
            by hand is not something a flag should be able to do by accident.
            It needs a ``session`` of its own, so it is also an error with no
            ``session`` or with ``session="default"``.
            The source must EXIST. It MAY be open in a browser, but only one
            THIS backend drives — a session you spawned through this tool, the
            common case after ``spawn --session work --headed`` and a hand
            login. Then its COOKIES are read out of the running browser over
            CDP and written into the new session, and the answer says so:
            ``seeded_via: "cdp-cookies"`` plus counts. A source held by a
            browser this backend does not drive (another backend's, or a Chrome
            nobody here launched) is refused BY NAME, because there is no
            connection of ours to ask for its cookies and a file copy of a live
            profile carries none at all — the jar is held open and skipped, and
            nothing can say afterwards what was lost.
            ``default`` — the value an UNSET ``seed_from`` means — has its own
            three outcomes, because it is the session a human logs in to and
            its window is normally still open. The copy always comes from the
            seed, a separate closed copy of it, and never from the live
            directory. If this backend is driving that window, the live jar is
            handed over on top of that copy, exactly as for a named source
            (``seeded_via: "cdp-cookies"``) — which matters because the seed is
            NOT refreshed while ``default`` is open, so the copy alone can be
            days old. If a Chrome we do not drive holds it, the copy happens
            anyway (``seed_changed_since`` says the seed is behind). The only
            refusal is no seed yet AND ``default`` open: nothing is created, and
            closing that window once writes the seed.
            WHAT A HAND-OFF CARRIES IS COOKIES AND NOTHING ELSE: every kind
            (session, persistent, HttpOnly, Secure, SameSite=None and
            Partitioned), and the WHOLE jar — every site that session is logged
            into, not just the one you had in mind. It does NOT carry
            ``localStorage``, ``sessionStorage``, IndexedDB, Cache Storage, any
            service-worker registration, or saved passwords/autofill. A site
            that keeps its token in ``localStorage`` will NOT be logged in.
            Those stores come across only from a source that is CLOSED, where
            the file copy can read them — with the one exception that a session
            cookie is never on disk at all and so only ever arrives this way.
            If the hand-off fails the session is still created and still works;
            the answer then says ``seeded_via: "copy"`` with
            ``cookie_handoff_error``.
            The other exception is ``default`` itself, whose copyable form the
            product maintains separately, so seeding from it works whether or
            not it is open (that copy can be as old as the last time ``default``
            was closed, which the answer reports as ``seed_changed_since``).
            What the new session records is the source's NAME:
            ``spawn_diagnostics["profile_selection"]["seeded_from"]``, a word
            you can pass straight back as ``session=``.
        user_data_dir (Optional[str]): DEPRECATED, and the ONE thing it still
            buys you is an absolute PATH, which ``session`` refuses. For a name
            it resolves to exactly the same profile ``session`` does — it is the
            same argument under the older word, not a second one — so passing
            both with DIFFERENT values is an error rather than a precedence you
            cannot see. Everything said about ``session`` above applies to it; while a login vault exists it takes a NAME, never a path.
        sandbox (Optional[Any]): Enable browser sandbox. Accepts bool, string ('true'/'false'), int (1/0), or None for auto-detect.

    Network interception captures request/response metadata by default, but
    response *bodies* are NOT stored unless capture is enabled — via
    set_network_capture_filters(capture_bodies=True) or
    STEALTH_MCP_NETWORK_CAPTURE_BODIES=1 (F-605, off by default). When on, the
    body store is byte-bounded (STEALTH_MCP_NETWORK_BODY_MAX_BYTES per body,
    STEALTH_MCP_NETWORK_BODY_STORE_MAX_BYTES total). get_response_content
    live-refetches a body on demand regardless of this setting.

    Returns:
        Dict[str, Any]: Instance information including instance_id. A named
        session already running HERE (e.g. ``fleet``) comes back as is, with
        ``already_running: true`` and its ``session_lock``, never walked. ``viewport`` is
        the window size Chrome ACTUALLY produced (measured post-launch, F-804), not
        an echo of the request; ``spawn_diagnostics["window_size"]`` carries
        ``requested``/``actual``/``inner_viewport``/``clamped`` so a size the OS
        overrode is visible rather than silent.
    """
    # FIRST of the two pre-flight guards, and outside the try, for three reasons
    # (F-894 review M1 + m9 + its round-3 CI red). `adopt_held_profile` matches
    # the requested directory against live browsers, so an absolute snapshot path
    # with a browser on it — the exact state F-893 is about — was ADOPTED and the
    # resolver, which is where the reservation used to be asked, never saw the
    # request. A caller-input refusal raised inside the try would be re-wrapped by
    # the handler as "Failed to spawn browser: …", which is the wrong label for a
    # request we declined to act on at all. And it sits AHEAD of the F-808 guard
    # below because a refusal about what the CALLER ASKED FOR outranks one about
    # what THIS HOST can do: a reserved path is refused on every machine there is,
    # while "no desktop here" is a fact about this backend, and a caller told the
    # second about a request that fails the first goes looking for a display they
    # do not need (measured: every headless CI cell answered the F-808 message
    # for a reserved snapshot path). Neither guard has a side effect.
    # The rule has one home; this is the second site that asks it.
    #
    # It is also where the TWO spellings become ONE (F-896): `session` and
    # `user_data_dir` are read as a single request and ANSWER the directory it
    # means, so every line below sees one value. `session="default"` is the
    # shared profile by the time it reaches the re-attach, which is what lets
    # that re-attach find a browser already open on it.
    user_data_dir = rt.clone_storage.require_allowed_user_data_dir(
        user_data_dir, session
    )

    # F-898's witness, taken ONCE and handed to both asks below, so the
    # pre-flight and the resolver cannot disagree about whether a live source
    # is one of ours. It is the only thing that turns F-897's blanket refusal
    # of a running source into a seed: a browser THIS backend drives can be
    # asked for its cookies over CDP, and one it does not drive cannot be. Taken
    # unconditionally because it is one lock-guarded read of the instance table
    # (plus the liveness check `list_instances` already does, which is what
    # keeps a dead browser from being offered as a source), and because a
    # snapshot taken only sometimes is a second code path through the same gate.
    driven = await rt.cookie_handoff.driven_profiles(rt.browser_manager)

    # F-897, and it has to be HERE rather than only in the resolver: a session
    # whose browser is still running is a session that EXISTS, and the
    # re-attach below would adopt that browser without the resolver ever
    # seeing the request — so `--from` would be silently dropped in exactly the
    # case a caller most wants to be told about. It takes the ANSWER above,
    # because "is this the shared session" and "does it already exist" are
    # questions about the directory a request MEANS. The resolver asks again;
    # it is public and has its own callers, and the cost is one `exists()`.
    seed_from = rt.clone_storage.require_allowed_seed_from(
        seed_from, user_data_dir, driven=driven.holds
    )
    require_valid_proxy(proxy)  # caller input: refuse before any clone (T-23747)

    # Then the HOST-shaped guard, also outside the try so it is not re-wrapped
    # (F-808): a spawn nobody could ever see must not first clone a profile dir
    # onto disk. F-810 demoted it to a FALLBACK: it fires only when delegation is
    # impossible.
    from stealth_chrome_devtools_mcp.embedded import desktop_launch

    if not headless and not desktop_launch.can_deliver_headed_window():
        raise ToolError(
            f"This backend runs in a context that cannot display a window "
            f"({rt.display_context.display_context()}), so a headed browser would launch "
            "invisibly (F-808), and no user is logged on at the desktop for the OS to "
            "launch it there instead (F-810). Start the backend from a desktop session "
            "or pass headless=True; `stealth-chrome-devtools doctor` lists the contexts."
        )

    # Outside the try: the handler READS `held` (why a re-attach was not taken).
    held = rt.browser_reattach.Held()
    gate = await rt.browser_reattach.directory_gate.hold(user_data_dir)  # F-961
    try:
        # What the CALLER passed, captured before the resolution below turns an
        # unset `sandbox` into a real bool. `ignored_spawn_args` reports the
        # arguments a caller gave that a running browser cannot be given, and a
        # field whose docstring says "the ones you passed" has to be true of the
        # one argument this handler fills in for them — it named `sandbox` on
        # every single re-attach, which devalues the field for the args that
        # matter (F-888 re-review M-new-3).
        requested_sandbox = sandbox
        sandbox = _resolved_sandbox(sandbox)

        # BEFORE profile selection, because selection is where F-871's walk to
        # <name>-2 happens: a live browser already holding the requested profile
        # is RE-ATTACHED to rather than walked away from (F-888). The browser
        # this exists for has no registry entry at all — its owner backend died
        # and the successor rewrote the record without it — so the directory the
        # caller just named is the only thing that still finds it. Answers an
        # empty `Held` for every other case, including a live sibling backend's
        # browser, and never raises: an adoption that cannot happen costs this
        # spawn nothing but the reason it reports.
        # Asked ONLY for a directory the caller NAMED. A spawn naming nothing
        # asked for a browser of its own: it is always a clone (F-966), so there
        # is no directory of the caller's to find a browser on. F-931 asked it
        # about master instead, which handed a stranded `default` browser to
        # whoever wanted "a browser" — the incident's shape by another door — and
        # the holder of master is the resolver's to copy from or refuse, jar and
        # all, exactly as when this backend drives it.
        if user_data_dir:
            held = await rt.browser_reattach.adopt_held_profile(
                rt.browser_manager,
                rt.process_cleanup,
                user_data_dir,
                ignored_args=_launch_only_args(
                    headless=headless,
                    user_agent=user_agent,
                    viewport_width=viewport_width,
                    viewport_height=viewport_height,
                    proxy=proxy,
                    browser_args=browser_args,
                    timezone_id=timezone_id,
                    extra_headers=extra_headers,
                    sandbox=requested_sandbox,
                ),
            )
        if held.instance_id:
            record = await _adopted_instance_record(held.instance_id, block_resources)
            return {
                **rt.fleet_session.reused_record(record),
                **rt.fleet_session.reuse_answer(held.running, user_data_dir),
                **rt.fleet_session.headless_mismatch(headless, record.get("headless")),
                **await rt.tab_binding.claim(rt.browser_manager, held.instance_id),
            }

        profile_selection = await rt.clone_storage.resolve_profile_selection(
            user_data_dir, seed_from=seed_from, driven=driven.holds
        )
        spawn_errors = []

        for spawn_attempt in range(_SPAWN_ATTEMPTS):
            selected_user_data_dir = profile_selection["user_data_dir"]
            options = BrowserOptions(
                headless=headless,
                user_agent=user_agent,
                viewport_width=viewport_width,
                viewport_height=viewport_height,
                proxy=proxy,
                browser_args=browser_args or [],
                timezone_id=timezone_id,
                idle_timeout_seconds=idle_timeout_seconds,
                block_resources=block_resources or [],
                extra_headers=extra_headers or {},
                user_data_dir=selected_user_data_dir,
                sandbox=sandbox,
                auto_clone=(profile_selection.get("profile_role") == "clone"),
                guard_rotation=rt.fleet_session.guards_rotation(profile_selection),
            )
            try:
                instance = await rt.browser_manager.spawn_browser(options)
                user_data_dir = selected_user_data_dir
                break
            except Exception as spawn_error:
                spawn_errors.append(f"{type(spawn_error).__name__}: {spawn_error}")
                # This attempt's clone never became an instance (T-5968): delete it.
                if profile_selection.get("profile_role") == "clone":
                    await clone_protection.abandon(
                        selected_user_data_dir,
                        rt.clone_storage._profile_may_be_held,
                        rt.clone_storage.clone_root_dir(),
                    )
                if spawn_attempt == _SPAWN_ATTEMPTS - 1:
                    # The budget is spent and the `else` raises below: a
                    # re-selection here would copy a whole tree nobody drives.
                    continue
                # The SAME witness as the first selection (F-914): the second
                # door onto the held-shared-session rule, which a retry that
                # asked nobody would answer with the clone the resolver refuses.
                fallback_selection = await rt.clone_storage._fallback_profile_selection(
                    profile_selection, spawn_attempt, driven=driven.holds
                )
                if fallback_selection is None:
                    raise
                profile_selection = fallback_selection
        else:
            raise Exception("; ".join(spawn_errors))

        tab = await rt.browser_manager.get_tab(instance.instance_id)
        if tab:
            await rt.network_interceptor.setup_interception(
                tab, instance.instance_id, block_resources
            )
        # F-898: the file copy ran against a directory Chrome is writing to and
        # carried no cookies, so the jar comes across here, after the target
        # exists. It never raises: a failed hand-off is a session missing its
        # cookies, not a spawn that failed.
        cookie_seed = await _seed_cookies_over_cdp(profile_selection, instance)

        spawn_diagnostics = await rt.browser_manager.get_spawn_diagnostics(
            instance.instance_id
        )
        if isinstance(spawn_diagnostics, dict):
            rt.fleet_session.annotate_diagnostics(
                spawn_diagnostics,
                selection=profile_selection,
                public={
                    **rt.clone_storage._public_profile_selection(profile_selection),
                    **cookie_seed,
                },
                declined=held.declined,
                retries=spawn_errors,
            )
        return {
            "instance_id": instance.instance_id,
            "state": instance.state,
            "headless": instance.headless,
            "viewport": instance.viewport,
            "spawn_diagnostics": spawn_diagnostics or {},
            **rt.fleet_session.seed_warning(profile_selection, cookie_seed),
            **await rt.tab_binding.claim(rt.browser_manager, instance.instance_id),
        }
    except Exception as e:
        # A spawn that failed onto a directory a live browser HOLDS is the one
        # failure where the remedy is not "try again": that browser is still
        # running and still has the login, and why we did not take it over is the
        # only useful thing to say (F-888). Without this the caller gets the bare
        # launch failure and no hint that the thing they asked for exists.
        raise ToolError(
            f"Failed to spawn browser: {e!s}"
            + (
                f" The re-attach was not taken: {held.declined}."
                if held.declined
                else ""
            )
        )
    finally:
        gate.release()


async def _seed_cookies_over_cdp(
    profile_selection: dict[str, Any], instance: "BrowserInstance"
) -> dict[str, Any]:
    """Hand the live source's cookie jar to the session just spawned (F-898).

    ``{}`` for every spawn but the one the resolver marked, which is the branch
    that actually COPIED from a session whose browser THIS backend drives. The
    selection key carries the source DIRECTORY and is dropped before the
    caller ever sees it (``clone_storage._public_profile_selection``); what the
    caller is told is ``seeded_via`` and counts.

    **Why this is not a ``ToolError``.** The new session exists, its browser is
    running and everything a file copy could carry is in it — what failed is an
    augmentation. Raising would take a working session away from the caller and
    leave a directory on disk that a retry would then refuse as "already
    exists" (``profile_source.require_new_session``'s fourth refusal), i.e. the
    worst of both. So the failure is REPORTED, in the one field a caller reads
    about where this session came from, and the word is the mechanism that did
    run: ``seeded_via: "copy"``, which is true and is exactly what 2.1.12 would
    have refused to give them at all.

    **The source is re-derived rather than reused** from the pre-flight
    snapshot: a whole browser launch has happened since, and whether that
    browser is still ours is a fact with a lifetime. A source that closed in
    the meantime reports no instance and takes the same reported path as any
    other failure.

    **No cookie name or value reaches the log** — ``cookie_handoff.failure``
    repeats the text of a ``HandoffError`` (which that module wrote, and which
    is shape only) and reports anything else by its TYPE alone; and the warning
    deliberately does NOT pass ``error=exc``: that forwards ``exc_info``, and
    the exception behind a failed ``Storage.setCookies`` is Chrome's answer to a
    command whose parameters were the jar itself. This is the one place in the
    tree where F-869's convenience is declined on purpose, and it is declined
    because the payload here is credentials rather than page shape.

    **The timeout's ``raise … from None`` is the one place that discipline does
    NOT apply, and it says so rather than being copied** (review N2). What it
    suppresses is a ``ToolError`` THIS TREE wrote — ``rt._with_cdp_timeout``'s,
    whose text names a budget and an instance id and can never name a cookie —
    so unlike ``cookie_handoff._step``'s identical-looking line it is not
    hiding a payload, and the reason is simply that the replacement says
    strictly more than the thing it replaces. Keeping the chain would cost
    nothing either: the ``HandoffError`` is caught by the handler two lines
    below, which reads ``failure(exc)`` and never a ``__context__``, so no
    traceback is built from it. ``from None`` is written for the READER — this
    module raises three ``HandoffError``s here and a chained one among them
    would invite exactly the question of whether Chrome's answer travels with
    it.
    """
    source_dir = profile_selection.get(rt.clone_storage.LIVE_SEED_KEY)
    if not source_dir:
        return {}

    failed = rt.cookie_handoff.HandoffError
    try:
        driven = await rt.cookie_handoff.driven_profiles(rt.browser_manager)
        source_id = driven.instance(Path(source_dir))
        # F-939: a source another backend drives is read over its debug port.
        port = profile_selection.get(profile_target.LIVE_PORT_KEY)
        if source_id is None and not port:
            raise failed("the source browser is no longer driven by this backend")
        source = await rt.browser_manager.get_browser(source_id) if source_id else None
        target = await rt.browser_manager.get_browser(instance.instance_id)
        if target is None or (source is None and source_id is not None):
            raise failed("a browser for the hand-off could not be resolved")
        try:
            handoff = await rt._with_cdp_timeout(
                rt.cookie_handoff.hand_off(source, target)
                if source is not None
                else rt.cookie_handoff.hand_off_from_port(int(port), target),
                instance_id=instance.instance_id,
            )
        except ToolError:
            # The budget expired (review S3). `_with_cdp_timeout` is the only
            # thing under this `await` that speaks the error convention —
            # `hand_off` raises `HandoffError` and nothing else — so a
            # `ToolError` here is the timeout and can be named as one. Left
            # alone it reached the operator as `NOT carried (ToolError)`, which
            # names neither the mechanism nor the half that failed, for what is
            # the likeliest real failure of all: a wedged source browser.
            raise failed("the hand-off did not finish inside the CDP timeout") from None
    except Exception as exc:  # PERMANENT(F-898): reported, never raised — see above
        reason = rt.cookie_handoff.failure(exc)
        rt.debug_logger.log_warning(
            "browser_management",
            "_seed_cookies_over_cdp",
            f"cookie hand-off did not complete ({reason}); the session was "
            "created from the file copy alone",
        )
        return {
            "seeded_via": rt.cookie_handoff.VIA_COPY,
            "cookie_handoff_error": reason,
            "seed_warning": f"The source's cookies were NOT carried ({reason}): this "
            "session has only what was on disk, so it is probably signed out.",
        }
    record = handoff.record()
    rt.fleet_session.record_live_seed(profile_selection, record)
    return record


def _launch_only_args(**passed: Any) -> list[str]:
    """The spawn arguments a RUNNING browser cannot be given (F-888).

    Every one of these describes how Chrome is LAUNCHED — its command line, its
    window, the proxy it dials through — and a browser that is already running
    was launched without them. They are REPORTED, never refused: refusing a
    re-attach because the caller also passed a viewport would send the spawn to
    F-871's walk and lose the login the re-attach exists to save.

    Only what differs from the tool's own default is named, because a caller who
    passed nothing asked for nothing. ``block_resources`` is deliberately absent
    — interception IS re-established on the adopted tab — and so are
    ``user_data_dir`` (which is how we found the browser) and
    ``idle_timeout_seconds`` (which the manager applies afterwards, not at
    launch).
    """
    defaults: dict[str, Any] = {
        "headless": False,
        "user_agent": None,
        "viewport_width": 1920,
        "viewport_height": 1080,
        "proxy": None,
        "browser_args": None,
        "timezone_id": None,
        "extra_headers": None,
        "sandbox": None,
    }
    # Compared against the DEFAULT, never tested for truthiness: `sandbox=False`
    # is the one value of that argument a caller would bother to pass, and a
    # truthiness guard dropped exactly it while reporting the resolved `True`
    # nobody asked for. An empty list or dict is "passed nothing" and is the one
    # falsy shape that still reads as unset.
    return sorted(
        name
        for name, value in passed.items()
        if value != defaults.get(name, object()) and value not in ([], {})
    )


def _resolved_sandbox(sandbox: Any | None) -> bool:
    """The caller's ``sandbox`` as the bool the launch needs.

    Unset means "decide for me", and the decision is the one Chrome forces:
    running as root or inside a container, the sandbox cannot be had. Everything
    else is a caller who said something — including the strings an MCP client
    sends for a boolean — and is read literally. Extracted from ``spawn_browser``
    only because the body is at its statement cap; the ladder is unchanged.
    """
    if sandbox is None:
        return not (is_running_as_root() or is_running_in_container())
    if isinstance(sandbox, str):
        return sandbox.lower() in ("true", "1", "yes", "on", "enabled")
    return bool(sandbox)


async def _adopted_instance_record(
    instance_id: str, block_resources: list[str] | None
) -> dict[str, Any]:
    """``spawn_browser``'s answer for a browser it re-attached to (F-888).

    The SAME five keys a spawn returns, because from the caller's side nothing
    else is different: they asked for a browser on that profile and they have
    one. What tells them it was not launched now is
    ``spawn_diagnostics["reattached"]``, set at the adoption site.

    Interception is set up here for the same reason the spawn path does it: an
    adopted tab has none of this backend's handlers on it, so a caller passing
    ``block_resources`` to a spawn that adopted would otherwise be silently
    ignored. The tab it is set up on is ``live_tab``'s, not the tracked one
    (F-963): a caller may have closed that tab since, and a CDP socket on a
    gone target id is answered HTTP 500 — which failed the whole spawn on a
    session that was running fine.
    """
    data = await rt.browser_manager.get_instance(instance_id)
    if not data:
        raise ToolError(
            f"Re-attached instance {instance_id} vanished before it could be reported"
        )
    instance = data["instance"]
    tab = await rt.browser_manager.live_tab(instance_id)
    if tab:
        await rt.network_interceptor.setup_interception(
            tab, instance_id, block_resources
        )
    return {
        "instance_id": instance_id,
        "state": instance.state,
        "headless": instance.headless,
        "viewport": instance.viewport,
        "spawn_diagnostics": await rt.browser_manager.get_spawn_diagnostics(instance_id)
        or {},
    }


async def _live_instance_record(inst: "BrowserInstance") -> dict[str, Any]:
    """One active instance as it IS: the LIVE url and title of its active tab.

    The bound is ONE CDP budget per entry, and it sits on the one call that
    reaches Chrome: ``tab_identity.refreshed``'s ``Target.getTargets`` round
    trip. The two manager lookups in front of it are lock-guarded dict reads
    (``get_active_tab`` is ``get_tab`` under another name; both resolve through
    ``get_instance``), so wrapping them would have claimed a CDP bound over
    something that never speaks CDP and would have charged the entry three
    budgets for one round trip.

    Degraded per entry (F-874). One browser whose devtools websocket has stopped
    answering must cost its OWN row and nothing else — it may not hang the
    listing, and it may not fall back to a cached value under a name that claims
    to be current, which is the defect this whole record exists to close.
    """
    try:
        tab = await rt.browser_manager.get_active_tab(inst.instance_id)
        if tab is None:
            raise ToolError(f"Instance {inst.instance_id} has no active tab.")
        browser = await rt.browser_manager.get_browser(inst.instance_id)
        view = await rt._with_cdp_timeout(
            tab_identity.refreshed(browser, tab), instance_id=inst.instance_id
        )
    except Exception as exc:
        # The caller sees this in `detail_error`; the durable log is what makes a
        # real bug INSIDE tab_identity visible rather than a quiet partial row.
        # Shape only in the message — a url can carry a session token in its
        # query string and this line reaches the log and a Sentry breadcrumb —
        # while `error=` forwards the traceback as `exc_info` (F-869).
        rt.debug_logger.log_warning(
            "browser_management",
            "list_instances",
            f"Live tab read failed for instance {inst.instance_id} "
            f"({type(exc).__name__}); this entry is reported partial.",
            error=exc,
        )
        return {
            "instance_id": inst.instance_id,
            "state": inst.state,
            "source": "active",
            "partial": True,
            "detail_error": f"Could not read the active tab: {type(exc).__name__}: {exc}",
            "last_navigated_url": inst.last_navigated_url,
            "last_navigated_title": inst.last_navigated_title,
        }
    return {
        "instance_id": inst.instance_id,
        "state": inst.state,
        "current_url": view["url"],
        "title": view["title"],
        "source": "active",
        "partial": False,
    }


async def list_instances() -> list[dict[str, Any]]:
    """
    List all active browser instances.

    Returns:
        List[Dict[str, Any]]: One record per instance. An ``active`` record carries the
        LIVE ``current_url``/``title`` of the active tab (as ``get_active_tab`` answers)
        and ``partial: False``; on a failed read it carries ``partial: True``,
        ``detail_error`` and the last navigation's ``last_navigated_url``/
        ``last_navigated_title`` instead. A ``stored`` record has no live browser, so
        it only carries ``last_navigated_*``. A clone failing its health probe also
        carries ``unresponsive_since`` (ISO-8601 UTC) and ``failed_rounds``.
    """
    memory_instances = await rt.browser_manager.list_instances()
    storage_instances = rt.in_memory_storage.list_instances()
    # Concurrently: each entry is bounded by ONE CDP budget, for its own
    # Target.getTargets round trip, so N wedged instances served serially would
    # make the caller wait N budgets for one answer.
    result = list(
        await asyncio.gather(*(_live_instance_record(i) for i in memory_instances))
    )
    incidents = rt.browser_health.open_incidents()  # T-11617
    result = [{**r, **incidents.get(r["instance_id"], {})} for r in result]
    memory_ids = {inst.instance_id for inst in memory_instances}
    for instance_id, inst_data in storage_instances.get("instances", {}).items():
        if instance_id not in memory_ids:
            result.append(
                {
                    "instance_id": inst_data["instance_id"],
                    "state": inst_data["state"] + " (stored)",
                    "last_navigated_url": inst_data.get("last_navigated_url"),
                    "last_navigated_title": inst_data.get("last_navigated_title"),
                    "source": "stored",
                }
            )
    return result


async def close_instance(
    instance_id: str, session: str | None = None
) -> dict[str, bool | str | None]:
    """
    Close a browser instance.

    Args:
        instance_id (str): Browser instance ID.
        session (Optional[str]): Leave UNSET for every instance you spawned
            yourself. It is required ONLY to close the browser of the shared
            ``default`` or ``fleet`` session, which other chats depend on, and
            must then be exactly that session's name: without it the close is
            REFUSED and the browser is left untouched. For any other instance it
            is ignored.

    Returns:
        Dict[str, Union[bool, str, None]]: ``closed`` is the old boolean — True
        when the instance was closed. ``seed_refreshed`` reports what closing
        the `default` session did to the SEED every later session is copied
        from: True refreshed it, False refused (and ``seed_error`` then carries
        the refusal in ``clone_storage``'s own words), and None means no
        refresh was due because this was not the `default` session. The refusal
        used to go into a dict this tool discarded, which is how F-910 hid a
        seed that had silently stopped moving.
    """
    # No instance lookup here: it discards a dead browser (F-966). A browser an
    # earlier call already discarded has its selection kept for this close (F-1022).
    spawn_diagnostics = await rt.browser_manager.get_spawn_diagnostics(instance_id)
    diagnostics = spawn_diagnostics if isinstance(spawn_diagnostics, dict) else {}
    live = diagnostics.get("profile_selection") or {}
    # F-888 reuses ids, so a discard record can be stale: live wins, either guards.
    stale = tool_errors.exited_selection(instance_id)
    for selection in (live, stale or {}):
        rt.shared_session.require_shared_session_named(instance_id, selection, session)
    discarded = None if live else stale
    profile_selection = live or discarded or {}
    should_refresh_snapshot = (
        profile_selection.get("profile_role") == rt.profile_seed.DEFAULT_SESSION
    )

    success = await rt.browser_manager.close_instance(instance_id)
    # F-910: `seed_refreshed` is tri-state and every value is a statement — the
    # None is "not asked", on `profile_seed.seed_changed_since`'s precedent, so
    # "nothing to report" cannot read as "nothing reported". `seed_error` IS
    # conditional, and deliberately: it is present exactly when there is a
    # refusal to quote, which is a fact about that refusal and not a third
    # value of `seed_refreshed`.
    answer: dict[str, bool | str | None] = {"closed": success, "seed_refreshed": None}
    if success:
        await rt.network_interceptor.clear_instance_data(instance_id)
        rt.dynamic_hook_system.remove_instance(instance_id)
        rt.captcha_clicker.monitor.cleanup(instance_id)
        # Instance is gone — lift sweep protection for its disposable clone so the
        # storage cap can reclaim it later if the on-close delete was deferred. A
        # discard released it already, and the directory may belong to a NEW spawn.
        if discarded is None:
            clone_protection.release_selection(profile_selection)
            tool_errors.claim_exited(instance_id)  # drop a stale record of this id
        # Never refresh the seed from a `default` browser KNOWN to have crashed
        # (discarded earlier, or dead when this close claimed it): its profile may
        # be torn and the good seed must stay. Same answer either way.
        crashed = tool_errors.take_dead_on_close(instance_id) or discarded is not None
        if should_refresh_snapshot and crashed:
            answer["seed_refreshed"] = False
            answer["seed_error"] = "default-crashed"
        elif should_refresh_snapshot:
            refresh = await asyncio.to_thread(
                rt.clone_storage._refresh_master_snapshot_if_safe,
                "after-default-close",
            )
            refreshed = refresh.get("seed_refreshed") is True
            answer["seed_refreshed"] = refreshed
            if not refreshed:
                # The words are `_refresh_master_snapshot_if_safe`'s, never a
                # second phrasing here; a refusal it left unexplained is itself
                # reportable rather than silently absent.
                answer["seed_error"] = str(refresh.get("seed_error") or "unreported")
    return answer


async def get_instance_state(instance_id: str) -> dict[str, Any] | None:
    """
    Get detailed state of a browser instance.

    Args:
        instance_id (str): Browser instance ID.

    Returns:
        Optional[Dict[str, Any]]: Full page state, or a partial record
        (``partial: True``) with ``detail_error`` if collection times out or fails.
    """
    timeout_seconds = get_settings().browser_state_timeout_seconds
    tab = await rt.tab_binding.tab_for_caller(rt.browser_manager, instance_id)
    try:
        # F-164 non-CDP: bounds a multi-step page-state aggregation with its own
        # browser_state_timeout_seconds budget; the except paths below return an
        # honest partial record (F-746), not the generic CDP-timeout error that
        # _with_cdp_timeout raises — so this is deliberately not that wrapper.
        async with asyncio.timeout(timeout_seconds):
            state = await rt.browser_manager.get_page_state(instance_id, tab)
    except TimeoutError:
        return await _partial_state(
            instance_id,
            f"Timed out after {timeout_seconds:g}s while collecting full page state.",
        )
    except Exception as exc:
        return await _partial_state(
            instance_id,
            f"Failed to collect full page state: {type(exc).__name__}: {exc}",
        )
    if state:
        result = state.dict()
        result["partial"] = False
        return result
    return None


async def _partial_state(instance_id: str, detail_error: str) -> dict[str, Any]:
    """``get_instance_state``'s honest partial record (F-746), one shape for
    both of its failures."""
    for instance in await rt.browser_manager.list_instances():
        if instance.instance_id == instance_id:
            return {
                "instance_id": instance.instance_id,
                "state": instance.state,
                "last_navigated_url": instance.last_navigated_url,
                "last_navigated_title": instance.last_navigated_title,
                "source": "active",
                "partial": True,
                "detail_error": detail_error,
            }
    return {
        "instance_id": instance_id,
        "state": "unknown",
        "partial": True,
        "detail_error": detail_error,
    }


async def navigate(
    instance_id: str,
    url: str,
    wait_until: str = "load",
    timeout: int = 30000,
    referrer: str | None = None,
) -> dict[str, Any]:
    """
    Navigate to a URL.

    Args:
        instance_id (str): Browser instance ID.
        url (str): URL to navigate to (a file: URL is refused while a login vault exists).
        wait_until (str): Wait condition - 'load', 'domcontentloaded', or 'networkidle'.
        timeout (int): Navigation timeout in ms (default 30000, max 60000). Most pages load in under 10s — only increase if you have evidence the page is slow. Values above 60000 are capped.
        referrer (Optional[str]): Referrer URL, sent exactly as given with this navigation only. It does not touch the tab's extra headers and is not remembered for later navigations.

    Returns:
        Dict[str, Any]: Navigation result with final URL and title.

    Raises:
        ToolError: the navigation failed at the browser — Chrome committed an
            error page (unresolvable host, refused connection, TLS failure).
            An HTTP error status (404/500) is a loaded page, not a failure.
    """
    timeout = rt._clamp_timeout(timeout, default=30_000)
    outer_timeout = max(timeout / 1000 + 5, rt.CDP_OPERATION_TIMEOUT)
    result = await rt._with_cdp_timeout(
        rt.tab_binding.navigate_callers_tab(
            rt.browser_manager,
            instance_id=instance_id,
            url=url,
            wait_until=wait_until,
            timeout=timeout,
            referrer=referrer,
        ),
        timeout=outer_timeout,
        instance_id=instance_id,
    )
    # Bookkeeping completed above, so raising here cannot leave the tab or the
    # state table behind (F-802).
    return await _require_landing_ok(result, url, rt.CDP_OPERATION_TIMEOUT)


async def go_back(instance_id: str) -> bool:
    """
    Navigate back in history. Refused while a vault `login` runs in this browser.

    Args:
        instance_id (str): Browser instance ID.

    Returns:
        bool: True. Landing on a Chrome error page raises instead (F-833).
    """
    tab = await _require_tab(rt.browser_manager, instance_id)
    await rt._with_cdp_timeout(tab.back(), instance_id=instance_id)
    return await _require_landing_ok(tab, "the previous page", rt.CDP_OPERATION_TIMEOUT)


async def go_forward(instance_id: str) -> bool:
    """
    Navigate forward in history. Refused while a vault `login` runs in this browser.

    Args:
        instance_id (str): Browser instance ID.

    Returns:
        bool: True. Landing on a Chrome error page raises instead (F-833).
    """
    tab = await _require_tab(rt.browser_manager, instance_id)
    await rt._with_cdp_timeout(tab.forward(), instance_id=instance_id)
    return await _require_landing_ok(tab, "the next page", rt.CDP_OPERATION_TIMEOUT)


async def reload_page(instance_id: str, ignore_cache: bool = False) -> bool:
    """
    Reload the current page.

    Args:
        instance_id (str): Browser instance ID.
        ignore_cache (bool): Whether to ignore cache when reloading.

    Returns:
        bool: True. Landing on a Chrome error page raises instead (F-833).
    """
    tab = await _require_tab(rt.browser_manager, instance_id)
    await rt._with_cdp_timeout(tab.reload(), instance_id=instance_id)
    return await _require_landing_ok(tab, "the reloaded page", rt.CDP_OPERATION_TIMEOUT)


#: Surface order, which is the order ``server.py``'s binding loop registers them
#: in and therefore the order they appear in ``SECTION_TOOLS["browser-management"]``.
TOOLS = (
    spawn_browser,
    list_instances,
    close_instance,
    get_instance_state,
    navigate,
    go_back,
    go_forward,
    reload_page,
)
