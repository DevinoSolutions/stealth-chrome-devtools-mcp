"""Robust process and temp-profile cleanup for browser instances."""

import atexit
import math
import signal
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import Any

import psutil

from stealth_chrome_devtools_mcp.embedded import (
    browser_cmdline,
    browser_pid_registry,
    browser_reattach,
    clone_trash,
    login_seal,
    pid_alive,
    reap_guard,
    serve_startup,
    singleton,
)
from stealth_chrome_devtools_mcp.embedded.browser_pid_registry import Entries
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.singleton import STATE_DIR
from stealth_chrome_devtools_mcp.settings import get_settings

#: How far a start time read back out of ``browser_pid_registry``'s file may be
#: from the live process's and still be the same process. Not exact equality: the
#: record is written by one backend and read by another, possibly a version apart.
#: ``desktop_launch.PID_IDENTITY_TOLERANCE`` is the other tolerance in the tree
#: (0.5 s, between two readings taken in one run); they have not been unified.
RECORDED_START_TOLERANCE_SECONDS = 1.0

# What ``signal.signal`` returns: the disposition it displaced (a handler, or
# one of the SIG_DFL / SIG_IGN ints, or None for one it cannot describe).
SignalDisposition = Callable[[int, FrameType | None], object] | int | None


class ProcessCleanup:
    """Manage tracked browser process cleanup and orphan profile recovery."""

    PROFILE_SWEEP_PREFIX = "uc_"
    _MAX_CLEANUP_RETRIES = 5

    def __init__(self):
        """Initialize process cleanup state (side-effect-free)."""
        self.pid_file = STATE_DIR / browser_pid_registry.RECORD_NAME
        self.tracked_pids: set[int] = set()
        self.browser_processes: dict[str, dict[str, Any]] = {}
        self.orphan_profile_max_age_seconds = (
            get_settings().browser_orphan_profile_max_age
        )
        self._init_time = time.time()
        self._previous_signal_handlers: dict[int, SignalDisposition] = {}
        self._shutdown_in_progress = False

    def activate(self) -> None:
        """Arm the cleanup handlers now; reap orphans OFF the first-serve path.

        The handlers must be installed synchronously — one armed after the first
        browser exists was not there when it counted. The reap must not be: it
        ran inside the lifespan the first ``initialize`` awaits, and at ~90s
        under load (F-856) that made a freshly cold-started backend unreachable
        for longer than the healing proxy's readiness budget. ``serve_startup``
        is its one new home and carries the safety argument for concurrency.
        """
        if get_settings().no_auto_recovery:
            return
        self._setup_cleanup_handlers()
        serve_startup.after_serving(self._recover_orphaned_processes, name="orphans")

    def recover_orphans(self, force: bool = False) -> None:
        """Public seam for CLI kill-orphans.

        ``force`` reaps every recorded browser whoever owns it — the operator
        override behind ``kill-orphans --force``, which has always meant "yes,
        including a live backend's". Startup recovery never passes it; sparing
        live owners there is the F-808 fix.
        """
        self._recover_orphaned_processes(force=force)

    @staticmethod
    def _normalize_path(path: str | None) -> str | None:
        """Normalize a filesystem path for safe comparison (registry leaf)."""
        return browser_pid_registry.normalize_path(path)

    @staticmethod
    def _is_browser_process_name(process_name: str) -> bool:
        """Whether a process name belongs to a Chromium-family browser."""
        normalized_name = (process_name or "").lower()
        return any(
            marker in normalized_name
            for marker in ("chrome", "chromium", "msedge", "edge", "brave")
        )

    @classmethod
    def _extract_profile_dir_from_cmdline(
        cls,
        cmdline: list[str],
    ) -> str | None:
        """The normalized ``--user-data-dir`` this command line names, or None."""
        for index, arg in enumerate(cmdline):
            if arg.startswith("--user-data-dir="):
                return cls._normalize_path(arg.split("=", 1)[1])
            if arg == "--user-data-dir" and index + 1 < len(cmdline):
                return cls._normalize_path(cmdline[index + 1])
        return None

    def _setup_cleanup_handlers(self):
        """Register cleanup hooks for interpreter exit and termination signals.

        ``signal.signal`` returns the disposition it displaces; recording it is
        what lets ``_signal_handler`` hand the signal back (F-809) — under HTTP,
        uvicorn's ``handle_exit``, installed first and so REPLACED by ours. A
        re-install is skipped (runpy double-loads the module): it would record
        OUR handler as ``previous``, one delegating to itself. SIGBREAK
        (Windows-only, hence ``getattr``) is IGNORED, never handled (F-839): no
        product path sends it — stop/restart/evict all use TerminateProcess,
        which runs no handler — so obeying one serves only a console killer.
        """
        atexit.register(self._cleanup_all_tracked)

        for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is None or signum in self._previous_signal_handlers:
                continue
            handler = signal.SIG_IGN if name == "SIGBREAK" else self._signal_handler
            self._previous_signal_handlers[signum] = signal.signal(signum, handler)

    def _signal_handler(self, signum, frame):
        """Clean up tracked browsers, then hand the signal back (F-809)."""
        debug_logger.log_info(
            "process_cleanup",
            "signal_handler",
            f"Received signal {signum}, initiating cleanup...",
        )
        previous = self._previous_signal_handlers.get(signum)
        # SIG_DFL / SIG_IGN are ints and nothing recorded is None — neither is a
        # loop to hand back to. ``default_int_handler`` is excluded deliberately:
        # under standalone stdio it IS SIGINT's prior disposition, and delegating
        # would swap today's clean exit 0 for a KeyboardInterrupt unwind.
        default_int = signal.default_int_handler
        if previous is None or isinstance(previous, int) or previous is default_int:
            self._run_shutdown_cleanup()  # verbatim 1.x standalone behaviour
            sys.exit(0)
        # Delegate FIRST (a cheap flag set — a slow or failing cleanup must not
        # strand the server), then RETURN into the interrupted frame so the
        # server's own graceful path unwinds the loop, instead of ``sys.exit``
        # tearing it down from inside ``select()``.
        previous(signum, frame)
        self._run_shutdown_cleanup()

    def _run_shutdown_cleanup(self) -> None:
        """Run the tracked-browser cleanup at most once per shutdown (a second
        SIGTERM must not re-enter it mid-``rmtree``)."""
        if self._shutdown_in_progress:
            return
        self._shutdown_in_progress = True
        try:
            self._cleanup_all_tracked()
        except Exception as error:
            debug_logger.log_error("process_cleanup", "shutdown_cleanup", error)

    def _load_tracked_pids(self) -> dict[str, dict[str, Any]]:
        """Every browser recorded in the shared PID file, ours and other
        backends' alike, keyed by instance id."""
        return browser_pid_registry.read_entries(self.pid_file)

    def _save_tracked_pids(self):
        """Persist this process's tracked browsers, merging into whatever the
        other backends on this machine have recorded.

        Only the entries being written are replaced; entries this process has
        stopped tracking are dropped by name in :meth:`untrack_browser_process`,
        never by omission here. Each one is stamped with this process's identity
        on the way out — at write time, so the owner has one source and cannot
        drift from the process actually holding the browser.
        """
        owner_pid, owner_create_time = browser_pid_registry.owner_identity()
        mine = {
            instance_id: browser_pid_registry.with_owner(
                metadata, owner_pid, owner_create_time
            )
            for instance_id, metadata in self.browser_processes.items()
        }
        self._rewrite_record("save_pids", lambda recorded: {**recorded, **mine})

    def _drop_recorded(self, instance_ids: set[str]) -> None:
        """Remove the named entries from the shared PID file, keeping the rest.

        The rest is the other backends' tracking, which is why this takes ids
        rather than deleting the file: an unlink here reads as "nothing is
        running anywhere" to the next backend that starts.
        """
        if not instance_ids:
            return
        self._rewrite_record(
            "drop_pids",
            lambda recorded: {
                instance_id: metadata
                for instance_id, metadata in recorded.items()
                if instance_id not in instance_ids
            },
        )

    def _rewrite_record(
        self, action: str, mutate: Callable[[Entries], Entries]
    ) -> None:
        """Apply *mutate* to the shared PID file, degrading to a logged skip.

        The one place a record write is attempted, so the two callers cannot
        drift on how a failure is handled. Skipping is safe: the next write
        repairs the entry, and the leaf leaves the record untouched on failure.
        """
        try:
            browser_pid_registry.update_entries(self.pid_file, mutate)
        except Exception as error:
            debug_logger.log_warning(
                "process_cleanup",
                action,
                f"Failed to update PID file: {error}",
            )

    def _get_active_browser_profile_dirs(self) -> set[str]:
        """The normalized profile directories currently-running browsers use."""
        active_profile_dirs: set[str] = set()
        # Enumerate only the cheap `name` field for every process; reading
        # `cmdline` for the whole process table is the dominant cost on Windows
        # (one PEB read per process). Pull cmdline lazily for the handful of
        # browser-named processes only.
        for process, process_name in browser_cmdline.named_processes():
            try:
                if not self._is_browser_process_name(process_name):
                    continue
                cmdline = process.cmdline() or []
                profile_dir = self._extract_profile_dir_from_cmdline(cmdline)
                if profile_dir:
                    active_profile_dirs.add(profile_dir)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            except Exception as error:
                debug_logger.log_warning(
                    "process_cleanup",
                    "active_profiles",
                    f"Failed inspecting process "
                    f"{getattr(process, 'pid', 'unknown')}: {error}",
                )
        return active_profile_dirs

    def _get_browser_pids_for_profile(self, user_data_dir: str | None) -> set[int]:
        """Every live browser pid currently using *user_data_dir*."""
        normalized_profile_dir = self._normalize_path(user_data_dir)
        if normalized_profile_dir is None:
            return set()

        matching_pids: set[int] = set()
        # See _get_active_browser_profile_dirs: enumerate cheap `name` only and
        # read the expensive `cmdline` lazily for browser processes.
        for process, process_name in browser_cmdline.named_processes():
            try:
                if not self._is_browser_process_name(process_name):
                    continue
                cmdline = process.cmdline() or []
                profile_dir = self._extract_profile_dir_from_cmdline(cmdline)
                if profile_dir == normalized_profile_dir:
                    matching_pids.add(process.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            except Exception as error:
                debug_logger.log_warning(
                    "process_cleanup",
                    "profile_pids",
                    f"Failed inspecting process "
                    f"{getattr(process, 'pid', 'unknown')}: {error}",
                )

        return matching_pids

    @staticmethod
    def _fallback_pid_identity_ok(
        fallback_pid: int, stored_create_time: float | None
    ) -> bool:
        """Check whether *fallback_pid* still belongs to the process we recorded.

        Returns True when ``stored_create_time`` is None (best-effort parity) or
        the live process's create_time is STRICTLY within
        :data:`RECORDED_START_TOLERANCE_SECONDS` of the stored value. Returns False
        when the process is gone, inaccessible, or the create_time diverges
        (recycled PID).
        """
        # ``same_process`` is inclusive and this check never was: a start time
        # exactly one tolerance away is a different process. The largest float
        # below the tolerance is the strict bound, stated rather than moved.
        return pid_alive.same_process(
            fallback_pid,
            stored_create_time,
            tolerance=math.nextafter(RECORDED_START_TOLERANCE_SECONDS, 0.0),
            unknown=False,
        )

    def _owner_backend_alive(
        self, owner_pid: int, owner_create_time: float | None
    ) -> bool:
        """True when *owner_pid* is a live backend of ours AND is still the same
        process that recorded the entry. Passed to the registry leaf, which owns
        the record's schema and imports neither psutil nor ``singleton``.

        Composed from the two predicates that already exist rather than a third:
        ``_is_our_backend`` is what eviction trusts to never touch the wrong
        process (it excludes the stdio proxy), and
        :meth:`_fallback_pid_identity_ok` is this module's create_time tolerance
        for a recycled pid — a second tolerance constant here would be two
        answers to one question. Neither half suffices alone: identity would
        spare a pid recycled onto an unrelated backend, the tolerance one
        recycled onto any process at all.
        """
        return singleton._is_our_backend(owner_pid) and self._fallback_pid_identity_ok(
            owner_pid, owner_create_time
        )

    def _skip_note(self, action: str, subject: str, instance_id: str, why: str) -> None:
        """One INFO line for a pid the reap declined to use, and why."""
        debug_logger.log_info(
            "process_cleanup", action, f"Skipping {subject} for {instance_id}: {why}"
        )

    def _kill_processes_for_metadata(  # noqa: C901,PLR0912  plan_M11a
        self,
        instance_id: str,
        metadata: dict[str, Any],
        recovery: bool = False,
        protected_pids: frozenset[int] = frozenset(),
    ) -> bool:
        """Kill every browser process associated with *metadata*.

        ``recovery`` is startup orphan recovery: only processes that PRE-DATE
        this server session are killed, because anything created after
        ``self._init_time`` belongs to the current run. True when all of them
        were killed or were already absent.

        *protected_pids* is every pid the caller has already decided to SPARE,
        and it exists because the two halves are matched differently: the kill
        set is built by scanning the ``user_data_dir`` while the spare is
        matched by ``instance_id``, so on a SHARED profile one stale entry's
        reap reached a browser another entry had just protected (F-917).
        """
        # The DIRECTORY scan is for DISPOSABLE profiles only (F-922, owner
        # ruling): a clone directory is ours by construction — a human never
        # opens one by hand — while a NAMED profile is exactly what a human DOES
        # open, and since F-888 a browser on one outlives its backend. There we
        # may end only what the RECORD names. Same predicate F-888 and the
        # delete guard ask, read the other way round.
        pids_to_kill: set[int] = (
            set()
            if browser_pid_registry.on_persistent_profile(metadata)
            else self._get_browser_pids_for_profile(metadata.get("user_data_dir"))
        )
        fallback_pid = metadata.get("pid")
        stored_create_time = metadata.get("create_time")
        subject = f"fallback PID {fallback_pid}"
        recycled = "create_time mismatch (recycled PID)"
        late = "started after server init"

        if recovery:
            # Safety net: never kill processes that started after this server
            # session began — they belong to the current run, not a previous one.
            safe_pids: set[int] = set()
            for pid in pids_to_kill:
                pid_create_time = pid_alive.create_time(pid)
                if pid_create_time is None:
                    continue  # gone or inaccessible — skip conservatively
                if pid_create_time < self._init_time:
                    safe_pids.add(pid)
                else:
                    self._skip_note("recovery", f"PID {pid}", instance_id, late)
            pids_to_kill = safe_pids

            if not pids_to_kill and isinstance(fallback_pid, int):
                # Use the stored PID only if it predates this session and
                # the identity check passes (shared predicate).
                if self._fallback_pid_identity_ok(fallback_pid, stored_create_time):
                    started = pid_alive.create_time(fallback_pid)
                    if started is not None and started < self._init_time:
                        pids_to_kill = {fallback_pid}
                    elif started is not None:
                        self._skip_note("recovery", subject, instance_id, late)
                    # else: gone or inaccessible since the identity check
                else:
                    self._skip_note("recovery", subject, instance_id, recycled)
        elif not pids_to_kill and isinstance(fallback_pid, int):
            if self._fallback_pid_identity_ok(fallback_pid, stored_create_time):
                pids_to_kill = {fallback_pid}
            else:
                self._skip_note("kill_browser_process", subject, instance_id, recycled)

        # THE one place the set is finally spent, so the subtraction happens
        # once here rather than at each of the three ways a pid gets into it.
        pids_to_kill = set(pids_to_kill) - protected_pids

        if not pids_to_kill:
            return True

        success = True
        for pid in sorted(pids_to_kill):
            if not self._kill_process_by_pid(pid, instance_id):
                success = False
        return success

    def _browsers_unreadable(self, profile: Path) -> bool:
        """An unreadable browser process leaves any holder unruled out (T-5968),
        unless a second read shows it gone or on another profile (T-24672)."""
        return bool(
            browser_cmdline.unreadable_browsers(self._is_browser_process_name, profile)
        )

    def _profile_claimed_by_live_instance(self, normalized: str, skip_id: str) -> bool:
        """True when a tracked instance OTHER than *skip_id* holds *normalized*
        with a live pid.

        A deferred delete is decided at defer time and fired much later; in
        between, a concurrent spawn can become the live owner of that very
        directory (F-834 — concurrent spawns used to share one retry clone dir,
        and the loser's cleanup deleted the winner's live profile seconds after
        the tool reported it ready). Asking again HERE, at fire time, is what
        makes the answer current.
        """
        return any(
            other_id != skip_id
            and self._normalize_path(other.get("user_data_dir")) == normalized
            and isinstance(other.get("pid"), int)
            and pid_alive.listed(other["pid"])
            for other_id, other in list(self.browser_processes.items())
        )

    def _cleanup_profile_dir(  # noqa: PLR0911  plan_M11a
        self,
        profile_dir: str,
        instance_id: str,
        active_profile_dirs: set[str] | None = None,
    ) -> bool:
        """Remove a browser temp profile directory when it is safe to do so.

        Returns True if the directory was removed or was already absent.
        ``active_profile_dirs`` is an optional pre-computed live-profile set;
        pass it only when it was measured just now (see the F-834 note on
        ``cleanup_deferred_profiles``).
        """
        normalized_profile_dir = self._normalize_path(profile_dir)
        if normalized_profile_dir is None:
            return False

        path = Path(profile_dir)
        if not path.exists() or clone_trash.protected(path):
            return True  # gone, or not a disposable clone: nothing to delete

        if self._profile_claimed_by_live_instance(normalized_profile_dir, instance_id):
            debug_logger.log_info(
                "process_cleanup",
                "cleanup_profile",
                f"Skipping profile a live instance owns ({instance_id}): {profile_dir}",
            )
            return False

        last = self._MAX_CLEANUP_RETRIES - 1
        # ONE pause and one line per pid for the whole retry loop (T-24672)
        with browser_cmdline.sweep():
            for attempt in range(self._MAX_CLEANUP_RETRIES):
                current_active_profiles = (
                    active_profile_dirs
                    if active_profile_dirs is not None and attempt == 0
                    else self._get_active_browser_profile_dirs()
                )
                if normalized_profile_dir in current_active_profiles:
                    if attempt == last:
                        debug_logger.log_info(
                            "process_cleanup",
                            "cleanup_profile",
                            f"Skipping active profile directory for "
                            f"{instance_id}: {profile_dir}",
                        )
                        return False
                    time.sleep(0.15)
                    continue
                if clone_trash.discard(path, held=self._browsers_unreadable):
                    debug_logger.log_info(
                        "process_cleanup",
                        "cleanup_profile",
                        f"Removed temp profile for {instance_id}: {profile_dir}",
                    )
                    return True
                if attempt == last:
                    debug_logger.log_warning(
                        "process_cleanup",
                        "cleanup_profile",
                        f"Failed to remove temp profile for {instance_id}: "
                        f"{profile_dir}",
                    )
                    return False
                time.sleep(0.15)
            return False

    def _cleanup_profile_for_metadata(
        self,
        instance_id: str,
        metadata: dict[str, Any],
        active_profile_dirs: set[str] | None = None,
    ) -> bool:
        """Remove the auto-generated profile directory *metadata* describes.

        Returns True if cleanup succeeded or nothing needed to be removed.
        """
        if browser_pid_registry.on_persistent_profile(metadata):
            return False

        profile_dir = metadata.get("user_data_dir")
        if not profile_dir:
            return False

        return self._cleanup_profile_dir(profile_dir, instance_id, active_profile_dirs)

    @staticmethod
    def _should_untrack_after_cleanup(metadata: dict[str, Any], cleaned: bool) -> bool:
        """Decide whether a tracked entry can be dropped after a cleanup attempt.

        Auto-clones stay tracked until their directory is actually removed, so a
        Windows-locked delete is retried later by ``cleanup_deferred_profiles``
        and startup recovery.  Named/master profiles (custom dir, not an
        auto-clone) are never deleted, so they are dropped immediately.
        """
        if cleaned:
            return True
        if not metadata.get("user_data_dir"):
            return True
        return browser_pid_registry.on_persistent_profile(metadata)

    def _sweep_orphaned_temp_profiles(self) -> int:
        """Sweep stale nodriver temp profiles from the system temp dir on startup.

        Returns how many stale temp profile directories were removed.
        """
        if self.orphan_profile_max_age_seconds == 0:
            return 0

        temp_root = Path(tempfile.gettempdir())
        if not temp_root.exists():
            return 0

        active_profile_dirs = self._get_active_browser_profile_dirs()
        removed_count = 0
        now = time.time()

        try:
            candidates = list(temp_root.glob(f"{self.PROFILE_SWEEP_PREFIX}*"))
        except Exception as error:
            debug_logger.log_warning(
                "process_cleanup",
                "sweep_profiles",
                f"Failed to enumerate temp profiles: {error}",
            )
            return 0

        with browser_cmdline.sweep():  # one pause and one line per pid
            for candidate in candidates:
                try:
                    if not candidate.is_dir():
                        continue
                    normalized_candidate = self._normalize_path(str(candidate))
                    if normalized_candidate in active_profile_dirs:
                        continue
                    age_seconds = now - candidate.stat().st_mtime
                    if age_seconds < self.orphan_profile_max_age_seconds:
                        continue
                    if self._cleanup_profile_dir(
                        str(candidate),
                        "startup-sweep",
                        active_profile_dirs=active_profile_dirs,
                    ):
                        removed_count += 1
                except FileNotFoundError:
                    continue
                except Exception as error:
                    debug_logger.log_warning(
                        "process_cleanup",
                        "sweep_profiles",
                        f"Failed processing {candidate}: {error}",
                    )

        if removed_count:
            debug_logger.log_info(
                "process_cleanup",
                "sweep_profiles",
                f"Removed {removed_count} stale temp profile directories",
            )

        return removed_count

    def _recover_orphaned_processes(self, force: bool = False):
        """Reap the browsers a previous run left behind, sparing every browser a
        live backend still owns unless *force* says otherwise.

        Recorded ownership is what separates "left behind" from "someone else's,
        right now" — the distinction the old create_time guard could not draw,
        since every already-running backend's browsers predate our import. See
        :mod:`browser_pid_registry` for the record's side of the rule.
        """
        saved_processes = self._load_tracked_pids()
        recovered_count = 0
        reaped: set[str] = set()
        # ONE classification pass, before the loop, so the reaper and the adopter
        # ask the identical question about every entry (the rule and its four
        # conditions are `browser_reattach`'s, F-888). ``force`` skips it: an
        # operator asking IS the authority the rule otherwise supplies, exactly
        # as `backend_eviction` argues for its ungated act.
        # ``.spare``, not ``.adoptable``: an entry the classifier could not reason
        # about at all is spared too, and conflating "do not reap this" with
        # "attach to this" is how such an entry would be handed to the adopter.
        classified = (
            None if force else browser_reattach.adoptable_for(self, saved_processes)
        )
        spare = set() if classified is None else classified.spare
        # The spared entries' PIDS travel with the spare, because the reap below
        # builds its kill set from the entry's DIRECTORY and a shared profile is
        # exactly where a stale entry's reap reached a live one's browser (F-917).
        protected = reap_guard.spared_pids(saved_processes, spare)
        if spare:
            browser_reattach.report(
                "recovery",
                f"Sparing {len(spare)} browser(s) on persistent profiles for "
                f"re-attach; they are left tracked and running",
            )

        with browser_cmdline.sweep():  # one pause and one line per pid
            for instance_id, metadata in saved_processes.items():
                # The ownership check is INSIDE the try because it can raise: it
                # reaches psutil through an injected callable, and a recorded pid
                # psutil rejects outright (a negative one) raises ValueError that
                # neither predicate converts. Escaping would abandon the remaining
                # entries and fail backend STARTUP through activate(); landing in
                # the except leaves the entry un-reaped instead — fail toward a
                # leak, never toward killing what we could not classify.
                try:
                    if not force and not browser_pid_registry.is_reapable(
                        metadata, self._owner_backend_alive
                    ):
                        continue
                    # Left RUNNING and left TRACKED: the record is the only thing
                    # that still names this instance, so dropping it here would
                    # leave a live Chrome nothing on disk can find. The adopter ends
                    # it either way — re-stamping the owner, or reaping and dropping
                    # when its attach fails (F-888).
                    if instance_id in spare:
                        continue
                    # Recorded as reaped BEFORE the attempt, so a failed kill or a
                    # locked profile dir still drops the entry, as the previous
                    # unconditional wipe did. Retries: _sweep_orphaned_temp_profiles
                    # (gettempdir) and clone_storage.run_storage_sweep.
                    reaped.add(instance_id)
                    if browser_reattach.reap_recorded(
                        self, instance_id, metadata, protected
                    ):
                        recovered_count += 1
                except Exception as error:
                    debug_logger.log_warning(
                        "process_cleanup",
                        "recovery",
                        f"Failed recovering {instance_id}: {error}",
                    )

        if recovered_count:
            debug_logger.log_info(
                "process_cleanup",
                "recovery",
                f"Killed {recovered_count} orphaned browser processes",
            )

        self._drop_recorded(reaped)
        self._sweep_orphaned_temp_profiles()

    def track_browser_process(  # noqa: PLR0913  PERMANENT(it writes one recorded field per parameter; see browser_pid_registry.new_entry)
        self,
        instance_id: str,
        browser_process,
        user_data_dir: str | None = None,
        uses_custom_data_dir: bool | None = None,
        auto_clone: bool = False,
        cdp_port: int | None = None,
    ) -> bool:
        """Track a browser process and its profile metadata for future cleanup.

        Also the ONE write an ADOPTION makes (F-888): re-tracking a browser this
        backend just attached to re-stamps the entry's owner through the same
        merge-write every other writer shares, so adoption needs no second
        protocol and no second place that knows the record's schema.

        ``uses_custom_data_dir`` + ``auto_clone`` are what
        ``browser_pid_registry.on_persistent_profile`` reads to decide whether
        the directory outlives its browser; ``cdp_port`` is the DevTools port a
        LATER backend reaches this browser on, None when it could not be read —
        an absence the endpoint ladder answers, never a guess. True on success.
        """
        try:
            if not hasattr(browser_process, "pid") or not browser_process.pid:
                debug_logger.log_warning(
                    "process_cleanup",
                    "track_process",
                    f"Browser process for {instance_id} has no PID",
                )
                return False

            pid = browser_process.pid
            create_time = pid_alive.create_time(pid)
            metadata = browser_pid_registry.new_entry(
                pid,
                create_time=create_time,
                user_data_dir=user_data_dir,
                uses_custom_data_dir=uses_custom_data_dir,
                auto_clone=auto_clone,
                cdp_port=cdp_port,
            )
            self.browser_processes[instance_id] = metadata
            self.tracked_pids.add(pid)
            self._save_tracked_pids()

            debug_logger.log_info(
                "process_cleanup",
                "track_process",
                f"Tracking browser process {pid} for instance {instance_id}",
                metadata,
            )
            return True
        except Exception as error:
            debug_logger.log_error(
                "process_cleanup",
                "track_process",
                error,
            )
            return False

    def untrack_browser_process(self, instance_id: str) -> bool:
        """Stop tracking one browser and persist the updated metadata file."""
        try:
            metadata = self.browser_processes.get(instance_id)
            if metadata is None:
                return False

            pid = metadata.get("pid")
            if isinstance(pid, int):
                self.tracked_pids.discard(pid)
            del self.browser_processes[instance_id]
            self._drop_recorded({instance_id})

            debug_logger.log_info(
                "process_cleanup",
                "untrack_process",
                f"Stopped tracking process {pid} for instance {instance_id}",
            )
            return True
        except Exception as error:
            debug_logger.log_error(
                "process_cleanup",
                "untrack_process",
                error,
            )
            return False

    def kill_browser_process(self, instance_id: str) -> bool:
        """Kill one tracked browser and clean its temp profile when appropriate.

        True when the process was killed or was already gone.
        """
        metadata = self.browser_processes.get(instance_id)
        if metadata is None:
            return False

        success = self._kill_processes_for_metadata(instance_id, metadata)
        if success:
            active_profile_dirs = self._get_active_browser_profile_dirs()
            cleaned = self._cleanup_profile_for_metadata(
                instance_id,
                metadata,
                active_profile_dirs=active_profile_dirs,
            )
            if self._should_untrack_after_cleanup(metadata, cleaned):
                self.untrack_browser_process(instance_id)
            else:
                metadata["pid"] = None
                self.browser_processes[instance_id] = metadata
                self._save_tracked_pids()
        return success

    def browser_gone(self, instance_id: str) -> bool:
        """No record of the browser, or no live pid of it and none on its profile."""
        metadata = self.browser_processes.get(instance_id) or {}
        pid = metadata.get("pid")
        if isinstance(pid, int) and pid_alive.listed(pid):
            return False
        return not self._get_browser_pids_for_profile(metadata.get("user_data_dir"))

    def finalize_browser_process(self, instance_id: str) -> bool:
        """Finalize tracked metadata after a browser was stopped elsewhere.

        Returns True if the tracked process was fully finalized. With no process of
        it left, the login tabs kept sealed in it are dropped (T-25399).
        """
        if not self.browser_gone(instance_id):
            return False
        login_seal.release_instance(instance_id)
        metadata = self.browser_processes.get(instance_id)
        if metadata is None:
            return False

        active_profile_dirs = self._get_active_browser_profile_dirs()
        cleaned = self._cleanup_profile_for_metadata(
            instance_id,
            metadata,
            active_profile_dirs=active_profile_dirs,
        )
        if self._should_untrack_after_cleanup(metadata, cleaned):
            self.untrack_browser_process(instance_id)
            return True

        metadata["pid"] = None
        self.browser_processes[instance_id] = metadata
        self._save_tracked_pids()
        return False

    def cleanup_deferred_profiles(self) -> int:
        """Retry cleanup for tracked temp profiles whose browser is already gone.

        Returns the number of deferred entries fully finalized. Deliberately
        passes NO pre-computed active-profile set: these deletes were deferred
        arbitrarily long ago, so ownership is re-measured per entry at FIRE
        time. A sweep-start snapshot is a defer-time answer (F-834).
        """
        finalized_count = 0

        with browser_cmdline.sweep():
            for instance_id in list(self.browser_processes.keys()):
                metadata = self.browser_processes.get(instance_id)
                if metadata is None:
                    continue

                pid = metadata.get("pid")
                if isinstance(pid, int) and pid_alive.listed(pid):
                    continue

                cleaned = self._cleanup_profile_for_metadata(instance_id, metadata)
                if self._should_untrack_after_cleanup(
                    metadata, cleaned
                ) and self.untrack_browser_process(instance_id):
                    finalized_count += 1

        if finalized_count:
            debug_logger.log_info(
                "process_cleanup",
                "cleanup_deferred_profiles",
                f"Finalized {finalized_count} deferred browser profile "
                f"cleanup entrie(s)",
            )

        return finalized_count

    # The escalation, gentlest first: the psutil method, how long to wait for
    # it, and what a success reads as in the log. ONE table rather than two
    # near-identical blocks — which is what paid for F-917's and F-918's lines
    # in a file at its cap. `process_exit._rung` is the CLOSE path's twin; the
    # two stay apart because a reap has no shutdown in flight to wait for.
    _KILL_RUNGS = (
        ("terminate", 3, "terminated gracefully"),
        ("kill", 2, "force killed"),
    )

    def _kill_process_by_pid(self, pid: int, instance_id: str = "unknown") -> bool:  # noqa: PLR0911  PERMANENT(seven DIFFERENT outcomes — absent, gone, unidentified, refused, a rung worked, none did, and the pass itself failed — and folding any two loses the distinction F-918 exists to draw)
        """Kill *pid* using escalating termination methods.

        True when the process was killed or was already absent. A pid whose
        IDENTITY could not be established is **never** killed and answers False
        — ``reap_guard`` carries that rule and names what it costs (F-918).
        """
        try:
            if not pid_alive.listed(pid):
                debug_logger.log_info(
                    "process_cleanup",
                    "kill_process",
                    f"Process {pid} for {instance_id} already terminated",
                )
                return True

            verdict = reap_guard.killable(
                pid, instance_id, self._is_browser_process_name
            )
            if verdict.gone:
                return True
            if not verdict.may_kill:
                debug_logger.log_warning(
                    "process_cleanup", "kill_process", verdict.refusal or ""
                )
                return False

            for method, patience, outcome in self._KILL_RUNGS:
                try:
                    process = psutil.Process(pid)
                    getattr(process, method)()
                    process.wait(timeout=patience)
                except psutil.NoSuchProcess:
                    return True
                except psutil.TimeoutExpired:
                    continue
                # A rung that cannot RUN is one we escalate past; the loop's
                # own exhaustion below is the failure report.
                except Exception as error:
                    debug_logger.log_warning(
                        "process_cleanup",
                        "kill_process",
                        f"Failed to {method} process {pid} for {instance_id}: {error}",
                    )
                    continue
                debug_logger.log_info(
                    "process_cleanup",
                    "kill_process",
                    f"Process {pid} for {instance_id} {outcome}",
                )
                return True

            debug_logger.log_warning(
                "process_cleanup",
                "kill_process",
                f"Process {pid} for {instance_id} did not die after force kill",
            )
            return False
        except Exception as error:
            debug_logger.log_error("process_cleanup", "kill_process", error)
            return False

    def _cleanup_all_tracked(self):
        """Clean up every tracked browser process and temp profile for this run,
        EXCEPT the ones on a persistent profile.

        A browser on a persistent profile is handed OVER, not killed (F-888) —
        it stays running with its entry intact, its owner pid dies with us, and
        the next backend's ``browser_reattach.run`` picks it up. That is what
        makes ``stop`` and ``restart`` non-destructive for a human login, which
        is the one piece of state reconnecting cannot rebuild. A disposable
        auto-clone is still killed and still deleted; ``kill-orphans --force``
        still takes everything; ``close_instance`` still closes what a client
        asks for. This spare is about SHUTDOWN, never about a close.
        """
        if not self.browser_processes:
            debug_logger.log_info(
                "process_cleanup",
                "cleanup_all",
                "No browser processes to clean up",
            )
            return

        debug_logger.log_info(
            "process_cleanup",
            "cleanup_all",
            f"Cleaning up {len(self.browser_processes)} browser processes...",
        )

        cleaned_count = 0
        handed_over = 0
        for instance_id in list(self.browser_processes.keys()):
            metadata = self.browser_processes.get(instance_id) or {}
            if browser_pid_registry.on_persistent_profile(metadata):
                handed_over += 1
                continue
            if self.kill_browser_process(instance_id) or self.finalize_browser_process(
                instance_id
            ):
                cleaned_count += 1

        if handed_over:
            browser_reattach.report(
                "shutdown",
                f"Left {handed_over} browser(s) on persistent profiles running for "
                f"the next backend to re-attach",
            )

        debug_logger.log_info(
            "process_cleanup",
            "cleanup_all",
            f"Cleaned up {cleaned_count} tracked browser process entries",
        )

        # Whatever survived stays recorded; what was cleaned up already dropped
        # its own entry through untrack. No wipe here, for the same reason there
        # is none in recovery — the file also holds other backends' browsers.
        if self.browser_processes:
            self._save_tracked_pids()


process_cleanup = ProcessCleanup()
