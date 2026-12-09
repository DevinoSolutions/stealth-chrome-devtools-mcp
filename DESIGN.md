# DESIGN — why `stealth-chrome-devtools-mcp` is built this way

Audience: the maintainer and any agent placing a change. This document explains the
**invariants and rationale** behind the architecture — the things a reader must not
break without understanding *why they exist*. It is the *why*; `CLAUDE.md` + `NAVMAP.md` are the
*where* (the navigation map + glossary), `RUNBOOK.md` is the *how to operate*, and
`CONTRIBUTING.md` is the *how to change*. Terms in **bold-italic** like ***backend***
are pinned in the glossary in [`CLAUDE.md`](./CLAUDE.md#glossary); this document uses
them in exactly that sense.

> Context that shapes every decision below: this is a **single-user local tool**
> published on PyPI with **external users** (third-party machines run it and report
> errors), so a change to tool behaviour or defaults is breaking for them.
> Priorities, in order: **maintainability, operability, performance**. Four lenses are binding on every change — **modularity ·
> deduplication · clarity · conventions**. The conventions lens has a sharp edge:
> *a fix that introduces a second way of doing something is a defect.*

---

## 1. Two surfaces, one backend

There are **two front-ends** over a **shared backend process**:

- the **MCP tool surface** — **102 tools** exposed over HTTP (and bridged to stdio),
  defined in `stealth_chrome_devtools_mcp.embedded.server` and registered through
  `stealth_chrome_devtools_mcp.embedded.tool_registry`;
- the **ops CLI** — the `stealth-chrome-devtools` verbs (`status` / `doctor` / `stop`
  / `restart` / `cleanup` / `kill-orphans` / `serve`) in
  `stealth_chrome_devtools_mcp.cli`, for a human to inspect and operate the backend.

Both talk to a shared ***backend***: a detached
`python -m stealth_chrome_devtools_mcp --transport http` process that hosts FastMCP
and all 102 tools. There is **one backend per (source fingerprint, display context)** —
in practice one process on a headless box, and at most two on a desktop box that is
also SSH'd into ([§2.7](#27-display-context-where-a-window-launched-here-would-be-seen)).
A Claude Code session connects through a short-lived ***stdio proxy*** that bridges
stdio ↔ the backend's HTTP; the ops CLI talks to the same backend over the same HTTP
contract. Keeping the tool surface and the CLI as thin front-ends over a shared
backend is what lets N client sessions share one browser fleet without N competing
servers.

**The tool count is 102, and it is derived, not typed.** The authoritative source is
the live `SECTION_TOOLS` registry (`sum(len(v) for v in SECTION_TOOLS.values())`).
The CLI's `--list-sections` output and description string derive their numbers from
that registry so no hand-maintained count can drift again (see `CONTRIBUTING.md` and
the count-assertion test). The canonical **verb taxonomy** — the one tool-naming rule
(`list_*`, `get_*`, `create_*`/`spawn_*`, `execute_*`/`call_*`, `extract_*`/`clone_*`,
`set_*`/`modify_*`/`clear_*`, `discover_*`/`inspect_*`) — lives in the
`tool_registry` module docstring. This document and `CONTRIBUTING.md` reference it;
they do not restate it (dedup lens — one home per rule).

---

## 2. Backend lifecycle

All lifecycle logic lives in `stealth_chrome_devtools_mcp.embedded.singleton`. (That
this one module still owns both the backend lifecycle and the stdio proxy is
recorded debt — see [§10, F-740](#10-known-debt-ledger).)

### 2.1 Liveness is an app-level probe, never a bare TCP connect

The only correct signal that the backend is *alive and answering* is a real MCP
`initialize` request that returns HTTP 200 — implemented in
`singleton._backend_http_ready` (it POSTs a throwaway `initialize` and deletes the
session it created). A bare socket connect (`singleton._server_is_healthy`) only
proves *something* holds the port; it is used as a cheap first gate, **not** as the
liveness answer.

The proxy's 2-second watchdog heartbeat is the one exception (F-960): it asks
`backend_probe.Heartbeat`, which GETs the backend's session-free health route
(`backend_probe.HEALTH_PATH`, served by the same app and loop, 200 only while the
session manager runs) over one keep-alive connection, because an `initialize` every
2 s per proxy is a new TCP connection and a new MCP session each time. A backend
that predates the route answers 404 and is probed by `initialize` as before.

`singleton._probe_backend_status` collapses this into four states the CLI reports and
the lifecycle code branches on:

| State | Meaning |
|---|---|
| `none` | no recorded backend |
| `down` | recorded, but nothing answers the socket |
| `wedged` | socket open, but no real `initialize` reply (hung) |
| `responsive` | socket open **and** `initialize` returns 200 |

A ***wedged*** backend is the important one: it un-jams by driving the *existing*
eviction/respawn/orphan-reap machine (`restart`, or a source-change eviction). M1
added **no new kill code** — it added the honest state that tells the operator which
recovery to run.

**One failed probe is not a licence to kill (F-807).** On the cold-start path "not
answering" means *terminate*, so the verdict there is deliberately patient: the
winner of the startup lock holds it until the backend answers a real `initialize` —
not merely until its socket binds — and any lock-holder gives a **same-identity**
backend (version AND source fingerprint both match) up to `REUSE_PATIENCE_SECONDS`
(60 s) of retried probes before it may evict. Identity gates the grace on purpose: a
stale record gets no such patience, so an upgrade takes effect now, and a dead one
(no socket, no live process) fails the first probe so crash recovery stays fast.

**But identity is not a licence to kill either (F-886).** Since 2.1.9 a stale
backend is evicted *unless it is still serving*: one of ours, running, of an
identity we would not adopt, and owning at least one live browser. Such a backend
is **protected** — never terminated and never bound over — and the arriving client
spawns beside it instead, so both sessions keep their browsers. "Immediately" is
therefore true of an *idle* stale backend and of nothing else; the fresh code
reaches the machine at once either way, because the newcomer always gets its own
backend. See §2.3a.
Discovery's hot path stays single-shot (`patience=0`) and the watchdog's 2 s
`LIVENESS_PROBE_TIMEOUT` is untouched; `tests/test_startup_herd.py` proves the result
at scale — 50 simultaneous real stdio sessions, exactly one logical backend.

### 2.2 The port is the CHOSEN port — never re-hardcode it

`singleton.DEFAULT_PORT` is `19222`, but the backend runs on whatever port
`singleton._select_backend_port` chose. That function keeps the recorded port if it
is free or held by our own backend, and only when a **foreign** process occupies the
target does it fall back to an OS-assigned free port (`_free_port`, from
`proxy_forwarder`). The chosen port, plus the version, pid, and source fingerprint,
are handed off through `~/.stealth-mcp/server.json`, which records one backend per
**display context and identity** (F-808, F-886) so a headless and a desktop backend
can coexist — and so can two clients on ONE desktop running different source bytes:

```json
{
  "schema": 3,
  "backends": [
    {
      "port": 19222, "version": "...", "pid": 12345,
      "source_fingerprint": "...", "display_context": "win-session-1"
    }
  ]
}
```

Schema v3 is a **list**, and that is what makes "spawn beside it" expressible at
all: v2 keyed entries by display context, one slot each, so recording either of two
same-desktop backends erased the other and the erased one's proxy could no longer
confirm its own backend. Both older shapes still READ — v2's keyed object, with the
key still authoritative for the context, and the flat
`{port, version, pid, source_fingerprint}` record every release up to 2.0.3 wrote,
as one backend classified `unverified`. Read entries out of the record through
`backend_registry`'s accessors — nothing outside that module branches on `schema`.

The reverse is **not** true: a 2.1.8 or older client reads a v3 record as *no
backends at all*, and its eviction path resolves the victim from the socket rather
than from the record, so it terminates a v3 backend on its port exactly as it would
have terminated a v2 one. The protection above only holds once **every** install on
the machine carries it.

Recording a backend **supersedes by port**: any other entry claiming that port is
dropped, because only one process can hold a loopback listener, so a second entry
naming it is by construction a leftover (a v1 record, or a context token that changed
under a backend that did not — a Windows session id is reassigned across an RDP
reconnect). It also supersedes by **(display context, identity)**, so our own respawn
on a new port still replaces our own entry and nothing accumulates — while a FOREIGN
identity's entry in the same context is KEPT, which is the whole point of v3. Entries
on other ports, `unverified` included, survive.

Discovery and reuse **read the recorded port**; they never assume `19222`. Selection
reads the port recorded for **our own identity** on this desktop, falling back to the
context's first entry when we have none: on a two-identity desktop the first entry is
the stranger's, and targeting it made `restart` walk away from its own backend
instead of replacing it. `stop` forgets exactly the one entry it stopped and clears
`server.json` only once nothing else is recorded, so the next start falls back to
`DEFAULT_PORT` when it was the last backend on the machine. **Never re-hardcode
`19222`** anywhere in the path — the port is data, not a constant.

### 2.3 Source-fingerprint reuse, and an always-fresh dev backend

A running backend is reused **only** if it matches on two independent checks, ANDed
at the one reuse gate `singleton._same_identity_backend_ready` — which discovery's
`_find_running_server` calls single-shot and the cold-start lock calls with the §2.1
patience window, so identity and readiness have exactly one home:

1. `state["version"] == _server_version()`, and
2. `state["source_fingerprint"] == _source_fingerprint()`.

`singleton._source_fingerprint` is a **SHA-256 over every package `*.py` file**
(content-hashed, so it is immune to mtime/OneDrive churn). The version key is **ANDed
with** the fingerprint at the gate — it is *not* folded into the digest (the digest is
pure source). Consequences that must not regress:

- An **in-place source edit changes the fingerprint**, so the old backend no longer
  matches and the edit gets a fresh backend. Whether the old one is *evicted* or
  merely *left behind* depends on §2.3a: idle, it is evicted and respawned on the
  same port; still serving browsers, it is spared and the fresh backend comes up
  beside it. Either way *the one way new code reaches the backend is a fresh
  backend* — which is exactly why `hot_reload` / `reload_status` were **deleted**
  (M2). Do not reintroduce a live-reload path; it would be a second, weaker way to do
  what a fresh spawn already does correctly.
- An **unreadable fingerprint is not a mismatch** (F-829). A read error yields
  `None`, which is a third state meaning UNKNOWN, and unknown is never evidence of a
  source change — reading it as one is what let a single OneDrive sync lock evict the
  healthy backend every session on the machine was sharing. The one reader is
  `backend_registry.fingerprint_mismatch`, which answers True only when both sides
  are known and differ; `""` keeps its older fail-closed meaning and still counts as
  a mismatch. Never make an empty or missing fingerprint compare *equal*.

### 2.3a A backend that is still serving is never evicted (F-886)

Identity answers "would I adopt this backend". It does **not** answer "is anyone
using it", and for most of this tool's life the eviction path asked only the first
question. That is the single cause behind both symptoms operators reported — *"my
browsers randomly closed"* and *"the MCP server disconnected mid-session"*. Two
clients on one desktop running the same released version off different source bytes
(a `uvx @latest` session beside a `uv tool` install, an editable checkout beside
either) each read the other as stale, and whichever started second killed the one
already working.

The rule, single-homed in `embedded/backend_eviction.py`, is four conditions in
cheapest-first order. A backend is **protected** when it is:

1. **ours** — recorded, and the recorded pid is a backend this tool started;
2. **running**;
3. of an identity we would **not** adopt (a stranger's, not our own); and
4. still the owner of at least one **live browser**, read through
   `browser_pid_registry`'s owner stamp.

A protected backend is never terminated and never bound over: the arriving client
takes an OS-assigned port and spawns *beside* it. Deliberately **not** "is it
answering `initialize`" — a wedged foreign backend still holds its user's tabs, and
whether a backend is *usable* is `backend_liveness`'s question. Deliberately "owns a
live browser" and not "is alive" — protecting every live backend would accumulate one
per source edit forever, and browsers are the only state reconnecting cannot rebuild.
An unreadable browser record means no browsers, which resolves toward evicting,
because refusing on one would brick every cold start.

Our own identity is never protected, so `restart` still replaces our own backend and
a wedged one of ours stays evictable. The measurement that settled where the fix
belongs is in `audit/stage2/finding_F886_eviction_kills_sibling_browsers.md`: the
loser's browser outlived its backend by 4.43 s and was then reaped by the
**replacement's** orphan recovery, so the defect was in the eviction, not in the
reaper.

### 2.4 Teardown is offloaded so one wedged close can't freeze the fleet

`browser_manager.close_instance` runs the blocking browser kill via
`asyncio.to_thread(self._blocking_teardown, …)` under a **real**
`asyncio.timeout(self.CLOSE_KILL_TIMEOUT)` (default `5.0`s, from
`settings`), and it does so with the `_instances` lock **released** across the await.
Before M7 a single hung close held the lock and froze every other session's dispatch;
the `asyncio.timeout` bound is now real because the blocking work is off the event loop.

### 2.5 `in_memory_storage` is deliberately non-durable

`stealth_chrome_devtools_mcp.embedded.in_memory_storage.InMemoryStorage` (singleton
`in_memory_storage`) is an in-process dict, **cleared on every graceful shutdown**,
and used only as a **secondary cross-check** in the `list_instances` tool (the live
`browser_manager` is the source of truth; storage fills in ids not currently active).
Durability was **rejected on purpose** — persisting instances across restarts would
resurrect dead browsers pointing at gone pids. The M15 rename from `persistent_storage`
fixed a misnomer that invited exactly that mistake. `BrowserInstance` is serialized
whole via `model_dump(mode="json")` (no silent field drop).

### 2.6 Process cleanup activates at the serve boundary, not at import

`stealth_chrome_devtools_mcp.embedded.process_cleanup.ProcessCleanup.__init__` is
**side-effect-free**. Orphan recovery and signal/atexit handler installation move
behind `ProcessCleanup.activate()`, called **once** in the server's `app_lifespan`
startup. Mere *import* — by the test suite, by the ops CLI's read-only verbs, by the
stdio proxy — does **zero** reaping. A public `ProcessCleanup.recover_orphans()` seam
backs the `kill-orphans` CLI verb. This is why importing the package never kills a
stray Chrome you were mid-debugging.

### 2.7 Display context: where a window launched here would be seen

Chrome inherits its parent's window station, so whether a headed browser is
**visible** is decided by the process that launches it — never by the caller and
never by the `headless` flag. On the machine F-808 was reported from, the shared
backend had been cold-started by an SSH client in Windows **Session 0** (isolated
since Vista; its desktop is never composited onto a user's screen), so every
desktop session on that box reused it and got a browser that was fully driveable
over CDP and permanently invisible. `spawn_browser` reported `state: "ready"`,
`headless: false`, `window_size.measured: true` — all true, none of them an
observation of a window.

`embedded/display_context.py` makes that property explicit and **observational**:
it reports OUR OWN context and never tries to pick or enter someone else's session.
`WTSGetActiveConsoleSessionId()` is deliberately not used *here* — on the reporting
machine the active console session was 2 while the user's desktop lived in session 1,
so any "find the interactive session" heuristic is wrong on somebody's machine. (F-810
reads it in `desktop_launch.py` for a different question — "is anyone logged on at
all" — and still never picks a session; see the amendment below.) The token is
`headless` (PROVEN invisible), `unverified` (unclassifiable — treated as capable, so
a broken probe can never block headed browsing), or a specific desktop:
`win-session-N`, `wayland-<display>`, `x11-<display>`, `aqua-<uid>`.

**Identity is a preference, not an equality test — in one direction only.** The
asymmetry lives in `backend_registry.adoption_candidates` and is the whole fix:

- A client that **cannot prove** it has a desktop (`headless` or `unverified`)
  adopts **any** recorded backend, window-capable entries first. This is what makes
  an SSH session's headed spawn visible: it converges on the desktop backend, and
  the window opens on the real desktop. For such a client display context is a
  *preference*, never a filter.
- A client that **can prove** it has a desktop adopts only its **own** context's
  entry plus `unverified` ones. Every other proven context is excluded — foreign
  desktops as much as `headless`. Identity cannot separate them (a sibling desktop
  runs the same install, so version and fingerprint both match), yet a browser
  spawned there renders on a window station this user cannot see. Refusing costs
  one cold start.

`unverified` is adoptable on **both** sides, because it is what every record written
up to 2.0.3 reads as. Refusing it would evict a healthy backend the moment a user
upgrades. **Only a PROVEN verdict moves anything** — that rule also governs
`port_conflict`, where treating `unverified` as a conflict would divert the spawn to
a random free port, send eviction at the wrong port, and leak the live 2.0.3 backend
and its Chrome processes for good.

**F-810 amends the ruling in mechanism, not in spirit.** Refusing is correct but it
is not *service*: a user who asks for a headed browser wants a headed browser, with
no manual step. So on Windows, when this backend's own context cannot show a window
and a user IS logged on at the console, `embedded/desktop_launch.py` hands Chrome's
**process creation** to Task Scheduler — a one-shot task that runs "only when the
user is logged on" — and **Windows itself** places the process in that user's
interactive session. The window is visible by construction rather than by our guess.
The same backend then attaches over CDP (`uc.Config(host, port)` →
`connect_existing`), so there is still exactly ONE backend, the instance lives in the
same registry as every other instance, and all 102 tools work unchanged.

This does **not** reintroduce session-picking. `display_context.py` is untouched and
still observational; the tool still never selects or enters a session. The one new
OS read, `WTSGetActiveConsoleSessionId()`, answers only "is delegation on offer at
all" — it is never used to *choose* where the browser goes, which is precisely the
heuristic 2.7 rejects. On the reporting machine that call returns 2 while the desktop
lives in session 1, and F-810 is still correct there: it asks the scheduler for "the
logged-on user's session", and the OS resolves it.

Where delegation is impossible (non-Windows, nobody logged on) or fails,
`spawn_browser(headless=False)` **raises** a `ToolError` naming the context, the
delegation attempt, and the remedies (start a backend from a desktop session; or pass
`headless=True`) — the loud refusal is now the fallback, which is exactly when a loud
error is correct. Silent headed→headless degradation was rejected as the same defect
wearing a different hat. Headless spawns from a `headless` context are unaffected —
CI depends on exactly that, and a headless spawn is never delegated.

---

### 2.8 A hung persistent-profile browser is detected and relaunched (F-963)

`browser_health.start` runs one background loop beside the idle reaper in
`app_lifespan` (and regardless of `BROWSER_IDLE_TIMEOUT`). Every 120 s it probes each
instance whose profile is persistent (`browser_pid_registry.on_persistent_profile`:
a named session or `default`; disposable clones are skipped) over a **fresh
`websockets` connection**, never nodriver's: a background `about:blank` target,
`Runtime.evaluate("1+1")`, close. The measured freeze (two browsers at ~26.5 h) left
the HTTP endpoints answering while no tab ran any script, so only a probe that
executes script sees it, and only one outside this backend's own listener cannot be
faked or hidden by it. A failure of the backend's own `Browser.getVersion` while the
direct probe passes is logged as "backend connection wedged" and heals nothing.

Two failures in a row heal: hold the F-961 directory gate for the whole heal, close
through the `close_instance` tool's path (so exit-wait, kill escalation and the
`default` seed refresh stay in one place), then `spawn_browser(options,
instance_id=<old id>)` on the same directory, headless and viewport, and re-arm
interception. At most one heal per 15 minutes per instance. The module takes the
manager, the close path and the interception armer as arguments, because an `embedded`
module imports neither `server` nor a tool section (convention 1).

**A browser that exits is relaunched too, for `default` and `fleet` only (F-964).**
`_discard_instance_unlocked` is the manager's one "the process died on its own" path
(`get_instance` and `list_instances` call it); every deliberate close (the tool, the
idle reaper, `close_all`, the heal) pops its entry in `close_instance` Phase 1 and never
reaches it. So the discard also keeps `(id, entry)` in a bounded deque, and the loop
drains it with `take_exited()` after its own listing. That one seam covers both ways of
learning about an exit: the loop's listing finding the dead pid, and a tool call that
discarded the instance first. The scope is `fleet_session.lock_key`, the single mapping
from a directory to a session (`default` or `fleet`; an auto-clone never), because the
two are the browsers a login lives in and several chats rely on, while any other
session or clone is cheap for its caller to restart. The relaunch runs the heal's own
tail (`_launch_again`: `spawn_browser(instance_id=...)`, re-arm, probe) under the same
directory gate, and shares its 15-minute cooldown, so a browser that keeps dying is an
ERROR and not a loop. It stands down when a live browser already holds the directory
(`profile_lock.profile_hold`, the witness adoption uses) and while the backend is
stopping. Not done: telling a human closing a headed window from a crash (nothing in
Chrome's exit separates them), so that window returns at the next round.

**Chrome's own log (F-964).** nodriver launches Chrome with `--disable-breakpad` and no
logging, so a Chrome-side exit or freeze left nothing to read. A persistent-profile
launch (`browser_pid_registry.on_persistent_profile`'s predicate, asked of what the
launch records) now carries `--enable-logging --log-level=1 --log-file=<log dir>/chrome-<key>-<id8>-<UTC>[-<n>].log`,
assembled in `spawn_browser` right after the stealth filter and before the start page,
so no filter can strip it. One file per launch: a relaunch must not overwrite the
evidence it exists to explain, and a heal relaunches under the SAME id, so a second launch in the
same second takes `-2`, `-3` (an exclusive create, T-9477). Retention is the newest 20 per session key, pruned at
launch by an exact name pattern (`fleet` is not `fleet-2`), and `logging_setup`'s
backend sweep leaves these files out of its 50-file / 7-day rules. Breakpad stays
disabled on purpose: crash dumps can hold cookie memory and may upload. The file is
local evidence; only its path is logged or returned (`spawn_diagnostics["chrome_log"]`).

### 2.9 A spawn that names nothing is a clone; `default` and `fleet` close only by name (F-966)

2.1.27 answered `spawn_browser()` with `profile_role: "default"` whenever nothing held
master, so a chat that asked for "a browser" was handed the one a human signs in to and
then `close_instance`d it, taking every later clone's live seed with it. F-834 had called
"unnamed lands on master when it is free" by design; it is not. Two rules, no setting:

* `clone_storage.resolve_profile_selection(None)` is always a disposable clone: from the
  seed, from master at rest when there is no seed, with a held master's live jar handed
  over (F-914) -- and on a brand-new install, with neither, an EMPTY marked clone plus a
  `seed_warning` naming `session="default"`. Only a request that NAMES the shared session
  (`session="default"` or master's path) opens master, and only while nothing holds it.
  `spawn_browser` therefore asks `adopt_held_profile` only for a directory the caller
  named; F-931's re-attach of a stranded master for a nameless spawn was the same
  hand-over by another door and is gone. A relaunch (heal, exit) carries its directory in
  its `BrowserOptions` and never reaches the resolver, so it still reopens master.
* `close_instance` refuses a `default` or `fleet` browser unless `session` names it.
  The one classifier is `shared_session.shared_session_name` (F-964's relaunch scope),
  fed by the profile selection a spawn or re-attach recorded; it does not look the
  instance up (that discards a dead one). The heal closes through the same tool and passes
  the name; every other instance ignores `session`.

### 2.10 The backend demands a per-user bearer token (F-1018)

F-1013's Host/Origin guard keeps a web page out of the HTTP backend. It does nothing about another process on the
machine, or another OS user: anything that could reach the port could `initialize` and call `create_python_binding`
(`exec` in the backend) or the cookie readers. `backend_token.py` is the ONE home of the answer, and
`server.bearer_token_guard()` sits beside `host_origin_guard()` in the one `mcp.run(transport="http")` call.

* **One token per user, not per backend.** `<state dir>/backend.token`, 43 URL-safe characters from `secrets.token_urlsafe(32)`. The
  registry holds one backend per (display context, identity) (§2.2), so a token minted per backend startup would make each new
  backend lock out its siblings' clients and make `stealthy` guess which token to send. `ensure` creates the file once, before the
  backend binds its port (so a client never finds a listening backend without it), and reuses it while it is well-formed. Rotating it
  is deleting the file and restarting the backends; a backend that cannot secure the file raises `ToolError` and does not serve.
* **The proof that a listener is ours has its own secret.** The token goes to a recorded port on every probe, so it cannot also be
  what proves the answerer. `<state dir>/backend.proof` (owner-only, made with the token, replaced with it, never sent) keys
  `GET /_stealth/backend/proof?nonce=`: `HMAC-SHA256(proof secret, domain + bound port + nonce)`, the port taken from the socket's own
  ASGI scope and checked against the port the client dialled, so a relay through another port fails. A backend of an older preview
  has neither file nor route; the refusal says so and names `stealthy restart`.
* **Who can read it** (measured on Windows 11, not assumed). A new file in the state dir inherits Modify for other principals (a
  `CodexSandboxUsers` group on the measuring machine). The file is therefore created empty, its DACL is replaced with a protected one
  holding one ACE, full control for the current user's SID (`SetNamedSecurityInfoW`, one call, so an existing widened file is narrowed
  by the same path), and only then is the secret written, to a scratch name hard-linked into place. `icacls` afterwards lists exactly
  one entry, `<DOMAIN>\<user>:(F)`, nothing inherited. POSIX: created `0600`, re-`chmod`ed on every `ensure`, and a file owned by another
  uid is refused.
* **Who sends it.** Every first-party caller, found by census (a new HTTP caller must come through one of these two seams, never its own
  client): `backend_client.http_client` (the CLI's sessions and the stdio proxy's bridge) and `backend_probe._headers()` / the
  `Heartbeat` GET (the readiness poll, the identity gate behind `_same_identity_backend_ready`, `doctor`/`status`, the watchdog
  heartbeat, the self-heal re-probe). `tools/probe_backend_memory.py` reads an isolated home's file. The header is read from the file
  when the client or request is built; a client with no readable file sends none and gets the 401.
* **None of them sends it to a listener that has not proved itself (T-23694).** The registry can outlive its backend, so a recorded
  port may be bound by a stranger, and the token would be the first thing it collected. There is ONE decision, `backend_token.prove`
  (the proof above, uncached, with ONE total deadline over connect, headers and every byte of the body: a listener that dribbles bytes
  cannot hold a caller past it). The vault routes, which carry a key or a password, call it before every request. The bearer-token
  clients call `backend_trust.vouch`, which is that decision plus a memory, because they send the token many times a second.
  What is remembered is a PROCESS, `(pid, start time)`, and the question asked at every use is "does that process still have that
  port open for listening, on the address we dial" (`psutil.Process.net_connections`: an account may ask it of its own processes on
  Linux, macOS and Windows). A backend from 2.1.72 says which process it is inside the proof (`x-stealth-backend-pid`, with an HMAC
  of port, nonce and pid under the proof secret), so the pid is the backend's own word and not a registry's. A backend from before
  that says none, and then the machine's table (`psutil.net_connections`: it names the account's own processes on Linux, every
  process on Windows, and raises `AccessDenied` on macOS for an account that is not root) must name exactly one process listening
  on the dialled address, before and after the proof. A backend closes its socket well before its process exits, and a stranger can
  bind the port in that gap, so "the pid is alive" is not the question. The check at each use asks that ONE process whether it still listens
  on the dialled address; it does not look for other listeners then (the table is read when the proof is made). A process that no
  longer listens there, or one the OS cannot describe, drops the entry and the next call proves over HTTP again. There is no
  time-based cache in front of it.
  **Only a listener that can receive a connection to the dialled address counts**: the same IP or the wildcard. A socket on `[::1]`
  beside the backend on `127.0.0.1` cannot receive what we send, and does not refuse a healthy backend; a second process on the
  dialled address, or one on it that the OS will not name (Linux, another account's socket), is not attributable and is refused.
  **Where the OS cannot answer** (an old backend on macOS, a process it will not describe) nothing can be remembered, so every use
  is proved first, and the proof is a single-use `Ticket` handed to the caller that made it and to nobody else (it is stored
  nowhere, so a request that is cancelled or fails before it is sent takes its grant with it); that costs one loopback round trip per
  request instead of a look at one process. A request is ONE use: a readiness probe's `initialize` and the `DELETE` that ends its
  throwaway session are two requests, and each is proved first (T-24164). A ticket is also bound to the listener it was made for,
  and says so itself (T-24164): `Ticket.headers(url)` returns the token only for a request whose `(host, port)` is the ticket's, the
  host lower-cased and the port its scheme's default when unwritten, and nothing else is compared, so `127.0.0.1`, `localhost` and
  `[::1]` are three listeners (a name can resolve to several addresses, and the proof was of the one dialled) and a ticket for one
  is no ticket for another; that no shipped caller passes a ticket with another URL is no longer what the guarantee rests on. The token is never sent on an earlier proof, and a backend that proves itself is never refused for the OS's silence. Nobody listening is a
  connection that cannot be made, not a refusal (a cold start polls a port nothing has bound, in a state directory with no
  `backend.proof` yet, and the proof's "no secret" comes before any network): the table says so, or, where it cannot be read, a
  refused connection does. The readiness wait gives a refusal 5 s before it gives up on the listener, caps each proof at what is left
  of its own deadline, and when a listener is too slow to prove itself ends with that said. A proof that does not verify, and a
  listener with no proof route (HTTP 404: from before 2.1.71 or not ours; 2.1.40 to 2.1.70 answer their own 401), is refused with the
  proof's sentence, which names the port, what it answered and `stealthy restart`; nothing is sent. The stdio proxy answers the
  client's calls with that sentence as an MCP error and `stealthy call` exits 3. A refused proof ends the cold-start poll after its
  grace; a port nobody listens on never does. Every backend client (probes, heartbeat, readiness poll, bridge) ignores proxy
  settings in the environment, as the proof request does.
* **What this cannot fix, said plainly.** (1) The OS check and the connection are two steps: a stranger that takes the port between
  them can receive the request that carries the token on a NEW connection (a connection already open to the proven process cannot be
  taken over). Closing that needs the token to travel with the proof on one connection, which the protocol does not offer; the
  window is narrowed to one look-up per use, not closed. (2) An OLD client (before this change) talking to a new backend still sends
  its token unproven: the fix is in the client. (3) A program that answers the proof with something that is not a proof is named and moved off (next bullet), but the
  proof says nothing of a program that mimics a backend from BEFORE the proof route (it answers 404 there and 200 to an anonymous
  `initialize`): that is what a real older backend does, and the two cannot be told apart by the proof, so it keeps the verdict it
  had. It is never sent the token.
* **A listener that is not our backend is named, and the proxy moves off its port (T-24097).** The probes used to ignore a refused
  proof and ask the listener, without the token, whether it was ready, so a program on the recorded port that answered 200 was ALIVE
  (the proxy then settled into refuse-and-back-off on it for ever) and one that spoke garbage made the readiness wait run to its
  deadline. The proof now says what the listener did (`backend_token.Unproven.answered`, read by `backend_trust.is_stranger`):
  ANSWERED with something that is not this user's proof (a body that is not the proof, an encoded or oversized one, bytes that are
  not HTTP) is evidence that it is not our backend; everything else is not. Bytes that are not HTTP are evidence to the proof but not to a probe or a heartbeat, whose next request then fails before a verdict is judged, so those two say `dead` for them and only the readiness wait names them (below). The verdicts, for a probe and a heartbeat:

  | the listener | verdict | what follows |
  |---|---|---|
  | answered the proof with something else, and answers an anonymous request anything but OUR 401 (200 included) | `stranger` | not reusable, not alive; the reuse gate stops waiting for it (`refusal` is `False`); `_select_backend_port` sees a foreign occupant and binds elsewhere |
  | answered the proof wrongly but answers an anonymous request with OUR 401 (a token or secret rotated under a backend) | `unauthorized` | as before (T-6550): alive, refusing only us, never replaced for that |
  | no proof route (404, or the 401 of 2.1.40 to 2.1.70), or this shell has no secret | as before | a backend from before the proof is judged by the request alone; a program that mimics one is not told apart |
  | bytes that are not HTTP | `dead` | the request after the proof raises before the verdict is judged; only `await_ready` names it, after its grace |
  | too slow to prove itself, never answers, resets or closes the connection | `dead`, as before | NO verdict about whose it is: the proof raises; "answered too slowly" is kept for `refusal_for` (only for a proof that had its whole budget; one the wait's own deadline cut short is "did not finish proving itself", T-26254), "dropped the connection" and that late sentence only for `backend_trust.seen_for` (a reset is no refusal, so the proxy's queued calls keep waiting through it), nothing is condemned for it |
  | proves itself | `alive` | the token goes |

  A slow answer is never a stranger: a proof that does not finish in its budget is a timeout, and timeouts are what a backend at
  100% CPU produces. Garbage ends the readiness wait after its grace and says so; a reset or a silent listener is waited for to
  the deadline (a dying backend resets too) and the wait then ends naming what it saw. **Nothing is ever terminated for any of
  this**: the only kill site (`backend_eviction.terminate`) acts on a pid it positively identifies as one of OUR backends
  (`_is_our_backend`, by command line), so a stranger is never a candidate; the registry entry of a port a stranger holds is
  handled as a dead backend's is (superseded by the backend started elsewhere), unless `backend_eviction.protected` says its
  recorded backend still owns live browsers. `clear_stale` logs what it did: "asked the backend on port N to stop" (WARNING) only when a backend of ours was
  found and sent the stop (`terminate` logs "could not stop our backend" if the OS refused), else "nothing to evict" (INFO), which a first cold start in an empty state directory now says truthfully.
* **What a 401 does.** The middleware runs after FastMCP's guard, so a foreign Host is still `421` and a foreign Origin `403` before the
  token is looked at. A missing token, another scheme and a wrong value are the same 401 (constant-time compare, no hint, one throttled
  WARNING). The health route is behind it too. `backend_probe.ready` reads a 401 as "not ready", but the reuse gate and the heartbeat read OUR backend's own 401 (its body and `www-authenticate`) as alive and refusing only this client
  (T-6550): never a strike, never answered DEAD. The heartbeat checks only those two words, since it is a liveness beat on a connection it already trusts. The gate
  additionally requires that the process listening on the port be the recorded pid (an int; a record without one vouches for nothing), and stops vouching
  once the run of 401s passes `PERSISTENT_UNAUTHORIZED_SECONDS`, when an idle backend is restarted (F-886 spares one with browsers, and the proxy's
  "unreachable" report then names `stealthy restart`); a 401 in any other words is `dead` (the verdict `stranger` is only for a listener that answered the proof wrongly, above). The CLI turns it into `backend_token.UNAUTHORIZED` and `EXIT_NO_BACKEND`. A token file deleted under a RUNNING backend locks its clients out (they find no file and send no
  header) until that backend is restarted (`stealthy restart`), which writes a new one: the backend's own loop is still alive, so the
  watchdog's second witness (F-889, `backend_liveness.self_report`) does not condemn it.
* **Upgrade path.** *New client, old backend:* an old backend ignores the extra header, so a new `stealthy` or proxy talks to one it
  has found; the identity gate (§2.3) still refuses to ADOPT it, so it is evicted if idle or spared and run beside if it owns live
  browsers (§2.3a), exactly as for any version bump. *Old client, new backend:* it sends no header and gets 401, which an old proxy's
  `initialize` probe reads as "not ready", the same verdict its identity gate already gives a backend of another version. Its idle
  stranger is replaced by its own old backend (the mixed-install ping-pong already known and documented), and a backend that owns browsers is
  never evicted. The one real cost: a Claude Code session whose proxy predates this release and whose idle backend is replaced by a
  new one cannot re-bridge until that session restarts. Nothing else is needed on upgrade; the first new backend creates the file.
* **What it is not.** A shared secret for a loopback socket, not a channel binding: a client sends it to `127.0.0.1:<recorded port>`
  without proving who answers, so a hostile local user who binds a dead backend's port before the next launch reads it from the first
  probe. It does nothing about the same user's own processes, which can read the file and the profiles. `--host 0.0.0.0` remains the
  operator's decision. `--allowed-host NAME` (repeatable) is the explicit opt-in for an extra Host name a reverse proxy uses; `*` is refused.

### 2.11 A named spawn never waits on the session-cookie pref (T-9479)

A named session keeps its **session cookies** (Apple ID, Xero, ...) across a close only if Chrome's pref
`session.restore_on_startup` is `1` (F-937). The pref is MAC-protected, so the one write Chrome accepts is its own settings
page's: `login_persistence.ensure_session_restore` opens `chrome://settings` and calls `chrome.settingsPrivate.setPref`.
That used to run INSIDE the spawn's post-launch phase, and under load it is the first thing to starve: the v2.1.49 gate's
4-vCPU Windows runner, four Chromes cold-starting, spent 17 s in its first await (`Target.createTarget`), was cut off at the
bound, and left the pref unset, so that named session would have lost its session cookies at its close (F-995 had already
moved the bound from 8 s to 20 s for the same reason on 3-vCPU macOS cells).

* **Once per profile, not once per spawn, and the file is not believed at once.** Chrome writes the value it accepted to the
  profile itself: `Default/Secure Preferences` (measured on Windows, Chrome 155: the key is there and `Preferences` has no
  `session` key), `Default/Preferences` where nothing is MAC-tracked; `_pref_is_continue` reads them in that order, and reading is
  not the F-937 write that Chrome reverts. But a profile whose MAC Chrome rejects (restored from another machine or OS user) keeps
  saying `1` in the file for about 10 s (measured, 10.3 s) while the LIVE pref is 5, then Chrome rewrites the file without the
  key. So the task believes a file that says `1` only after `FILE_SETTLE_SECONDS` (20 s), read again; a key that is gone by then
  means the exchange, which reads the live value. Measured, headless, a copy with the MAC corrupted, a session cookie set, a
  25 s wait and a close through the product's close path: cookie kept 5 of 5 on relaunch, against 0 of 3 when the file was
  believed at once. A valid seeded copy of a profile that says `1` is believed and opens no tab, 5 of 5.
* **The task runs off the spawn's path.** `start_session_restore` is the last statement of `spawn_browser` and of a re-attach,
  after the instance is stored: a task, kept on the browser it belongs to (the pattern `tab_open` uses for per-browser state),
  with its own 60 s bound (`PREF_TIMEOUT_SECONDS`) that no spawn pays. Only a NAMED, non-clone spawn starts one; a clone is
  disposable and an unnamed spawn is a clone. While the exchange runs the browser has a second tab, `chrome://settings`, that a
  caller's `list_tabs` can see; `tab_open.mark_internal` records it, and a closed tab's fallback (`_repoint_after_close`) skips it.
  The tab is opened BEHIND the caller's page (`open_tab(..., background=True)`): a tab opened in front covers the page, and a
  covered headless page reads `window.outerHeight` as its `innerHeight` (513 for a 900x600 window, Chrome 155, Linux) until the
  cover closes, so a caller who measured the window right after a named spawn saw a size it never asked for. Behind, the page's
  window metrics are untouched (600 throughout, measured on Linux). Windows headless read 600 with or without the change (3
  runs), so the effect is Linux's; whether a headed user's focus is affected was not measured (headed Windows read
  visible/True either way). Only the exchange's tab is opened behind: a tab a caller asks for (`new_tab`) and the tabs the
  backend opens on its own initiative (`_replace_main_tab`, `tab_binding`) stay in front.
* **A close waits for it, as long as the exchange itself may take.** `close_instance` awaits `settle_session_restore` BEFORE it
  marks the connection closed (the exchange needs it). It tells the task the close has come, which ends the file-trust wait and
  runs the exchange at once (the file is not evidence yet), waits `PREF_TIMEOUT_SECONDS` plus a short grace (v2.1.49's
  starvation was 17 s, so no shorter number), then cancels it; the cancelled exchange still closes its tab, on the held-back share
  of its bound. A close that is itself cancelled while it waits cancels the exchange, marks the connection closed and ends the
  process, the way `process_exit.settle`'s cancelled grace does, then re-raises: the instance is already claimed, so nothing else
  would end that browser. `close_all`, which the stdio server's shutdown calls, goes through the same path. Measured, headless, a
  named session spawned, given a session cookie and closed immediately: pref on disk and cookie kept 5 of 5 on relaunch, against
  0 of 5 with the wait removed (the exchange loses its connection mid-flight).
* **Why not `--restore-last-session`.** Chromium's `GetSessionStartupPref` honours the switch, so it looked like a way to drop the CDP
  exchange. Measured on Chrome 155: with the start page on the command line (F-936) the session cookie survived none of five
  headless relaunches; without a start page one of five still lost it, and a seeded copy of a profile kept it once in five. The
  pref is the mechanism that is reliable (7 of 7), so the exchange stays and moves.

## 3. The observability spine

File logging exists on both fronts, all under `logging_setup.resolve_log_dir()`
(`~/.stealth-mcp/logs` unless `STEALTH_MCP_LOG_DIR` overrides):

- `backend-<pid>.log` — the in-process `RotatingFileHandler` (installed by
  `logging_setup.configure_logging("backend")`);
- `backend-boot.log` — the raw `Popen` stdout/stderr redirect opened for the child, so a
  crash **before** `main()` (bad import, syntax error) still leaves a trace instead of
  vanishing into `DEVNULL`. Shared by every boot and held open by the running child, so
  it can only be rotated by the **launcher**, between two backends:
  `logging_setup.roll_boot_log` does that in `singleton._start_server_process` (F-830).
  Which process opens the handle depends on the spawn rung (F-867): on the direct rungs
  it is the proxy itself, and on the Task Scheduler rung the intermediary re-opens the
  already-rolled path, because a `Popen` handle cannot cross the scheduler — either way
  the child gets stdout **and** stderr, so F-303's property is the same;
- `proxy-<pid>.log` — one per stdio proxy (`configure_logging("proxy")`), which also
  attaches its handler to the ROOT logger (T-24809): a dependency's WARNING and above
  lands here and not on `logging.lastResort`'s stderr, whose pipe a client may not drain;
  `reader_gone.quiet_stderr()` (the proxy's first act) turns `lastResort` and
  `logging.raiseExceptions` off for that process, so a log directory or file that cannot
  be used loses the records instead of writing them to stderr.

Every MCP request is stamped with a **correlation id** at the one chokepoint every
tool passes through: `tool_registry.ToolRegistry.section_tool` wraps each tool with
`logging_setup.with_correlation_id`, and `CorrelationIdFilter` stamps it onto every
log line (with an INFO start/end pair per call). One id ties a request's log lines
together across the backend.

`DEVNULL` for a spawned backend is a **banned API** (it hid every backend crash); the
spawn path uses the logging redirect above. See the banned-API table in
`pyproject.toml`.

---

## 4. Environment configuration has ONE home

Every environment variable the tool reads goes through
`stealth_chrome_devtools_mcp.settings` — a typed pydantic `Settings(BaseSettings)`
model, read once via the process-cached `get_settings()`. It is the Python equivalent
of a strict schema for `.env`: typed coercion, and **loud rejection of unknown
`STEALTH_MCP_*` keys** (a typo fails at startup rather than being silently ignored).

That `.env` is `~/.stealth-mcp/.env`, never the cwd's. The backend is a shared
singleton and MCP clients launch it with cwd set to whatever project the user
opened, so a cwd-relative env file made this server read the *host project's*
application config — fatal under the strict schema (an ordinary `DATABASE_URL`
took the backend down for every connected session), and silently wrong when the
key happened to be one of ours (`PORT`, `DEBUG`, `SENTRY_DSN`). Scoping the file
to our own state dir is also what keeps `extra="forbid"` honest: it now guards a
file the operator wrote. `settings.py` is a leaf module and may not import the
package, so it recomputes the state-dir path that `embedded/backend_registry.py`'s
`STATE_DIR` canonically defines — the one deliberate duplication, commented at
both ends.

This replaced a scatter of ad-hoc `parse_bool_env` / `parse_float_env` /
`_parse_nonnegative_int_env` helpers with divergent truthiness rules (F-720/F-763).
`os.getenv` and `os.environ` are **banned APIs** repo-wide (see `pyproject.toml`
banned-api table) precisely so a second env-parsing path cannot grow back — the
canonical move to add a knob is *add a typed field to `Settings`*, not read the
environment directly. Application knobs live in the `STEALTH_MCP_*` namespace; a few
legacy unprefixed names (`BROWSER_*`, `CDP_*`, `PORT`, `DEBUG`, …) and host-detection
vars (`DISPLAY`, `USERNAME`, …) are read verbatim via `validation_alias` so no
operator's existing config breaks.

> There is **no** `env_utils.py` module. `settings.py` is the env home; any doc or
> mental model that expects a separate `env_utils` is stale.

---

## 5. The cloner subsystem: one engine, deliberate per-aspect transport

### 5.1 One canonical extraction engine

`stealth_chrome_devtools_mcp.embedded.cdp_element_cloner.CDPElementCloner` (singleton
`cdp_element_cloner`) is the **one** DOM-extraction engine. The former separate
engines were consolidated onto it (M5b): `element_cloner.py` and
`comprehensive_element_cloner.py` were **deleted**, and the two remaining cloner
modules are **thin adapters** that own only their delivery concern, not extraction:

- `file_based_element_cloner.FileBasedElementCloner` — writes each extraction to a
  file; it owns `output_dir` and nothing else, delegating every aspect to the engine
  through one `_extract_and_save` helper. (The class name is deliberately **KEPT**;
  it protects two `output_dir` tripwire tests. Do not "clean up" the name.)
- `progressive_element_cloner.ProgressiveElementCloner` — extracts once via the engine
  then serves `expand_*` slices from the cached result in `in_memory_storage`; it does
  no extraction of its own.

A change to *what* a clone captures belongs in `cdp_element_cloner`, never in an
adapter and never in one of the deleted modules.

### 5.2 Transport table — and why EVENTS must stay JS-eval

Each aspect uses a **fixed transport**, and this is load-bearing, not incidental:

| Aspect | Transport |
|---|---|
| `styles` | **CDP** (`CSS.getComputedStyleForNode` / `getMatchedStylesForNode`; result `method="cdp_direct"`) |
| `structure` | JS-eval (`extract_structure.js`) |
| `events` | **JS-eval** (`extract_events.js`) |
| `animations` | JS-eval (`extract_animations.js`) |
| `assets` | JS-eval (`extract_assets.js`) |
| `related_files` | JS-eval (`extract_related_files.js`) |

Only `styles` uses CDP; every other aspect is JS-eval (the browser-side scripts live
in `embedded/js/`). The composer `CDPElementCloner.extract_complete_element` fans out
to all six and gathers them.

**The events rationale must survive.** It is tempting to "purify" the engine to
all-CDP, but that would silently break event capture: CDP
`DOMDebugger.getEventListeners` sees **only** `addEventListener`-registered listeners.
It **misses inline `on*` handlers and framework/synthetic handlers** — React, for
instance, attaches **one** delegated root listener, so per-element handlers are
invisible to CDP. JS-eval reads what the page actually wired up, at **zero capability
loss**. This transport split is pinned by a test
(`tests/test_cloner_schemas.py::TestCanonicalEngine::test_transport_split_styles_cdp_others_js`
and `test_js_aspect_passes_dict_through`) so a future all-CDP refactor fails loudly.

> A legacy all-CDP composite, `extract_complete_element_cdp` (events via CDP
> `DOMDebugger.getEventListeners`), remains as a **distinct, explicitly-named tool**
> for callers who want the pure-CDP nested shape. It is not the canonical surface and
> the adapters do not use it — it is kept, not dead. The `extract_element_styles` /
> `extract_element_styles_cdp` twin-tool merge is deferred to Ph2 (see §10).

### 5.3 `clone_storage` (disk) is not the cloner engine (extraction)

Two subsystems share the word "clone" and must never be merged:

- `stealth_chrome_devtools_mcp.embedded.clone_storage` — the on-disk **profile/clone
  quota + GC** subsystem (named-profile storage, cap trimming, trash recovery). It is
  about *disk*.
- `CDPElementCloner` — the **DOM-extraction** engine. It is about *reading the page*.

The glossary pins both ("profile clone" vs "element clone"). A consolidation that
routed a cloner into `clone_storage` (or vice-versa) would be a category error.

---

## 6. Network capture is off by default and byte-bounded

Response **metadata** is always captured; response **bodies** are **opt-in**
(`STEALTH_MCP_NETWORK_CAPTURE_BODIES`, default `False`). When on, the body store is
byte-bounded, always:

- per-body cap **5 MiB** (`STEALTH_MCP_NETWORK_BODY_MAX_BYTES`) — an oversize body is
  dropped to `None`, metadata kept;
- total-store cap **128 MiB** (`STEALTH_MCP_NETWORK_BODY_STORE_MAX_BYTES`) with **FIFO
  eviction** of the oldest bodies until under cap.

Both caps are enforced at the single write chokepoint
`network_interceptor.NetworkInterceptor._store_response`. `0` on either cap means
unbounded.

The **request** store is bounded symmetrically (A3), so a long session cannot leak
memory through unbounded request retention:

- retained-count cap **10 000** (`STEALTH_MCP_NETWORK_REQUEST_MAX_COUNT`) with **FIFO
  eviction** of the oldest requests until under cap;
- per-`post_data` cap **5 MiB** (`STEALTH_MCP_NETWORK_POST_DATA_MAX_BYTES`) — an
  oversize `post_data` is dropped to `None`, the rest of the request metadata kept.

These are enforced at the single write chokepoint
`network_interceptor.NetworkInterceptor._store_request` (both the live capture path and
JSON import route through it). `0` on either cap means unbounded. All five knobs are
typed fields on `Settings` (§4) — not hand-rolled `os.getenv`.

**What is captured is the page's traffic, not the browser's** (F-803). Chrome emits
its own non-web requests on every launch — `chrome://new-tab-page/*`, extensions,
`devtools://`, error pages — which outnumbered the real page requests 24-to-1 in a
live 2.0.0 measurement. Requests whose URL uses a browser-internal scheme
(`chrome:`, `chrome-error:`, `chrome-extension:`, `chrome-native:`, `chrome-search:`,
`chrome-untrusted:`, `devtools:`, `about:`) are therefore **dropped at capture time**,
by the one predicate `network_interceptor.is_internal_url`. To debug the browser
itself, set `STEALTH_MCP_NETWORK_CAPTURE_INTERNAL_URLS=1` globally or pass
`set_network_capture_filters(capture_internal_urls=True)` for one instance — the same
per-instance-overrides-global vocabulary as `capture_bodies`, deliberately **not** a
second filter mechanism.

Each captured row's `resource_type` (`Document`, `XHR`, `Script`, …) is read off the
CDP event by the one helper `network_interceptor.resource_type_of`, which exists
because nodriver's generated dataclasses spell the field `type_`, not `type` — the
pre-fix `hasattr(event, "type")` probe was permanently False, so every row carried
`resource_type=None` and `list_network_requests(filter_type=…)` could never match
(F-803). `ResponseReceived` backfills the type when `RequestWillBeSent` omitted it.

---

## 7. Dynamic hooks are first-match-by-priority, not a chain

A CDP `Fetch.RequestPaused` disposition is **terminal** — exactly one disposition
(`continueRequest` / `continueResponse` / `failRequest` / `fulfillRequest`) resolves
each paused request. So `dynamic_hook_system.DynamicHookSystem` sorts matching hooks by
priority (ascending; lower number = higher priority, default `100`) and runs **only
the highest-priority match**. Lower-priority matches are **shadowed — they do not
run**. When more than one hook matches, a runtime WARNING names the winner and the
shadowed hooks. This is the *domain's* semantics (you cannot "chain" a terminal
disposition), not a bug — do not rewrite it into a middleware chain.

---

## 8. The ONE import convention

- Every intra-package import uses the **absolute-from-package** form:
  `from stealth_chrome_devtools_mcp.embedded.X import Y`. Relative imports are banned
  (`pyproject.toml` `ban-relative-imports = "all"`).
- **No module under `embedded/` may import `server`.** `server.py` is loaded as
  `__main__` via `runpy.run_path(run_name="__main__")` from the top-level
  `stealth_chrome_devtools_mcp.server` shim; an embedded module importing `server`
  would trigger a **double registration** of every tool under runpy. Helpers that need
  the browser manager take it as an **argument** (e.g. `tool_errors._require_tab`),
  which is exactly why the error helpers live in a leaf module.
- **The section-module corollary: a module that holds tool bodies must not register
  them either.** The rule above forbids importing `server`; this one forbids the thing
  the import would have been for. The 102 bodies live in `embedded/tool_sections/*.py`,
  and every one of those modules is a plain module — imported **once** per process,
  into one `sys.modules` entry. `embedded/server.py` is not: its body runs up to three
  times (canonical import, bare-name `spec_from_file_location` load, `runpy` `__main__`),
  building a fresh `FastMCP` app each time. So a `@section_tool(...)` at a section
  module's own scope would run on the FIRST of those executions and never again,
  registering into that app and leaving the runpy `__main__` load — the one that actually
  serves — with **zero** tools. That failure is invisible to the 102-count tripwire,
  because `SECTION_TOOLS` lives in `tool_registry.py` and is shared: it would still say
  102 (see `tests/test_tool_module_reload.py`, which asserts per-identity app counts for
  exactly this reason). Registration is therefore **driven from `server.py`'s module
  body** by a four-line binding loop over `SECTION_MODULES`, so each execution registers
  into its own `mcp` and binds all 102 names into its own namespace. A section module
  exports only `SECTION` and `TOOLS`, imports no `mcp`/`registry`/`server`, and resolves
  every singleton as `rt.<name>` against `embedded/tool_runtime.py` at call time (an
  import-time `from ... import browser_manager` would create a second patchable home and
  silently defeat `tests/conftest.py`'s `patched_server`). All three properties are
  enforced by AST in `tests/test_tool_sections_contract.py`.
- There is **exactly one** sanctioned `sys.path` shim (`embedded/__init__.py`, which
  puts `embedded/` on the path). Do not add a second `sys.path` insert anywhere.

---

## 9. The ONE error convention

Tools report failure by **raising** a typed error — `tool_errors.ToolError` (or
`tool_errors.InstanceNotFoundError`) — not by hand-rolling a `{"success": False, …}`
dict on every tool (M4-A1; ~40 raise sites). Success helpers **return values**. The
guard helpers `tool_errors._require_tab` / `_require_browser` raise on a missing
instance and take `browser_manager` as a parameter (so the leaf module never imports
`server`).

**`CallerError` (T-9185).** One `ToolError` subclass says "the CALLER's own input is
wrong" — a script that throws, a URL that will not load, JSON that does not parse, a
parameter of the wrong shape. The client receives the same error text; what changes is
Sentry, where `expected_events`' `caller-error` class drops it by type whatever it was
raised over. `error-convention` cannot, because it tolerates only our own and budget
links under a `ToolError` (a `ToolError` over an `AttributeError` is a bug to read), and
a caller's refusal is often raised with the caller's own failure in flight. Raise it
only where the cause is the caller's input; a browser, page or product failure stays a
plain `ToolError` and stays a Sentry issue. It is never subclassed. Trade-off, taken
deliberately: `cdp_params.typed` converts `TypeError`, `KeyError`, `AttributeError` and
`ValueError` (`_SHAPE_ERRORS`) raised while building the caller's params, and
`build_cdp_call` converts `TypeError` only, so a bug of ours in `_coerce` or in nodriver's
`from_json` on a valid value is dropped too; the caller's params are the overwhelmingly
likely cause and the message still reaches them. The dynamic-hook tools raise it too:
`create_dynamic_hook`'s validator (T-9184) and an unknown hook id or unusable simple-hook
input. The catch-alls that turned a bug of ours into such a refusal are closed. Two in
the layers below (T-9431): `hook_learning_system.validate_hook_function` guards only
`ast.parse`, against `SyntaxError`, `ValueError`, `RecursionError` and `MemoryError` (what
a caller's text provokes, measured on 3.11-3.14), so a bug of ours in its AST walk
propagates; and `DynamicHookSystem.remove_hook` no longer catches, so False means only
"not found". And the tool layer (T-9464): `dynamic_hook_ai_interface.py` has no
`except Exception`, so a bug of ours behind any of the ten dynamic-hook tools that used to
answer `{"success": False, "error": ...}` reaches the client as that exception and not as
a dict. No dynamic-hook tool is a KEEP contract below.

**Named KEEP contracts** — here the returned dict/value *is* the contract; converting
it to a raise would be the defect:

- result-envelope success dicts: `execute_script`, `create_python_binding`
  (the `{"success": …, "result"/"error": …}` shape a caller destructures);
- the diagnostic dict: `validate_browser_environment_tool`;
- input-validation value-returns: `expand_children`'s bad-arg paths (pinned by
  `test_tool_errors.py::test_expand_children_invalid_arg_returns_error_dict`);
- embedded failure RECORDS inside a payload the caller asked for — not tool returns:
  `cdp_element_cloner.extract_complete_element`'s per-aspect isolation (a failed
  aspect is embedded so the other five still land) and `_get_element_html`'s
  sub-field degradation. Both are named in
  `test_cloner_error_convention.py::KEEP_EMBEDDED_ERROR_RECORDS`, which is also the
  AST gate that keeps every OTHER cloner site on the raise;
- deliberate resilience/fallbacks: `query_elements` (loop resilience),
  `get_response_content` (base64 alternative / nullable), `get_instance_state`
  (blessed partial), `clear_debug_view` (bool), `export_debug_logs` (guidance string).

If you are adding a tool, the default is *raise `ToolError` on failure, return the
value on success*. Reach for a dict only to join one of the KEEP families above, and
say so.

**F-858 (the cloner sweep).** The cloner subsystem was the last block still on the
retired shape: 29 `return {"error": ...}` sites across the engine, the progressive
adapter and the to-file adapter. All now raise, with message text byte-preserved.
Two consequences worth knowing before you touch it:

* **Per-aspect isolation did not change home.** `extract_complete_element` already
  gathered with `return_exceptions=True`, so an aspect that RAISES lands in exactly
  the record an aspect that RETURNED an error dict used to land in. There is one
  isolation mechanism, not two.
* **`clone_element_to_file` lost its KEEP.** Its bad-arg path returned
  `{"error": "Invalid extraction_options JSON"}` while its sibling
  `clone_element_complete` — same argument, same `json.loads`, same failure —
  raised. One question, two answers, is convention 4's defect; it raises now.
  `expand_children` keeps its KEEP because a test, not just this list, pins it.

---

## 10. Known-debt ledger

Recorded, **not fixed** here — each line quotes the disposition already in the audit
record so it is traceable, not re-derived. These are the deliberate "not yet" seams;
if you touch one of these files, this is the split/cleanup that is *expected but not
owed* by your change.

| Item | Debt (recorded disposition) |
|---|---|
| **F-740** | `singleton.py` is really `backend_lifecycle` + `stdio_proxy`; split deferred to a post-M2 wave (sequence-critical — several plans edit this file serially). Severity High. |
| **F-702** | `BrowserManager` wants a 6-concern split (M4-Ph2 era). |
| **F-703** | `DebugLogger` hides a serialization engine; extract in a wave-4 cleanup. |
| **F-603** | the `_with_cdp_timeout` timeout-preamble idiom is duplicated across modules; only the `server.py` half consolidated in M4 — cross-module dedup remains. |
| **F-106** | deeper `spawn_browser` decomposition beyond the M13 seam. |
| **M4-Ph2** | full per-section `server.py` split + the deferred tool renames **F-760** (verb taxonomy), **F-743** (exec-family), **F-744 remainder**, and the `extract_element_styles` / `extract_element_styles_cdp` twin-tool merge (both route to the same engine CDP method post-M5b). |
| **F-606** | hook `matches()` re-parses its expression each call — no compile cache. OPEN. |
| **F-765** | a `poll_until` helper to fold repeated polling loops. OPEN. |
| **M1 probe-body dedup** | `_backend_http_ready` deliberately copies ~10 lines of the `initialize` probe body to stay disjoint from M3-owned code; one shared probe body in `singleton` is a future cleanup. |
| **M11b DI seam** | a general factory/DI seam for the import-time singletons (F-125 remainder) is deferred; M11a removed only `process_cleanup`'s import-time side effects. |
| **F-509 A2** | cold-start lock **losers** commit to their own `_select_backend_port` result; behind a foreign squatter the winner's `_free_port()` pick differs, so a loser polls a port nothing will bind for the full `BACKEND_READY_TIMEOUT` (120 s) before self-healing. Recorded in `TRIAGE_final-review_to_plan_RELEASE.md` A2 (singleton.py, MED). Fix shape: losers re-read the record after the lock resolves, or serialize port choice under the lock. OPEN. |
| **F-809** | a clean POSIX shutdown emits ERROR logs, so every graceful stop ships Sentry events (`STEALTH-CHROME-DEVTOOLS-MCP-1J`, `-1H`). Two independent causes: `ProcessCleanup._signal_handler` **replaces** uvicorn's `handle_exit` rather than coexisting with it (both use `signal.signal`, ours installs second), so `sys.exit(0)` erupts inside the running loop and the lifespan/session tasks unwind abnormally; and FastMCP (2.11.2, and still 2.14.7) hard-codes `timeout_graceful_shutdown: 0`, where `asyncio.wait_for(coro, 0)` **always** raises, so uvicorn logs "Cancel N running task(s)" on every graceful HTTP stop regardless. Fix shape: clean up, then hand the signal back to the host server, plus a real grace budget under singleton's 5 s terminate→kill window. Windows is unaffected (`TerminateProcess` runs no handler). OPEN. |
| **F-810** | desktop delegation is **Windows-only**. A Linux/macOS backend with no desktop of its own still refuses a headed spawn; there is no `sudo -u`/`launchctl asuser` equivalent path, and no login-time autostart installer. The scheduled task is one-shot and torn down in a `finally`, but a hard-killed backend can still leave `stealth-mcp-launch-<uuid>` behind — nothing sweeps stale ones. OPEN. |
| **F-811** | the exhaustion hint makes the symptom legible; it does not make it stop. Why parallel agent fleets leave hundreds of orphaned Chrome processes, and whether backend cold-start contention (45 `backend-*.log` files in one day, 9 backends dying at boot inside 26 minutes) is a separate defect, are unanswered. Two accepted residuals: the hint is appended per attempt at `browser_manager`'s S1, so a spawn that exhausts all three `server.py` retries can carry it up to three times in the joined message (de-duplicating means editing `server.py` at its 3401 cap; a seedless disposable clone stopped after its first failure until T-11911, and now retries like a seeded one, so it too can carry the hint three times); and the same signal is deliberately NOT surfaced on the *success* path as a `spawn_diagnostics` field, which would warn an agent *before* the failure but costs a process-table walk on every spawn and also touches `server.py`. OPEN. |
| **`_PROTECTED_CLONE_DIRS` lifetime** | `clone_storage._protect_clone_dir` shields an in-flight clone from the cap sweep, but protection is released only on a clean `close_instance`; a spawn that dies between `_protect_` and its instance record leaks a permanently sweep-exempt entry in a process-global set. Bounded and small, never audited. OPEN. |
| **`PORT_FILE` vestige** | `server.port` is written by `singleton` and cleared by `stop_backend`, with **no reader anywhere in `src/`**. Now that `backend_registry` owns the record, deleting it is a one-line removal plus the test fixtures that redirect it. OPEN. |
| **Proxy-side `debug_logger` records reach no file** | `debug_logger` emits to the `stealth.backend` logger; `logging_setup.configure_logging(role)` attaches a handler only to `stealth.<role>` with `propagate = False`. In a stdio-proxy process only `stealth.proxy` is wired, so every `debug_logger` warning raised proxy-side is discarded. F-808 made this load-bearing: `display_context`'s "session probe refused / raised → unverified" warnings fire in the proxy, exactly where an operator would look to explain an invisible spawn. PARTLY CLOSED by T-24809: the proxy's root logger now carries the same file handler, so these records reach `proxy-<pid>.log` at WARNING and above; INFO and below (`debug_logger.log_info`/`log_debug`) still do not. |
| **Handled `ToolError`s ship to Sentry at full volume** | `debug_logger.log_error` emits `_backend_logger.error(...)` **unconditionally and un-deduped** (deliberate, F-182/F-204: the durable file must have every occurrence), and `observability.py` installs `LoggingIntegration(event_level=logging.ERROR)`. So an ordinary user-side error becomes a Sentry event per occurrence — Sentry issue `STEALTH-CHROME-DEVTOOLS-MCP-P` is **132 events from a single user-script `SyntaxError`**. The durable-file requirement and the Sentry volume want different gates; today there is one. OPEN. |
| **WebSocket 404 in `window_sizing.apply_and_measure`** | Post-launch measurement raised a WebSocket-404 on a teammate machine (Sentry `STEALTH-CHROME-DEVTOOLS-MCP-1E`, **one event**, not reproduced). Measurement is already guarded — it degrades to `measured: false` rather than failing the spawn — so the visible cost is a spawn that reports an unmeasured size. Root cause unknown; too thin to act on. OPEN. |

**Not debt (delivered):** the F-104 error-envelope sweep (M10b) was **delivered** via
M4-Ph1 Amendment A1 and is **closed** — it is intentionally absent from this ledger.
Recording it would be a false claim.
