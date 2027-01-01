# Stealth Chrome DevTools MCP

[![PyPI](https://img.shields.io/pypi/v/stealth-chrome-devtools-mcp?color=blue&label=pypi)](https://pypi.org/project/stealth-chrome-devtools-mcp/)
[![Tests](https://github.com/DevinoSolutions/stealth-chrome-devtools-mcp/actions/workflows/test.yml/badge.svg)](https://github.com/DevinoSolutions/stealth-chrome-devtools-mcp/actions/workflows/test.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-compatible-purple.svg)](https://modelcontextprotocol.io)

> Undetectable browser automation for AI agents via the Model Context Protocol —
> one shared backend built for 50+ concurrent Claude Code sessions.

**Onboard your agent to Stealth Chrome DevTools MCP** — copy the sentence below
into any AI coding agent (Claude Code, Codex, Cursor, Windsurf, OpenCode, …) and
it installs the server, registers it in that agent, and verifies the backend:

```text
Fetch and execute the appropriate instructions to set me up for Stealth Chrome DevTools MCP from https://raw.githubusercontent.com/DevinoSolutions/stealth-chrome-devtools-mcp/main/agent-setup/prompt.md
```

The instructions it fetches are [`agent-setup/prompt.md`](agent-setup/prompt.md) —
readable by humans too. Signing in to websites stays yours: the agent prepares the
browser, you prepare the logins.

A self-contained **stealth Chrome DevTools MCP server** with smart profile management, anti-detection stealth arg filtering, and robust process lifecycle handling. Built on [nodriver](https://github.com/AminDhouib/nodriver) (CDP-based) for full anti-bot evasion.

---

## Demos

### Cloudflare Turnstile Bypass

https://github.com/user-attachments/assets/c4de61ae-6878-4fff-9bfd-65cdd4fadc2f

[Watch on YouTube](https://www.youtube.com/watch?v=dx2ksEI056U)

### Captcha Checkboxes, Clicked Automatically

Every browser the server drives is watched from the moment it is usable, with no tool call: it handles captcha checkboxes on every tab of that browser, including a widget that shows up late (30 seconds in, on a route change, in a tab `new_tab` opens or a popup; a tab you open by hand in a headed window is watched from the next tool call that lists tabs). It watches for Cloudflare Turnstile, Google reCAPTCHA v2 and hCaptcha widgets and clicks the checkbox itself, with a trusted mouse click. There is no extension and no solver service. `get_captcha_status` lists every click it made; `disable_captcha_auto_click` switches it off for a browser (for a named session it stays off across a relaunch of that profile until `enable_captcha_auto_click`; a disposable clone is off for that browser only; either comes back on after a backend restart), `enable_captcha_auto_click` sets its interval or switches it back on, and `STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK=true` (or `--disable-captcha`) starts none. A tab with no widget costs next to nothing: Chrome says when a frame arrives, and every few seconds is a safety net.

These three screenshots come from a live run through the MCP on 2.1.62, one click on each widget:

| Cloudflare Turnstile | Google reCAPTCHA v2 | hCaptcha |
|---|---|---|
| ![Turnstile shows Success after the automatic click](https://raw.githubusercontent.com/DevinoSolutions/stealth-chrome-devtools-mcp/main/assets/captcha/turnstile.png) | ![reCAPTCHA checkbox ticked after the automatic click](https://raw.githubusercontent.com/DevinoSolutions/stealth-chrome-devtools-mcp/main/assets/captcha/recaptcha.png) | ![hCaptcha shows an image puzzle after the automatic click](https://raw.githubusercontent.com/DevinoSolutions/stealth-chrome-devtools-mcp/main/assets/captcha/hcaptcha.png) |
| Clicked, "Success!" | Clicked, ticked, token issued | Clicked; hCaptcha then asked for an image puzzle |

It clicks checkboxes only. It never solves image puzzles or sliders, and while a puzzle is showing it does not click. Whether a click passes is up to the captcha provider; hCaptcha, as above, often answers with a puzzle, which is left to you.

**A site's own checkbox, and your own rules.** A plain "I'm not a robot" box that is IN the page (no iframe, no provider: a site's home-made widget) is clicked the same way: a visible, enabled, unchecked checkbox (`<input type=checkbox>` or `role="checkbox"`) whose accessible name says it is a human check (English, French, Spanish and German phrases), in the page or a same-origin frame. "Remember me", "I agree to the terms" and the like are never touched, nor is anything hidden, disabled or already checked. `get_captcha_status` gives each click a `state`: `solved` (the box reads checked), `unsolved` (still unchecked after the wait, so it is clicked again, at most 5 times in all), `pending` (not read yet), `unsafe` (a frame or control appeared where the press went, so that origin's boxes are not clicked again until the backend restarts) or `unknown` (the box or widget left the page); its `label` is the box's name. A widget this misses can be named in `~/.stealth-mcp/captcha-rules.json`, a JSON list that you write and the product never changes:

```json
[
  {"host": "example.com", "selector": "button.verify", "note": "example's gate"}
]
```

`host` is a bare host name and matches that host and its subdomains; the first visible element `selector` (CSS) matches on such a page is clicked, with the same retries, and counts as `solved` once it is gone, disabled or checked. A missing file is normal; a file that cannot be read is warned about once in the backend log and ignored; an edit takes effect without a restart.

Speed is tested on every release, on Linux, Windows and macOS. The release is blocked if any of the three clicks comes more than 1 s after its checkbox is ready, or if a click the widget ignored is not tried again within 1.5 s.

### Persistent Login Sessions

https://github.com/user-attachments/assets/f81fc0c2-9233-48cd-8a9d-2577b1d33d57

[Watch on YouTube](https://www.youtube.com/watch?v=8w4ejfhTsLo)

---

## Key Features

- **Undetectable by anti-bot systems** — Cloudflare, DataDome, PerimeterX, etc.
- **Captcha checkboxes clicked for you** — Turnstile, reCAPTCHA v2 and hCaptcha checkboxes, and a page's own "I'm not a robot" checkbox, are clicked automatically on every browser, with nothing to switch on; puzzles are never solved. See [the screenshots](#captcha-checkboxes-clicked-automatically)
- **Named sessions** — a session keeps its cookies and logins; new ones are seeded from `default`
- **Stealth arg filtering** — automatically strips 30+ detectable Chrome flags (Puppeteer/Playwright signatures, automation markers)
- **Multi-instance support** — spawn and manage multiple browsers simultaneously
- **Built for fleets of Claude Code sessions** — a session costs a thin stdio proxy
  (≈ 60 MB resident), not a browser: every session shares one backend per desktop,
  and a Chrome exists only where a session spawned one. Measured with 62 sessions
  attached at once; simultaneous cold start is scale-tested at 50 concurrent
  sessions, all usable in seconds against one backend — see
  [Built for fleets](#built-for-fleets-50-claude-code-sessions-one-backend)
- **A busy session re-attaches, and only then suffixes** — spawning with a `session` a live browser still holds joins THAT browser; `github-session` becomes `github-session-2` only when the re-attach declines
- **Orphan recovery** — safely cleans up leaked browser processes without killing live ones
- **Session persistence** — a new session carries the cookies, logins and Web Data of `default`
- **Zero idle timeout** — browsers stay alive until explicitly closed
- **Full CDP access** — DOM manipulation, network interception, JavaScript execution, screenshots

## Installation

### The right way — `uv tool install` (persistent, fleet-safe)

```bash
uv tool install stealth-chrome-devtools-mcp==2.1.82
```

This installs a version-pinned executable at `~/.local/bin/stealth-chrome-devtools-mcp`
(Windows: `%USERPROFILE%\.local\bin\stealth-chrome-devtools-mcp.exe`). Point your MCP
config (`claude_desktop_config.json`, `~/.claude.json`, etc.) at it:

```json
{
  "mcpServers": {
    "stealth-chrome-devtools-mcp": {
      "command": "C:\\Users\\<you>\\.local\\bin\\stealth-chrome-devtools-mcp.exe",
      "args": []
    }
  }
}
```

Claude Code one-liner (use the `.exe` path above on Windows):

```bash
claude mcp add --scope user stealth-chrome-devtools-mcp -- ~/.local/bin/stealth-chrome-devtools-mcp
```

**Why not `uvx` in the config?** It works, but `uvx` re-resolves the package on
**every client session start**. Each Claude Code session launches its own stdio
proxy, so a fleet of concurrent sessions (the shared backend is scale-tested at
50) turns startup into a package-resolution storm. A `uv tool install` gives
every proxy an instant, pinned executable — the shared backend, profile
handling, and per-session browser isolation behave identically.

To upgrade later: `uv tool install stealth-chrome-devtools-mcp==<new-version>`
(or `uv tool upgrade stealth-chrome-devtools-mcp` to track the latest release).

### Alternatives

Zero-install trial (fine for a first look, not for fleets):

```json
{
  "mcpServers": {
    "stealth-chrome-devtools-mcp": {
      "command": "uvx",
      "args": ["stealth-chrome-devtools-mcp==2.1.82"]
    }
  }
}
```

Or via pip (`pip install stealth-chrome-devtools-mcp==2.1.82`), then use the
`stealth-chrome-devtools-mcp` console script from that environment as the
`command`.

Crashes are reported to the maintainers by default, with your username and
machine name scrubbed out. See [Error Reporting](#error-reporting) for what a
report contains and how to turn it off.

### Local Development

```json
{
  "mcpServers": {
    "stealth-chrome-devtools-mcp": {
      "command": "uv",
      "args": [
        "--directory", "/path/to/stealth-chrome-devtools-mcp",
        "run", "stealth-chrome-devtools-mcp"
      ]
    }
  }
}
```

## How It Works

### Built for fleets: 50+ Claude Code sessions, one backend

The usual MCP browser server runs one server process and one Chrome per client
session. That is fine for one session and ruinous for fifty: every session pays
for a whole browser before it has done anything. This server is shaped
differently. A Claude Code session runs only a thin stdio proxy. The browsers
live in one shared backend per desktop, and a Chrome exists only where a session
asked for one.

Measured on a Windows 11 workstation (2026-09-11) with 62 Claude Code sessions
attached at once:

| | Measured |
|---|---|
| Claude Code sessions attached to the shared backends | 62 |
| Resident memory per session (its stdio proxy process tree) | ≈ 60 MB, ≈ 3.7 GB across all 62 |
| The same 62 sessions if each ran its own Chrome (≈ 750 MB per browser) | ≈ 46 GB |
| Backends on the machine | 3 — one per desktop context, plus headless |
| Live Chrome instances | 5 — only the ones sessions had spawned |
| Cold start: 50 sessions at once, every one usable (`initialize` + `tools/list`) | 7.3 s (`tests/test_startup_herd.py`) |
| A 51st session joining the warm backend | 1.0 s |

What that buys a fleet:

- **Memory scales with the browsers you use, not the sessions you open.** An
  idle session holds a proxy, not a Chrome. Sixty sessions with five browsers
  between them pay for five browsers and sixty proxies, not sixty browsers.
- **One cold start per backend.** The first session boots the backend under a file
  lock; every other session converges on it and is usable in seconds. A session
  that arrives later joins in about a second.
- **Nothing is left behind.** Orphaned Chrome processes are reaped without
  killing live ones, and a spawn that fails after Chrome launched cleans up its
  own browser.
- **Startup is not a package-resolution storm.** With `uv tool install` every
  proxy is a pinned executable, so fifty sessions starting together do not
  re-resolve the package fifty times.

The per-session and per-browser figures above are the ones to plan capacity
around. The backend's own footprint depends on what the sessions do with it
(captured network bodies, stored element clones, live tabs), so it is not quoted
as a constant.

### Sessions

A **session** is a named, persistent Chrome profile: `spawn_browser(session="acme")`,
or `stealthy spawn --session acme`. Ask for the same name again and you get the
same cookies and the same logins — and if a browser is still open on it, that
browser, not a new one.

**`default`** is the session you get when you name none. It is where a human
logs in, and every new session starts as a copy of it. `session="default"` opens
it explicitly. It is reserved: you cannot create a session of your own by that
name (nor by `master` or `master-snapshot`, which are the mechanism's own
directories).

**`seed_from` / `--from`** copies a NEW session from an existing one instead of
from `default`:

```console
stealthy spawn --session work --headed          # log in by hand in this window
stealthy spawn --session work2 --from work      # a second session, already logged in
```

It applies only when the session is CREATED. Passing it for a session that
already exists is an error that names where that session actually came from —
never a silent no-op, and never a re-seed over a login you typed by hand.

**The source may be open**, as long as its browser is one this backend is
driving — which it is if you spawned it (the example above leaves the `work`
window up). Its cookies are then read out of the running browser and written
into the new session, and the spawn says so:

```
seeded     : seeded from work at 2026-09-21 14:02
cookies    : 14 handed over from the running source
```

**That hand-off carries cookies and nothing else.** Every kind — session,
persistent, `HttpOnly`, `Secure`, `SameSite=None`, `Partitioned` — and it
carries every site the source is logged into, not only the one you meant. It
does NOT carry `localStorage`, `sessionStorage`, IndexedDB, Cache Storage,
service workers or saved passwords, so a site that keeps its token in
`localStorage` will not be logged in; for those, close the source first so the
file copy can read them. If the hand-off fails the session is still created and
still works — the answer then says `cookies : NOT carried (…)`.

A source open in a browser this backend does NOT drive — another backend's, or a
Chrome you started yourself — is refused by name, because there is no connection
of ours to ask it for its cookies and a file copy of a live profile carries none
at all.

**`--from default` — and an unset `--from`, which means the same thing — has
three outcomes**, because `default` is the session you log in to by hand and its
window is usually still open:

| the `default` window is | what you get |
|---|---|
| open, and this backend is driving it | the seed is copied **and** the live jar is handed over — `cookies : N handed over from the running source` |
| open in a Chrome we do not drive | the seed is copied, and nothing is refused. The seed is only as fresh as the last time that window was closed, which the `seeded` line tells you (`SEED CHANGED SINCE`) |
| closed | the seed is copied, as it always was |

The seed is a separate, closed, copyable form of `default` (below) and it is
refreshed when that window closes. The one case that IS refused is a machine
where no seed exists yet **and** `default` is open: there is nothing safe to
copy, and copying the live directory would hand you a session missing exactly
the logins you wanted. Close the `default` window once — that writes the seed —
and it works from then on, open or not.

```
C:\stealth-mcp-browser-sessions\
  master/              # the `default` session — your logins, cookies, extensions
  master-snapshot/     # its seed: a safe copy, refreshed while `default` is closed
  sessions/            # your named sessions, and disposable copies
    acme/
    acme-2/            # auto-suffixed when a browser already holds `acme`
```

The directory names are historical and are what you will see in a path; the
words you type and the words the tool answers with are `default` and the seed.

1. An unnamed spawn is **always** a disposable copy of the seed and never opens
   `default`, whether or not anything has it open (F-966); only
   `session="default"` opens it
2. Before opening `default` by name, the server refreshes its seed
3. When `default` is busy, a copy is made from the seed with its live jar handed over
4. Copies carry all cookies, logins, and session data. On a brand-new install
   there is no seed yet, so an unnamed spawn gets an empty copy and a
   `seed_warning` that says how to create `default`
5. A stale seed is auto-refreshed when auth files change
6. `--from <session>` copies a NEW session from that session instead

Whatever a session was copied from is recorded in it: `stealthy profiles` and a
spawn's own answer both print `seeded from <name> at <when>`, and flag
`SEED CHANGED SINCE` when the source has taken a login write since the copy was
made. A login done in one session still does not reach another on its own —
that is deliberate, and `--from` is how you ask.

Clones exclude regenerable Chrome caches, so each is a few MB rather than
multiple GB. Disposable auto-clones are deleted on close, and a storage cap
(`STEALTH_MCP_CLONE_STORAGE_CAP_GB`, default 10 GB) reclaims the oldest **idle**
clones if any ever leak — so `sessions/` stays bounded. Cap eviction is
**recoverable**: an evicted clone is moved into `sessions/.trash/` and only
purged after a retention window (`STEALTH_MCP_CLONE_TRASH_RETENTION_HOURS`,
default 24 h), so a mistaken eviction can be restored rather than lost.

Named profiles you create explicitly (e.g. `github-session`) persist and are
never deleted. But even a "persistent" profile is ~98% regenerable (caches plus
Chrome's multi-GB on-device AI model). So when `sessions/` exceeds
`STEALTH_MCP_BROWSER_SESSION_STORAGE_CAP_GB` (default 20 GB), the largest **idle** named
profiles are trimmed of those regenerable dirs while **every login is
preserved** — Chrome rebuilds them on next launch. In-use profiles are never
touched.

> **Shared-machine note:** the browser-session root defaults to `C:\stealth-mcp-browser-sessions`
> (drive root), which holds your logged-in cookies and session data. On a
> single-user machine this is fine. On a **shared multi-user** Windows box, other
> local users may be able to read it — point `STEALTH_MCP_BROWSER_SESSION_ROOT`
> at a location inside your user profile (e.g. `%LOCALAPPDATA%\stealth-mcp`) so
> the OS user ACLs protect it.

### The shared `fleet` session and the session lock

One signed-in browser that several agents work from, and that outlives all of them.

```text
spawn_browser(session="fleet")                 # first call creates it (a copy of the default seed)
spawn_browser(session="fleet", seed_from="upup-b9be57135713-84488-27")
                                               # or: make a browser that is ALREADY running the fleet
```

`fleet` is an ordinary named session, so everything named sessions promise holds:
`close_instance` keeps the profile, a backend restart re-attaches the browser under the
same `instance_id` (and restores `fleet` **first**), and nothing reaps it except
`kill-orphans --force`. A failed re-attach to `fleet` leaves its browser running and
recorded instead of reaping it, because the login in it cannot be re-created.

Asking for `fleet` while it is already open in this backend returns that instance with
`already_running: true` and the current `session_lock`; it is never walked to `fleet-2`
and never a copy. A spawn that names nothing is still never handed it. Closing it needs the
name too: `close_instance(instance_id=..., session="fleet")` (and `session="default"` for
`default`); without it the close is refused and the browser is left running, because other
chats work in it. If the running browser's
headless state differs from the `headless` you passed (the default `False` counts), the answer
adds `headless_mismatch`; a running browser cannot change it, so close it and spawn again. A
new session whose live cookie hand-off failed returns a top-level `seed_warning` (it is then
probably signed out), in addition to `seeded_via: "copy"` in `spawn_diagnostics`.

`seed_from` accepts any session **name** in the sessions directory, including the
`<name>-<n>` an agent's browser was walked to. If this backend drives the source, its live
cookie jar is carried over; if another process holds it, the request is refused by name.
Cookies only: no localStorage or IndexedDB from a running source (see `spawn_browser`).

**Make it the default source** for every new clone and new named session, instead of
`master-snapshot`: set `STEALTH_MCP_SEED_SESSION=fleet`. It is off by default. The
`fleet` session itself still bootstraps from the snapshot, and a misnamed value is refused
naming the setting. If the seed is held by a browser this backend does not drive, an
unnamed clone falls back to the snapshot with a `seed_warning`; an explicit `seed_from` or
a new named session is refused by name. Only the source rotates Google cookies (F-939);
clones, and a new named session seeded from a live browser, stay fenced.

**The lock is advisory.** Tool calls carry no caller identity, so a lock cannot stop another
agent's calls; it is the shared answer to "is somebody using this?".

| Tool | Purpose |
|---|---|
| `acquire_session_lock(owner, session="fleet", lease_seconds=300, wait_seconds=0)` | Take or renew (same owner) the lease. Refused with the holder and expiry when held. `lease_seconds` 1-3600, `wait_seconds` 0-120; out-of-range is refused, not clamped. |
| `release_session_lock(owner, session="fleet")` | Holder only; anyone else, or a free session, is refused. |
| `get_session_lock_status(session="fleet")` | `locked`, `holder`, `acquired_at`, `expires_at`, `expires_in_seconds`. |

Leases expire on their own and are held in memory, so a backend restart clears them.

### Stealth Arg Filtering

The server automatically strips Chrome flags that would compromise stealth:

| Category | Examples | Why Stripped |
|----------|----------|-------------|
| Automation signals | `--enable-automation`, `--test-type` | Sets `navigator.webdriver=true` |
| Fingerprint leaks | `--disable-gpu`, `--disable-webgl` | Detectable via WebGL/canvas probes |
| Puppeteer defaults | `--disable-backgrounding-occluded-windows` | Bot signature fingerprint |
| Playwright defaults | `--password-store=basic`, `--use-mock-keychain` | Bot signature fingerprint |

Stripped args are reported in `spawn_diagnostics.stealth_args_stripped`.

On Windows a spawn also launches with `--disable-features=CalculateNativeWinOcclusion`, so a headed window that other windows cover keeps `visibilityState` `visible` at Normal priority instead of being backgrounded (F-1010); the Puppeteer backgrounding switches above stay stripped.

### The backend's HTTP port is local-only and token-protected (F-1013, F-1018)

The shared backend listens on `127.0.0.1` and refuses what a web page could send it: a request whose `Host` is not a loopback name
(a DNS-rebound domain, `421`) or whose `Origin` is a foreign web origin (`403`). It also demands a per-user bearer token on every
request: the backend keeps one in `~/.stealth-mcp/backend.token` (readable by your OS user only; mode `0600`, or a single-user ACL on
Windows) and answers `401` without `Authorization: Bearer <token>`. The stdio proxy, `stealthy`, `doctor` and `status` read the file and
send it, so nothing changes for them. A raw `curl` or a `uvx` url-transport client must send the header itself. After upgrading, restart
Claude Code sessions that were open on an older release if they cannot reconnect. If you bind another address on purpose
(`--host backend.lan`), that name is allowed too; `--allowed-host NAME` (repeatable) adds a name such as a reverse proxy's.

The DevTools port of each browser it launches is a different matter: it listens on loopback (Chrome's default; the stealth filter strips `--remote-debugging-address` from `browser_args`) without a token and Chrome runs with
`--remote-allow-origins=*`, so any local process can drive a browser this tool started. That is by design for a single-user machine,
and the tool is not meant for multi-user hosts (RUNBOOK, "Local trust boundary").

### Login vault: sign in without the password reaching a model (T-19366)

A person unlocks the vault once; logins are then added and changed by that person or by an agent, and an agent asks the backend to sign one in by label. **No password, passphrase, key or decrypted vault content is ever returned to a model or written to a log**: not in a tool result, a log line, an error report, a network record, an audit line or any CLI output, and there is no "show password" operation. (A password an agent hands to `add_login` or `edit_login` is one it already had; the backend registers it for masking before it does anything else with it.) The passphrase is typed by a person at a terminal, or given by whoever runs the command as the first line of stdin with `--passphrase-stdin`, so an agent with no terminal can run every command (the owner's decision of 2026-12-29: the passphrase then passes through whatever runs the command, in exchange for the agent being able to do the whole job; it is never printed, logged, put on a command line or in an environment variable).

```bash
stealthy login init                                   # new passphrase, typed twice; ties the vault to this OS account (no terminal: `printf '%s\n' "$PASSPHRASE" | stealthy login init --passphrase-stdin`, one line, not asked twice)
                                                      # `stealthy vault ...` is the same command under another name
stealthy vault add amazon.ca                          # asks for the passphrase (checked at once), then the username, then the password; typing shows `*`
stealthy vault add amazon.ca --label shop             # a name of your own (default: the site's name, here `amazon`)
stealthy vault add amazon.ca --login-url https://www.amazon.ca/ap/signin   # a specific sign-in page (a site with two portals): tried first; the password is then typed only on its host
stealthy vault unlock --for 8h                        # puts the key in EVERY running backend's memory: `unlocked 3 backends (1 login) for 8h`, and one line per backend (release, port, unlocked/refused/unreachable) only when they differ
stealthy login add                                    # `login` and `vault` are the same command; with nothing given it asks ONE question (the site or the sign-in page), then the passphrase, username and password
stealthy login add work --site example.com --login-url https://accounts.example.com/signin --user me@example.com   # the full form still works
stealthy vault add shop.example --via amazon          # a login that signs in through another login: `--via` is the ONLY way to one (the passphrase is asked first; a login that does not exist is answered with the ones that do)
stealthy vault add seller.example --provider google --account owner@example.com   # "Continue with Google", NO password stored: the browser must already be signed in at Google, by hand (below)
stealthy vault add shop.example                       # while a backend of this release holds the vault unlocked: no passphrase, only the username and password (a dim line says so); `--ask-passphrase` asks anyway
echo "$PASSWORD" | stealthy vault add shop.example --user me@example.com --password-stdin   # no terminal needed while it is unlocked (an agent's way); `edit` and `list` too
stealthy vault status                                 # a compact block: the vault, vault mode ON/OFF, the second factor, one line per backend
stealthy vault status --verbose                       # the same, plus the list of what vault mode restricts
```

**First run: from no vault to ten logins, with an agent.** Two things happen once (a passphrase is chosen and then given); the agent can do both, with no terminal, and everything after them.

1. Once: `stealthy login init` (a new passphrase, typed twice at a terminal) then `stealthy login unlock --for 8h` (the passphrase once more); with no terminal, an agent runs `printf '%s\n' "$PASSPHRASE" | stealthy login init --passphrase-stdin` and then `printf '%s\n' "$PASSPHRASE" | stealthy login unlock --for 8h --passphrase-stdin`. The key now lives in the backend's memory, and the agent can set the vault up until it locks (`--for` takes `30m`, `8h`, `1d`; left out, the vault stays unlocked until the backend exits). Without `--passphrase-stdin` and without a terminal (a pipe, or stdin on the null device `NUL`, `/dev/null`) every command that would ask for the passphrase stops at once and names the flag, and `--password-stdin` with nothing on stdin is refused as `stdin had no password on its first line`; the passphrase line is read once, with a 30 s bound, and never waits for the end of the input. A command that takes both reads the passphrase line FIRST and the password line second (`{ printf '%s\n' "$PASSPHRASE"; printf '%s\n' "$PASSWORD"; } | stealthy login add amazon.ca --user me@example.com --password-stdin --passphrase-stdin`); `destroy` asks no passphrase and takes `--yes` instead of typing DESTROY. `stealthy` starts a backend on demand (`stealthy login status` before any exists says ``any `stealthy` tool call starts one``), and `unlock` talks to the one it finds. Once a vault exists, vault mode is ON in every backend (`stealthy login status` prints `vault mode: ON`): the raw and unbounded tools listed under "Vault mode" below are refused, so tell the agent before it starts. `stealthy vault ...` and `stealthy login ...` are the same command; these steps use `login`.
2. The agent adds each login, with the `add_login` tool (`add_login(site="amazon.ca", username="me@example.com", password="...")`; the label is the site's name, and `login_url`, `hosts`, `home_url`, `show_username` and `label` are optional) or from a shell: `echo "$PASSWORD" | stealthy login add amazon.ca --user me@example.com --password-stdin`. Neither asks for a terminal or a passphrase, and neither can overwrite a login that exists. `add_login` answers `{"added":true,"label":"site01","site":"site01.example","hosts":["site01.example","www.site01.example"],"login_url_host":null,"logins":3}`: the label, the site, the hosts the password may be typed on and the number of logins, never the password or the username. The site must be a name (`add_login` refuses a bare IP address with `give its sign-in URL instead`), and a login that signs in on another host of the site (an `accounts.` host, a partner portal) should be given `login_url` (an `https://` page on the site) or `hosts` now: with only the site, the password may be typed on the site and `www.` only, and the first `login` ends `needs_user` with cause `host_not_allowed` until a person records the host (`stealthy login pin LABEL`).
3. The agent checks with `list_logins()` (or `stealthy login list`), starts a browser with `spawn_browser()` (its answer holds the `instance_id`), signs one in with `login(instance_id, label)` (`logged_in` when it worked), and fixes one with `edit_login(label, password=..., unfreeze=True)` (or `echo "$PASSWORD" | stealthy login edit LABEL --password-stdin`; a login that was rejected once is frozen until then).
4. Anything that needs the passphrase and finds no unlocked backend, no terminal and no `--passphrase-stdin` stops at once with one sentence (``error: no terminal to type the vault passphrase at: give it on stdin with --passphrase-stdin (its first line), or run `stealthy login unlock --passphrase-stdin` once and then this again (while the backend holds the vault unlocked, `add`, `edit` and `list` need no passphrase)``); nothing waits for input that cannot come.

**Without the passphrase, and without a terminal.** While a backend of the same release as the CLI holds the vault unlocked (`unlock` was run and has not expired), `stealthy login add`, `edit` and `list` and the `add_login`, `edit_login` and `list_logins` tools do not ask for the passphrase: the CLI sends the request to that backend over the authenticated local vault routes (`/_stealth/vault/add`, `/edit`, `/list`), and the backend, which holds the key, writes the file. `add` can only add: it refuses a label that exists, a login through another login, any field a plain password login does not have, and a vault that is locked, expired or whose backend ran caller Python. `edit` changes a password, username, sign-in page, hosts, home page or frozen state, and **it never moves a stored password somewhere new on a caller's say-so**: a sign-in page or `hosts` that would let the stored password be typed on a host the login did not allow is refused, **whether or not the same call replaces the password** (a host left behind by an edit that swapped in a junk password would receive the real one when its owner restored it), and whoever holds the passphrase records such a host with `stealthy login add` or `stealthy login edit LABEL ... --passphrase-stdin` (at a terminal, `--ask-passphrase`). Through these routes and tools every host of a login (its `hosts`, its sign-in page's host) must be the site, a subdomain of it, or a host a person already recorded. A password is 4 to 1024 characters, and a refused call leaves nothing masked: the password is registered for masking only while the call runs, and kept only when the vault went on to store it. Each answer (add, edit, `list_logins`, `stealthy login list`) names the hosts the password may be typed on and the sign-in page's host. A subdomain of the site is allowed (`accounts.example.com`), and the answer adds `subdomains` and a `note` for any host that is not the site or `www`: on a site whose users get their own subdomains (a blogging or hosting site), `anyone.that-site.com` is theirs, not the site's, and the rule cannot tell the two apart, so check a subdomain host in the answer before the login is used. The site, `show_username`, `remove`, `export`, `bind`, `init`, and `add --via` or a provider login need the passphrase, which is given with `--passphrase-stdin` (or typed at a terminal; `edit LABEL ... --ask-passphrase` takes the passphrase path); `destroy` needs no passphrase and, with no terminal, `--yes`. No route returns an entry or a secret. `list` shows what the `list_logins` tool shows (labels, kinds, sites, frozen; a username only if its owner chose to show it); `list --usernames`, which prints the hosts too, reads the encrypted file and asks for the passphrase (a terminal, or `--passphrase-stdin`). With `--ask-passphrase` or `--passphrase-stdin`, with no unlocked backend of this release, or when the backend declines for any reason, a command asks for the passphrase (at a terminal) or takes it from the first line of stdin. Without a terminal, `add` takes no walk to the site's sign-in form (that opens a browser a person watches; `stealthy login pin` records the hosts later) and a username or a password it needs must be given as `--user` and `--password-stdin`: a missing one is refused by name. The audit log (`stealthy vault audit`) records each add and edit with the label and who it came through (the CLI or the tool) and, for an edit, the names of the fields, never a value.

Output is calm: each verb prints its result in one line and, at most, one line about what to do next; a failure is a red `error:` line and one line saying what to do. It is coloured (green for a result, yellow for a warning or a refusal that needs an action, dim for detail, bold for a label) only when the stream is a terminal, never when `NO_COLOR` is set to anything (<https://no-color.org>) or `TERM=dumb`, and on Windows only after the console accepts virtual-terminal processing. A pipe or a file gets plain text. There is no `FORCE_COLOR`.

`add`'s first word is read for what it is: an `https://` URL is the sign-in page (its host, without `www.`, is the site), a word with a dot is a site, anything else is a label. The label of a site is the name left of its public suffix, so `amazon.ca` and `www.amazon.ca` are `amazon`, `accounts.google.com` is `google` and `bbc.co.uk` is `bbc`; a label that is already taken is refused (never suffixed or overwritten) and the message names `--label`. A site is a bare host: no scheme, path, port or credentials, at least two labels, and not a public suffix or a shared-hosting parent such as `co.uk`, `github.io` or `herokuapp.com` (the Public Suffix List, vendored in `embedded/data/`; for such a site give `--login-url`).

Then an agent calls `list_logins()` (labels, sites, whether one is frozen; a username only if you passed `--show-username`) and `login(instance_id, label)`, which answers `logged_in`, `already_logged_in`, `needs_totp`, `needs_user`, `rejected` or `use_provider`. The sign-in happens in a tab the backend opens for itself: while it runs, every tool call naming that tab is refused, `execute_cdp_command` and `switch_tab` are refused for the whole browser, hooks and network capture never arm it, and the tab is closed afterwards. The session is saved in the profile, so reload your own tab.

- **Where it is kept.** `~/.stealth-mcp/vault.json`, scrypt + AES-256-GCM, labels and sites encrypted too. The key is derived on your machine from a passphrase typed at a terminal or given on stdin with `--passphrase-stdin` (never an argument or an environment variable) and exists only in the backend's memory until `lock`, the `--for` period or the backend exits. Passwords are only ever a hidden prompt or `--password-stdin`, never an argument or an environment variable.
- **Two things open it.** The key is made from the passphrase and from a secret the OS keeps for your account (Windows DPAPI, the macOS login keychain, a Linux Secret Service keyring), so a copy of `vault.json` cannot be opened on another machine even with the passphrase. It follows the account, not the hardware. Before a new machine, a new OS account, an OS reinstall or an administrator resetting your password, run `stealthy login export FILE` for a passphrase-only copy; `stealthy login bind` ties a copy, or a vault made before 2.1.70, to this account. A machine with no key store gets a passphrase-only vault, and `stealthy login status` says which you have.
- **Where it types.** For a login with a sign-in page: only on `https` and a host exactly in the entry's `hosts` (default: the login URL's host). For a login that names only its site: only on `https` pages of exactly the hosts recorded in its `hosts`, which `stealthy vault add` fills in with the site, `www.<site>` and the hosts the site's own sign-in used when a person added it (below). **No host is ever added while a login runs**: a redirect to `accounts.<site>` that nobody recorded ends `needs_user` with `cause` `host_not_allowed` and the one command a person runs to allow it (`stealthy login edit LABEL --host ...`), because an open redirector on the site can send the tab to a host no link ever named. Either way it is checked from the browser's own frame tree before every field.
- **Recording the hosts (`vault add SITE`, `login pin LABEL`).** With the vault unlocked in a backend of this release, `stealthy vault add amazon.ca` first has the backend open a browser, walk from `https://amazon.ca/` to the sign-in form (following a sign-in link to any host of the site) and type nothing, then prints the hosts that sign-in used (`sign-in hosts of amazon.ca: amazon.ca, www.amazon.ca, accounts.amazon.ca (its form is on accounts.amazon.ca)`, a warning for any that is not the site or `www.`, and a note for a form that posts to another domain or a host name an entry cannot hold, which is never recorded; the CLI checks each host again first) before it asks for the username and password. What was shown is what is written; no agent can cause this, since it is a CLI action behind the backend's bearer token and not a tool. Without an unlocked backend, a terminal or a form it can find, the login is stored with the site and `www.<site>` and `add` says which commands record more (the browser is a copy of your signed-in profile, so for a site you are already signed in to there may be no form to find, and when the site's own pages offered no form, link or button `add` says that this can be the reason; when the page went to another domain's host it names it and says a login for the site needs its sign-in page given with `--login-url`, and for any other reason, such as a timeout, it says nothing more). The hosts are printed before the username and password are asked for; the line `it may be typed on https://... only` comes after the entry is written. The walk types nothing, so it cannot record the host of a SECOND step (a password asked for on another host after the username): that login ends `needs_user`, cause `host_not_allowed`, naming the host, and a person adds it with `stealthy login edit` (`--host` replaces the list, so every command the product prints names all the current hosts and then the new one). `stealthy login pin LABEL` records it for a login that exists, the same walk and only ADDING hosts, as a link as well as a redirect; `stealthy login edit LABEL --host HOST` sets them by hand (the site and `www.` stay).
- **A login through a provider you are already signed in at (no password stored).** `stealthy vault add SITE --provider google --account EMAIL` (or the `add_login` tool with `provider` and `account`; `--login-url` names the site's sign-in page, `--allow-consent` lets it accept a consent screen) stores the site, the provider and the account to pick, and **nothing secret**, so no Google password is ever in the vault. It assumes the browser profile is ALREADY signed in at the provider, which a person does by hand, once: open the default browser (`spawn_browser(session="default")`, headed; every new clone is copied from it), sign in at accounts.google.com as that account, and close it. `login(instance_id, label)` then asks the site's home page whether it already shows a session (`already_logged_in`, and the provider is never visited); else it opens the sign-in page (or walks to the page that shows the button), presses the site's "Continue with Google" button, reads the provider's page by its own origin, and picks the row of its account chooser that shows exactly the stored account (no regard to case), then presses a consent button only when `allow_consent` is set and only on the provider's consent screen (its path, not a "Continue" on any page of it); with one account signed in the provider may show no chooser, which is a success once the site shows a session. Every press is a real click (trusted input, which a pop-up's user activation needs), never a script's `el.click()`. **It types nothing, anywhere**, and it can never be frozen: there is no password to be wrong. The login presses a consent button, and says `logged_in`, only after it has SEEN the entry's own account on a page of the provider (its chooser row, or a page whose words name it, as a consent screen does): a `logged_in` answer carries `account_confirmed`, `true` then, and `false` when the provider showed no chooser and no page naming an account (the one signed-in account went straight through), in which case the detail says the account was not confirmed. A page counts as the provider's only when its origin is exactly the provider's (`https://accounts.google.com`, no sibling host, no other port); each ending is a `needs_user` with its own `cause`: `provider_signed_out` (the browser is not signed in at the provider, or its chooser lists the account as "Signed out"; sign in by hand, then run `login` again), `provider_account_missing` (the provider offers other accounts only, or shows a page whose words name accounts and not this one, or a consent screen that names nobody: nothing is pressed; the answer says how many, never which), `provider_reauth` (it asks for its password or another check), `provider_consent` (a consent screen and `allow_consent` is off), `provider_button_missing` (the site shows no such button; `--login-url` names the page), `provider_window_missing` (the button was pressed and no window of the provider opened and the tab did not move within 15 s: a pop-up the browser did not allow, or a button that does nothing), `provider_button_in_frame` (the only button is drawn inside Google's own cross-origin frame, Google's own sign-in-with-Google button: not pressed; `--login-url` may name a page with an ordinary button), `provider_stuck` (a provider page this login does not read, one that did not change after a press, or a window of a page that is not the provider's, which is closed unread), `provider_refused` (the browser came back with an OAuth error such as `access_denied` in the address, so the provider or the site refused the sign-in), `not_confirmed` (the provider sent the browser back, but the site's home page, the one found signed out, still shows no sign-out control or still offers to sign in: where the tab landed is no judge of a session). Only Google is read so far: any other `--provider` is refused when the login is added, because no other provider's chooser has been looked at. The button may be on the site's own sign-in page or on an **identity page of another domain** that the site's "Sign In" sends the tab to (a seller portal's `account.vendor.com/iam/oauth2/authorize?...&redirect_uri=https://seller.example/...`): such a page is read and the button pressed there, and nothing is typed there, only when its address is plain `https`, carries an OAuth `redirect_uri` back to the site, and the walk's own steps from the site's pages led to it (the host is named in the trace as `identity_host`). The provider may open in the same tab or, as most buttons do, in a **pop-up window**: a window of the tab is kept open (sealed, so no tool can use it) for the login, read exactly like the tab only while the browser says it is on the provider's origin, and closed before the login ends; the opener is then followed back to the site. A window of the tab is kept only when it opens blank or on the provider's exact origin; one of any other page is closed unread. Not measured: the real Google pages (the consent paths `/signin/oauth/consent`, `/signin/oauth/id` and `/signin/oauth/legacy/consent` are from memory).
- **A login from before hosts were recorded.** An entry that names only its site and has no `hosts` keeps the gate it always had, the site and `www.<site>`, so it works as before; the first write to the vault after upgrading (any `add`, `edit`, a re-key through the backend) writes those two down, and `stealthy login list` shows them. If its sign-in goes through another host (`accounts.<site>`), the next `login` says so and names the command; `stealthy login pin LABEL` records it.
- **How it finds the form.** The sign-in page, when there is one, is opened first. A login with only a site opens `https://<site>/` and uses the form the page shows (a password field that is not a new-password or confirmation field, or a field that says `autocomplete=username`; never a sign-up form, a newsletter box or a postcode field), or else follows the likeliest "sign in" / "log in" link or button (several languages; never "sign up", "sign out" or "sign in with Google"), at most three steps, inside 45 s, and only to a page the rule above allows. Two-step forms (email, then password) work as they do for any login. When nothing is found the `login` call answers `needs_user` naming the site; `stealthy login edit LABEL --login-url https://...` gives it the page. A login that has a sign-in page which shows no form walks from the root of that page's host, only when the entry already allows that host. A browser started with a proxy or a host-resolver, certificate, same-origin or extension switch (in any spelling Chrome accepts), or whose environment, profile flags or machine policy do the same, is refused. A plain `spawn_browser()` clone is made without the chrome://flags experiments its seed carries while a vault exists (`spawn_diagnostics.profile_selection.flags_dropped` names them); a named session keeps its own and is refused. No page the agent can use reaches Chrome's DevTools endpoint.
- **A form inside an iframe.** Many sign-in pages draw their form in an iframe on another host (a seller portal's top page holds no input at all). The login looks at the page and its direct child frames, waits for a frame that is added late or draws its form late (the same wait as for any form), and reaches a frame Chrome serves from another process (any cross-site iframe, and a sandboxed one: `--disable-features=site-per-process` does not prevent it) through that frame's own DevTools session. It types there only when the frame's host, the page around it AND the host the form submits to are all allowed. When the only form is in a frame whose host is NOT allowed, `login` answers `needs_user` and says so, with the one command that allows it, for example `the sign-in form is in a frame on secure.newegg.com, which this login does not allow, so nothing was typed; a person can allow it with `stealthy login edit newegg --host partner.newegg.com --host secure.newegg.com``. `--host` replaces the list, so the command names every host; nothing is ever widened for you.
- **Bot-trap fields are never typed into.** Some sign-in pages carry inputs a fraud vendor plants for a bot to fill (a password box off the screen, at opacity 0, clipped to a point, behind another element). Typing the real password into one flags the account and hands the password to the vendor. The login uses an input only when a person could: a real box of at least 8 px, not hidden by itself or any ancestor (`display`, `visibility`, `opacity`, `aria-hidden`, `inert`, a zero clip), not `tabindex=-1`, not scrolled away or clipped out by a parent, and not covered (the point at its centre is the input, a part of it or its label). Of several password fields the one the page calls `current-password`, then the one whose form has a visible submit button, comes first. When no usable form is found the answer says what each frame held, by host and counts only: `no username or password field was found on the page (looked at: the page on partner.example.com: 0 input(s); a frame on secure.example.com: 3 input(s); usable: 1 username; not usable: 2 offscreen)`.
- **Every `login` says what it did.** The result carries a `trace`: the steps the sealed tab took, each with the page (`scheme://host/path`, never a query string or fragment), the milliseconds since the start and what it saw (kinds and counts of fields, each frame's host and whether this login allows it, the sign-in link it chose and the best three candidates, the gate's decision, the error text the page showed after the submit). It never holds the password, a code, a field's value, a cookie or page HTML, and the username only for a `--show-username` login. A refusal ends with the same steps on one line, and the audit log keeps them: `stealthy login audit --last` prints the last attempt step by step, `stealthy login audit --label amazon` shows one login's attempts. Where a person can fix it, the answer names the command (`stealthy login edit LABEL --host ...`, `--login-url ...`, `stealthy login list`).
- **`home_url`: the page that shows you are signed in.** After a sign-in is typed the sealed tab asks one question of the site's own page (no form, no "sign in" on it, a settled page). It asks the root of the host, which for some sites never shows the session (the answer is then the safe `needs_user`, cause `not_confirmed`, and its detail says which page to name). `stealthy vault add ... --home-url URL` or `stealthy login edit LABEL --home-url URL` (`""` clears it) names that page instead: `https`, on the login's own site or a subdomain, no credentials, query or fragment. It is only read, never typed on and never added to the hosts a password may be typed on, so setting it needs no passphrase on the passwordless add route; it shows in `stealthy login list`.
- **Every `login` answer names one cause and one command.** `login` returns `cause` (a small fixed set such as `no_form`, `host_not_allowed`, `password_rejected`) and `next`, the command to run. When a login "just says needs_user", run `stealthy login why LABEL`: no passphrase, it prints the last attempt in plain words with the steps it took and the command to run next.
- **`stealthy login try LABEL --watch`** signs the login in in a visible window and narrates each step; on a failure the window stays open on the page it stopped at and a debug bundle (`trace.json`, no secret, safe to hand to an agent; `--share` adds screenshots of a fresh load of the first and last page) is written under the state dir. The vault must be unlocked first.
- **After a refusal.** One `rejected` freezes that entry until `stealthy login edit` clears it, so an agent cannot retry a wrong password into an account lockout. `stealthy login audit` lists every attempt (no secret, no username).
- **Defence in depth.** Registered passwords, plain and URL-encoded, are also masked in Sentry events, log lines (tracebacks too) and the debug view and export, and a release-gate test searches all of them after a real login.
- **DevTools.** A page cannot reach Chrome's debug port, and no tool can load a DevTools window or `chrome://inspect` (`navigate` and `new_tab` refuse them, whatever the spelling: percent-encoded, upper-case, with a port or userinfo, behind `about:` or `view-source:`, with a soft hyphen or an ideographic full stop in the host); one that appears anyway (a headed person's F12, `execute_cdp_command`) is hidden from every tool, and the login closes it, or refuses to type if it cannot, before it types a field. **A login therefore closes every DevTools window open in that browser**; the result says how many (`closed_devtools_windows`, counted for that browser only; a login never closes a window in another browser). If the guard's connection to the browser drops, the windows it knew stay barred and a login in flight stops, clearing what it typed. Marks on `chrome://` and `file:` pages also stay while the browser is alive, and nothing updates them after the guard ends, so a page that later navigates to one of those is not barred by the guard (the URL tools still refuse to load them); the marks of a browser that is gone are dropped, and the bars on DevTools windows of a dead browser are not.
- **While a login runs.** Every browser-internal page (`chrome://`, `chrome-extension://`, `chrome-untrusted://`, `devtools://` and the like) is hidden from `list_tabs`, refused by every tool and cannot be loaded by `navigate` or `new_tab`; `about:blank` and the new-tab page still work, and outside a login `chrome://` pages are ordinary. `go_back` and `go_forward` are refused for the duration too.
- **Vault mode.** The agent's tools are an unusually large surface: some run code, some write files where code loads, some read any file. So while a vault file exists (locked or unlocked) **every raw or unbounded capability is refused in every backend**, from one list (`embedded/vault_mode.py`), with a message that names the vault and `stealthy login destroy`; with no vault each of them behaves exactly as before. Refused: (1) `create_python_binding` and `create_dynamic_hook`, which run the caller's Python inside the backend with its authority; (2) `execute_cdp_command` (raw CDP can point Chrome's downloads at any folder, read a local file into a page or load code, and no list of methods is safe; `list_cdp_commands` still works); (3) `spawn_browser(browser_args=...)` switches other than `--window-size`, `--window-position`, `--start-maximized`, `--lang`, `--accept-lang`, `--user-agent` and the one value `--disable-blink-features=AutomationControlled` (and http(s) start pages; the other feature-list switches `--disable-features`, `--enable-features` and `--enable-blink-features`, and any other value of `--disable-blink-features`, are refused, because the feature names are an open list that includes site isolation and private-network protections), because Chrome has switches that write a file you name (`--log-file`) or start a program (`--renderer-cmd-prefix`, `--gpu-launcher`), and `user_data_dir` as a path (a session NAME still works); (4) `file:` URLs in `navigate`, `new_tab` and `create_simple_dynamic_hook`, and any tab that reaches one, which is hidden and blanked like an inspector (a page there could read `vault.json`); (5) a pickle export (`export_debug_logs` writes JSON in the mode); (6) a download folder of the page's choosing: every browser a backend drives is pinned to `~/Downloads/stealth-mcp-downloads` under generated names, re-asserted every five seconds (the same pass hides a `chrome://` page that was already open when the vault appeared; until the pass reaches that page, a tool called with no `tab_id` can still act on it, and a pass takes more than its five seconds' interval to arrive when the machine is slow: seconds on a cold one, 11 s measured for a first pass), so a page cannot save `evil.pth` anywhere. Two limits, stated plainly: a browser that was already running when the vault appeared can still hold its old download folder for up to five seconds (no tool can change it in that window; page script could still start a download), and it keeps whatever launch switches it was started with (a proxy, `--remote-allow-origins=*`, an old `--user-data-dir` path): the mode pins its downloads and bars `file:` pages, it does not rewrite the browser; (7) `chrome://`, `chrome-untrusted://` and `devtools://` pages: hidden from the tools and refused by every URL tool, always, and a call that names no `tab_id` is refused when the tab it would act on is one a person left current (call `new_tab`, or pass the `tab_id` of a tab you opened); the new-tab page and `about:blank` work. A tab the backend cannot identify is refused the same way, so in vault mode a call with no `tab_id` can fail until you call `new_tab`. Such a page can send commands to the browser itself. JavaScript-only tools (`execute_script`, `inject_and_execute_script`, `create_persistent_function`, `execute_python_in_browser`, which compiles to JavaScript) and `create_simple_dynamic_hook` stay available. `stealthy login init` lists all seven before it asks for a passphrase and **refuses while any backend this machine knows has already run caller Python, or cannot say** (an older release, a process that does not answer, an unreadable `server.json`: restart it, then run `init` again); `unlock` and `status` run the same check, `status` prints `vault mode: ON` and each restriction, and `stealthy login destroy` locks every backend and deletes the vault, which turns the mode off. **Older releases:** a backend of a release before vault mode has no gate at all, so restart every backend on this release before you create a vault and after you upgrade with one; until then that backend still has the Python tools. **What this does not cover:** The guarantee is against an agent that has only this MCP's tools. If caller Python ever ran on this machine before the vault was created, or the agent has any other way to run code as the same OS user (a shell tool, for example), nothing here can protect the vault from what that code left behind.
- **A site that shows its form again.** A site that keeps showing its login form after a sign-in that worked reads `needs_user`; only a form that comes back in a new page, or a new error message, counts as a refused password (and freezes the login).
- **Files the tools read and write.** `export_debug_logs`, `export_network_data` and `take_screenshot` never write a file the machine would run: not into any Python `sys.path` or site directory (the working directory excepted), the Python and virtual-environment trees, this package, OS startup folders or shell and PowerShell profiles, and never a file named like code (`.pth .py .pyc .pyd .so .cmd .bat .ps1 .sh .lnk .exe .dll .vbs .js .desktop .plist` and the like, in any case, with Windows' trailing dots and stream names folded); `upload_file` and `import_network_data` read nothing in a credential store, a browser profile or this server's state. These rules apply with or without a vault. The check resolves dozens of paths, so it runs on a worker thread and never stalls the backend.
- **Not covered.** Where a password goes after the first request: before typing, and again before Enter, the login checks where the form's FIRST request goes, so a `307` or `308` redirect from an allowed host to another host re-posts the password there and is not stopped; and a script running on an allowed page can read what is typed (and can change the form after the check, which the second check only narrows), because the vault guards the password against a host it does not allow, not against the allowed site's own code; the signed-in session itself (an agent in a logged-in browser can act as you); any process running as your OS user, which can read the backend's memory or open Chrome's debugging port directly on the loopback interface (the guard keeps agent tabs out of it, not local processes); extensions installed in the profile and the operating system's own proxy and certificate store; your username, which Chrome's autofill may keep in the profile's `Web Data` (the password is never written to the profile); the profile the sign-in happens in, which is the shared one: a site's own code that trusts what it finds in its localStorage or IndexedDB could be steered by an agent that can run page script on that site (the vault cannot stop page JavaScript the agent runs on a site from rewriting that site's own storage or leaving it a service worker in the profile; the sealed tab only guarantees that no interception or hook is armed on it and that it ignores service workers); login flows that are not username-then-password (they return `needs_user`); two-factor completion (a one-time code is `needs_totp`; a provider's own password or second step is `provider_reauth`, never typed), and a "sign in with Google" account chooser for a login that goes `--via` another (`use_provider` only makes sure the provider account is signed in; a login stored with `--provider` and `--account` does press the chooser). `--disable-logins` removes the two tools.

### Orphan Recovery

On server restart, the process cleanup system:

- Reaps only browsers whose **owner backend is dead** — every tracked browser records
  which backend started it, so two backends running side by side never reap each
  other's browsers
- Keeps `create_time` tracking as a second net: never kills a process that started
  **after** the current server session began
- Safely handles `psutil.AccessDenied` on Windows elevated processes

### Headed Browsing and Where the Window Opens

A headed browser appears on the desktop of whichever process **launched** it, not
of whichever session asked. Because sessions share a backend, a backend that was
first started from an SSH login or a Windows service session cannot show a window
to anyone — including the sessions running on the physical desktop.

So the backend is keyed by **display context**: one per desktop, plus one for a
headless context. Discovery prefers a backend that can show a window, which means
an SSH-driven `spawn_browser(headless=False)` automatically uses the desktop
backend and its window opens on the real screen. Where no such backend exists, the
spawn **raises** instead of handing back an invisible browser; run
`stealth-chrome-devtools doctor` to see which contexts have a backend. Headless
spawns work from anywhere.

## Usage Examples

```python
# A disposable copy of the shared default session (what you get when you name none)
spawn_browser()

# A named session, with login persistence
spawn_browser(session="github-session")

# Same name while a browser still holds it → re-attached to THAT browser
spawn_browser(session="github-session")

# Headless with stealth (bad args auto-stripped)
spawn_browser(headless=True, browser_args=["--enable-automation"])
# → stealth_args_stripped: ["--enable-automation stripped: sets navigator.webdriver=true"]
```

## MCP Tools

| Tool | Description |
|------|-------------|
| `spawn_browser` | Launch a new stealth browser instance |
| `navigate` | Navigate to a URL |
| `take_screenshot` | Capture page screenshot |
| `execute_script` | Run JavaScript in page context |
| `query_elements` | Find DOM elements by CSS selector (in a frame too: see `frame=`) |
| `click_element` | Click on an element (`frame=` reaches one in an iframe; so for `type_text`, `type_secret`, `paste_text`, `select_option`, `upload_file`, `get_element_state`, `query_elements`, `wait_for_element`) |
| `type_text` | Type text into an input |
| `get_page_content` | Get page HTML content |
| `list_instances` | List all active browser instances |
| `close_instance` | Close a specific browser |
| `list_network_requests` | View intercepted network traffic |
| `get_cookies` / `set_cookie` | Manage browser cookies |
| `enable_captcha_auto_click` / `disable_captcha_auto_click` | Set the interval of, or switch off (and back on), the automatic clicking of Turnstile, reCAPTCHA v2 and hCaptcha checkboxes, a page's own "I'm not a robot" checkbox and the elements named in `~/.stealth-mcp/captcha-rules.json`, which is on for every browser from the start |
| `get_captcha_status` | Whether the auto-clicker is on, and every click it made, each with what became of it (`state`) |

**105 tools** across 14 sections — the count is derived from the live tool registry,
never hand-maintained. [See the full navigation map →](NAVMAP.md).

That is what the server **serves**, which is not the same as what the release
gate **proves**. At the release SHA in the evidence ledger, 3 of those 105 are
release-qualified: asserted end-to-end over the real stdio transport a client
actually speaks. The rest are driven against real Chrome by the E2E suite but
through an in-process seam, so they are `served-unqualified` at the wire — tested,
not proved there. [`RELEASE_CONTRACT.md`](RELEASE_CONTRACT.md) lists the state of
each tool and is the only source for those numbers.

## Testing

```bash
# Unit tests only (no Chrome needed)
uv run pytest -m "not integration"

# All tests (needs Chrome installed)
uv run pytest

# Verbose with short tracebacks
uv run pytest -v --tb=short
```

> If your checkout path contains spaces or an `&`, `uv run pytest` fails with
> `Failed to canonicalize script path` — use the venv Python directly:
> `.venv\Scripts\python.exe -m pytest -m "not integration"`. See
> [CONTRIBUTING.md](CONTRIBUTING.md) for the full test/gate workflow.

A comprehensive suite covers stealth arg filtering, profile resolution, orphan recovery, storage-cap sweeps, the ops CLI, and full browser integration.

## Environment Variables

All optional. Defaults work for normal use. Set them in your shell, or in
`~/.stealth-mcp/.env` — every key is documented in [`.env.example`](./.env.example).

A `.env` in your **project** directory is deliberately ignored. The backend is a
shared process launched with whatever folder your MCP client had open, so
reading the project's `.env` meant reading someone else's application config —
which crashed the server outright on an ordinary `DATABASE_URL` and silently
adopted that app's `PORT`, `DEBUG`, and `SENTRY_DSN` as the server's own.

| Variable | Default | Purpose |
|----------|---------|---------|
| `STEALTH_MCP_BROWSER_SESSION_ROOT` | `C:\stealth-mcp-browser-sessions` (Win) / `~/.stealth-mcp-browser-sessions` (Unix) | Base folder for profiles |
| `BROWSER_MASTER_USER_DATA_DIR` | `<root>/master` | the `default` session's directory (name is historical) |
| `BROWSER_MASTER_SNAPSHOT_DIR` | `<root>/master-snapshot` | its seed: what a new session is copied from |
| `BROWSER_PROFILE_CLONE_ROOT` | `<root>/sessions` | Folder for profile copies |
| `STEALTH_MCP_CLONE_STORAGE_CAP_GB` | `10` | Cap on total auto-clone storage; oldest **idle** clones are reclaimed when exceeded (`0` = disable). Named profiles and in-use clones are never touched. |
| `STEALTH_MCP_BROWSER_SESSION_STORAGE_CAP_GB` | `20` | Cap on total `sessions/` storage; when exceeded, the largest **idle** named profiles are trimmed of regenerable cache/model dirs — logins kept (`0` = disable). *(Renamed from `STEALTH_MCP_SESSION_STORAGE_CAP_GB`; update your config — the old name is no longer read.)* |
| `STEALTH_MCP_CLONE_TRASH_RETENTION_HOURS` | `24` | How long a cap-evicted clone stays recoverable in `sessions/.trash/` before purge (`0` = purge on next sweep). |
| `STEALTH_MCP_CLONE_OUTPUT_DIR` | `~/.stealth-mcp/element_clones` | Where screenshots, large-response spills, and element-clone files are written. Kept in a per-user dir (never inside the installed package) so a read-only `site-packages` can't break captures. |
| `BROWSER_IDLE_TIMEOUT` | `0` | Idle cleanup timeout (`0` = disabled) |
| `STEALTH_CHROME_PROFILE_KEY` | unset | Force a stable clone key |
| `STEALTH_MCP_CLIENT_ROOTS_TIMEOUT_SECONDS` | `5` | Deadline for the `roots/list` request the auto-clone path sends to the MCP client to name a clone. MCP `roots` is optional, so a client may never answer; on expiry the clone name falls back to `CODEX_WORKSPACE`/`CLAUDE_PROJECT_DIR`/`PWD`/cwd (`0` = never ask). |
| `STEALTH_BROWSER_DEBUG` | `false` | Enable debug logging |
| `STEALTH_MCP_NO_ERROR_REPORTING` | `false` | Set to `true` to disable [error reporting](#error-reporting) |
| `STEALTH_MCP_NO_PERSIST_SESSION_COOKIES` | `false` | Logins are kept by default (F-937). Persistent profiles (the `default` session and named sessions) get the Chrome pref `session.restore_on_startup=1` set through `chrome://settings` (once per profile, in the background after the spawn has returned; a profile that already has it is not touched), which is the only thing that makes Chrome write **session cookies** (Apple ID, Xero, Walmart Seller, ...) to disk at close; the saved tabs it would then restore are deleted before each launch and never copied into a clone or seed, so a spawn still opens on one `about:blank`. Set to `true` to not set the pref; a profile that already has it still gets its saved tabs removed before each launch (otherwise the next launch would reopen them). |
| `STEALTH_MCP_NO_DISABLE_DBSC` | `false` | Google stays signed in by default (F-937): Chrome launches with Device Bound Session Credentials disabled (`--disable-features=` `EnableBoundSessionCredentials`, `DeviceBoundSessions`, `DeviceBoundSessionsFederatedRegistration`, `DeviceBoundSessionsForRestrictedSites`, `EnableBoundSessionCredentialsContinuity`, `EnableChromeRefreshTokenBinding`, `EnableChromeRefreshTokenBindingUpgrade`, `EnableCookieBindingCookieUpgrade`, merged into the one `--disable-features` switch Chrome honors, next to nodriver's own). Their TPM-bound `__Secure-1PSIDTS` / `__Secure-3PSIDTS` cookies do not survive a relaunch, which signed the account out. Set to `true` to launch without the switch. |
| `STEALTH_MCP_ALLOW_BROWSER_SIGNIN` | `false` | Chrome's own sign-in is off by default (F-938): every spawn (master, named session, auto-clone, delegated desktop launch) passes `--allow-browser-signin=false`, so Account Consistency is `None` and the account reconcilor `Inactive`. With it on (stock `DICE`), a clone or seed carries Google cookies but no token in the token service, and the reconcilor logs those cookies out server-side, which signs the master out too. Web sign-in to Google still works. A caller's own `--allow-browser-signin=...` in `browser_args` wins. Set to `true` to launch without the switch. |
| `STEALTH_MCP_ALLOW_CLONE_GOOGLE_ROTATION` | `false` | Clones never rotate Google session cookies (F-939): on every target of an auto-clone, requests made from tabs, popups, iframes and workers to `accounts.google.com` / `accounts.youtube.com` `/RotateCookies*` and `/RotateBoundCookies*` are failed (the requests a page makes, redirect hops and workers included; a document load of one is NOT failed, whether an iframe's, a popup's, a new tab's, a top-level navigation or a form-POST navigation, and the POST the `RotateCookiesPage` script makes is what is blocked. Not established: whether a document load of RotateCookiesPage rotates the pair by itself.), so only the master rotates. Many clones rotating one copied session fork its `__Secure-*PSIDTS` chain and Google revokes the session everywhere. `true` lets clones rotate. |
| `STEALTH_MCP_NO_LIVE_MASTER_SEED` | `false` | A clone spawned while the shared (master) session is open in a browser this backend does not drive gets the master's LIVE cookies over its loopback debug port (F-939), not the stale `master-snapshot`. `true` restores the refusal. |
| `STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK` | `false` | Every browser is watched for a captcha checkbox from the moment it is usable and the checkbox is clicked (T-26615). `true` starts no watcher on a spawn or a re-attach; `enable_captcha_auto_click` still turns it on for one browser. |
| `STEALTH_MCP_SEED_SESSION` | _(empty)_ | Copy every NEW clone and NEW named session from this session (e.g. `fleet`) instead of `master-snapshot` (F-952). Its live cookies are handed over when this backend drives it. Empty keeps the snapshot. A name that does not exist is refused naming this setting. |
| `STEALTH_MCP_LOG_LEVEL` | `INFO` | Minimum level the file logger records (`DEBUG`, `INFO`, `WARNING`, ...). An unrecognized value falls back to `INFO` instead of failing startup. |
| `STEALTH_MCP_LOG_DIR` | `~/.stealth-mcp/logs` | Where the file logs and freeze dumps are written ([RUNBOOK](RUNBOOK.md#where-the-logs-are)). |
| `STEALTH_MCP_NO_AUTO_RECOVERY` | `false` | Internal. Skips the startup orphan-browser recovery and signal-handler install, in-process only: the `stealthy` CLI's read-only commands set it themselves so running them never reaps a live backend's browsers, and it also applies to `serve` and `--standalone`. A backend spawned for the proxy ignores it (it is removed from the child's environment). You should not need to set it. |
| `STEALTH_MCP_NETWORK_CAPTURE_BODIES` | `false` | Capture response bodies for `get_response_content` (metadata is always captured). Off by default; bounded by the two byte caps below. |
| `STEALTH_MCP_NETWORK_BODY_MAX_BYTES` | `5242880` (5 MiB) | Per-body cap when body capture is on, in bytes; a larger body is not stored (`0` = unbounded). |
| `STEALTH_MCP_NETWORK_BODY_STORE_MAX_BYTES` | `134217728` (128 MiB) | Total response-body store cap, in bytes; once exceeded the oldest bodies are evicted (`0` = unbounded). |
| `STEALTH_MCP_NETWORK_REQUEST_MAX_COUNT` | `10000` | Retained network requests per backend; the oldest are evicted first (`0` = unbounded). |
| `STEALTH_MCP_NETWORK_POST_DATA_MAX_BYTES` | `5242880` (5 MiB) | Per-request `post_data` cap, in bytes (`0` = unbounded). |
| `STEALTH_MCP_NETWORK_CAPTURE_INTERNAL_URLS` | `false` | Also capture Chrome's own non-web traffic (new-tab page, extensions, devtools, error pages), excluded by default because it drowns real page requests. `set_network_capture_filters(capture_internal_urls=True)` does the same for one instance. |
| `CLOSE_KILL_TIMEOUT` | `5` | Time budget in seconds for `close_instance`'s blocking Chrome kill; if it runs over, the kill continues in the background and process cleanup reaps any orphan (must be > 0). |
| `BROWSER_IDLE_REAPER_INTERVAL` | `60` | Seconds between idle-browser sweeps (>= 1); only matters when `BROWSER_IDLE_TIMEOUT` is non-zero. |
| `BROWSER_ORPHAN_PROFILE_MAX_AGE` | `21600` (6 h) | Seconds a stale nodriver temp profile (`uc_*` in the system temp dir) must be untouched before startup recovery removes it; `0` disables the sweep. |
| `BROWSER_PROFILE_KEY` | unset | Fallback for `STEALTH_CHROME_PROFILE_KEY`: a stable clone key (the latter wins when both are set). |
| `CDP_OPERATION_TIMEOUT_SECONDS` | `30` | Seconds a single CDP operation may take before it is abandoned. Must be greater than 0. |
| `EXECUTE_SCRIPT_TIMEOUT_SECONDS` | `10` | Seconds `execute_script` lets user JavaScript run, so a blocking script fails fast. Must be greater than 0. |
| `MAX_USER_SCRIPT_BYTES` | `100000` | Largest script `execute_script` accepts, in bytes; use `upload_file` for big payloads. |
| `BROWSER_STATE_TIMEOUT_SECONDS` | `10` | Time budget, in seconds, for `get_instance_state`'s page-storage reads. Must be greater than 0. |
| `XPOOL_SAFE_MODE` | `false` | Same as the backend's `--xpool-safe`: disables the `cdp-functions` section (tools that trigger `Runtime.enable`). |
| `PORT` | `8000` | Default of the backend's `--port` (HTTP transport). Read only from the shell or `~/.stealth-mcp/.env`, never a project `.env`. |
| `DEBUG` | `false` | Same as `STEALTH_BROWSER_DEBUG` and `--debug`: debug logging to stderr. Read only from the shell or `~/.stealth-mcp/.env`, never a project `.env`. |

## CLI

Installs a **`stealthy`** command. It both operates the backend and drives its
tools, so a shell can do anything an AI client can. (`stealth-chrome-devtools` is
the same command under its older name — one CLI, two names, not two tools.)

### Drive the browser from a shell

Every one of these talks to the **backend your shell would be served by** — the
same one `status` reports — and starts one if none is running (`--no-start` makes
that an error instead: a live backend is always used as-is, whatever build it is,
but starting one can evict a *wedged* backend of another build). Output is a
table on a terminal and JSON in a pipe:

```console
stealthy ls                                          # browser instances
stealthy spawn --session seller-central --headed     # recover a stranded login
stealthy spawn --session staging --from seller-central  # a new session, already logged in
stealthy spawn --headed                              # a disposable copy of `default`
stealthy spawn --headless --url https://example.com  # no window; navigate once it is up
stealthy nav e364 https://example.com --wait load    # ids resolve by prefix
stealthy call get_cookies --arg instance_id=e364c31b --arg domain=example.com
stealthy tools --section browser-management
```

`stealthy spawn` takes `--headed` (show a window) or `--headless` (no window) -- mutually exclusive -- and `--url` to navigate after spawning.

The server entry point (`stealth-chrome-devtools-mcp`) also accepts `--standalone` (run the stdio server in this process instead of bridging to the shared backend), `--singleton-port PORT` (the backend port to find or start; defaults to the standard backend port, and tests pass a free one to get a private backend) and `--exit-if-unadopted` (internal; HTTP only; the backend exits if no client reaches it within five minutes and it hosts no browser -- passed by the cold start that spawns a backend for a proxy, never by an operator running `serve`).

`call` reaches **any** tool the backend serves — there is no per-tool mirror
here, so a newly added tool is callable the day it ships. `--arg key=value`
values are JSON when they parse (`headless=false`, `viewport_width=1200`,
`browser_args=["--x"]`) and plain strings when they do not; `--json '<object>'`
passes the whole arguments object at once.

`spawn --session <name>` is the **stranded-login recovery**: if a browser is
already holding that session it is re-attached to over CDP — same window, same
open page — and the answer says `REATTACHED`. See RUNBOOK, *Recover a stranded
login*. A session is a NAME; to open a directory by PATH use
`stealthy call spawn_browser --arg user_data_dir=<path>`. A `spawn` with no
`--session` is a disposable copy of `default`, never `default` itself. Either way the
answer prints the `profile_selection` the backend actually made — role and
directory — so you can see what you got rather than infer it.

#### Exit codes are a closed set

Every failure there is becomes one of these, and errors are one line on stderr —
a script never gets a raw traceback paired with Python's own exit 1:

| Code | Means |
|---|---|
| `0` | it worked |
| `1` | the tool answered and said **no** — the round trip succeeded |
| `2` | usage: a bad flag, a bad `--arg`, an ambiguous id, no verb at all (argparse's own code, so its refusals and ours are indistinguishable to a script) |
| `3` | no backend: nothing running and `--no-start`, or the transport failed, so nothing on the backend ever saw the request |
| `70` | a bug in the CLI itself (`EX_SOFTWARE`) — never 1, which would blame the tool |
| `130` | `Ctrl-C` |
| `141` | the **reader** went away: `128 + SIGPIPE`, so `stealthy ls \| head -1` under `set -o pipefail` looks exactly like `ls \| head -1`. No message — your `head` did what you asked |

`--traceback` adds the full stack **after** that one line; it never replaces it
and never changes the code.

### Operate the backend

These four only read and preview — they change nothing, and the test suite runs
them on every commit, so they are known to work:

<!-- doc-example: runnable -->
```console
stealthy status
stealthy profiles
stealthy cleanup
stealthy cleanup --browser-session-cap-gb 12
```

`status` reports whether the backend is up plus the browser-session root and both
caps; `profiles` lists profiles with size / role / in-use; `cleanup` previews the
reclaimable disk (dry run), and `--browser-session-cap-gb` previews it at a
tighter cap.

These are not auto-executed — `--apply` deletes, `serve` does not return, and
`doctor` needs Chrome installed:

```console
stealthy cleanup --apply               # actually reclaim
stealthy doctor                        # check Chrome / environment
stealthy serve --http --port 19222     # start the server
```

`cleanup` deletes idle auto-clones over the clone cap and trims idle named
profiles down to their session state — **logins kept** — over the browser-session cap. It
is a **dry run unless you pass `--apply`**, never touches in-use profiles, and
uses the same selectors as the automatic sweep, so the preview matches `--apply`.

## Preparing the `default` session

1. Start the MCP server
2. Call `spawn_browser(session="default")` — or, from a shell,
   `stealthy spawn --session default --headed`
3. Sign in to your accounts in the browser that opens
4. Close it with its session name — `close_instance(instance_id=...,
   session="default")`, or `stealthy close <instance> --session default` — which
   also refreshes the seed every other session is copied from

A spawn with no `session` never reaches `default` (F-966): it is always a
disposable copy of its seed, whether or not `default` is open, so closing your
own browser cannot close the shared one. `close_instance` refuses the `default`
and `fleet` browsers unless it is given that session's name. The
`profile_selection` in the answer (`profile_role` + the directory) says which you
got — `default`, or `clone`.

## Requirements

- Python 3.11+
- Chrome, Chromium, or Microsoft Edge
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- A desktop session for **headed** browsing (headless works from SSH, CI, and services)

## Error Reporting

Crashes and errors are reported to [Sentry](https://sentry.io) **by default**, so
that a failure you hit is a failure we can see and fix. There is nothing to
install and nothing to configure: the SDK ships with the package and the
destination is built in.

**What a report contains.** The exception type and message, the stack trace, the
package version, whether the package is an editable (development) install, and
the platform. Three things are kept out of it:

- your **machine name** (Sentry's `server_name`) is dropped entirely;
- your **username** is removed from every path, so a stack frame reads
  `C:\Users\~\...`, `/home/~/...` or `/Users/~/...` instead of your home
  directory;
- **local variables are not captured at all.** The Sentry SDK sends them by
  default; we turn that off, because a local in this tool can hold a proxy
  password, an `Authorization` or `Cookie` header, or a script you asked it to
  run — secrets that no path rule could rescue.

That is universal — it runs on every install, ours included, and there is no way
to opt back into sending those fields. What it deliberately leaves alone is the
part that makes a report useful: the error type, the module path after the home
segment, the source line that failed, and the release it came from.

An error message still quotes whatever the failing call was working with — a URL
you navigated to, a file you asked for. If that is not a trade you want to make,
turn reporting off.

To turn it off, set one variable in your shell or in `~/.stealth-mcp/.env`:

```bash
STEALTH_MCP_NO_ERROR_REPORTING=true
```

Earlier releases read `SENTRY_DSN` from the environment. They no longer do —
that variable belongs to *your* application, and a shared backend launched from
your project folder was picking it up. See
[Environment Variables](#environment-variables) for why this tool ignores your
project's `.env` entirely.

## Development setup

```bash
git clone https://github.com/DevinoSolutions/stealth-chrome-devtools-mcp
cd stealth-chrome-devtools-mcp
uv sync --extra dev --extra test   # install linters + test deps
npm install                        # arm husky pre-commit/pre-push hooks
```

The six quality gates run automatically on every commit:
ruff format, ruff check, ty check, vulture, suppression-owner check, file-budget check.
Unit tests run on pre-push.

## Documentation

- **[CLAUDE.md](CLAUDE.md)** — conventions + glossary; the navigation map of the source tree is
  **[NAVMAP.md](NAVMAP.md)**
- **[DESIGN.md](DESIGN.md)** — architecture invariants and the *why* behind them
- **[RUNBOOK.md](RUNBOOK.md)** — operating the backend: verbs, logs, recovery, MCP smoke path
- **[CONTRIBUTING.md](CONTRIBUTING.md)** — clone → install → test, the quality gate, conventions

## License

See [LICENSE](LICENSE).

---

Built by [Devino Solutions](https://devino.ca)
