"""Canonical environment/settings home for stealth-chrome-devtools-mcp.

This module is the ONE place the whole codebase reads environment configuration
(findings F-720/F-763: env access was previously scattered across ad-hoc
``parse_bool_env`` / ``parse_float_env`` / ``_parse_nonnegative_int_env`` helpers
with divergent truthy-set parsing). It is the Python equivalent of a zod schema
for ``.env``: a typed model with coercion, strict rejection of unknown keys, and
loud failure.

Design invariants:

* It imports nothing from the rest of the package (leaf module). Embedded modules
  import it absolutely (``from stealth_chrome_devtools_mcp.settings import
  get_settings``) and must never trigger an import cycle back into ``server``
  (the runpy double-registration hazard).
* ``STEALTH_MCP_*`` keys are the application namespace: a typo'd one fails loudly.
  Legacy unprefixed names (``BROWSER_*``, ``CDP_*``, ``DEBUG``, ``PORT`` ...) and
  host/runtime detection vars (``DISPLAY``, ``USERNAME``, ``container`` ...) are
  read verbatim via ``validation_alias`` so NO env var is renamed here — except
  the one M14+A1 (X-HARD) field rename below (no back-compat alias):
  ``STEALTH_MCP_SESSION_STORAGE_CAP_GB`` becomes
  ``STEALTH_MCP_BROWSER_SESSION_STORAGE_CAP_GB``.
* The ``.env`` FILE is read from OUR state dir, never from the cwd (see
  ``_STATE_DIR_ENV_FILE`` below).
* ``extra="forbid"`` rejects unknown keys found in that file. pydantic's
  env-var source only reads known-field names, so unknown ``STEALTH_MCP_*`` env
  VARS are rejected by ``_reject_unknown_prefixed_env`` below instead.
* ``get_settings()`` is process-cached; tests clear it via
  ``get_settings.cache_clear()`` (see the autouse conftest fixture).
"""

import logging
import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_PREFIX = "STEALTH_MCP_"

_logger = logging.getLogger(__name__)

#: Settings a release RETIRED, by the name they were read under. A retired key is
#: accepted and ignored with ONE warning, never a startup crash: the package is on
#: PyPI, and ``extra="forbid"`` would turn a line in a user's ``~/.stealth-mcp/.env``
#: (or a client config) into a backend that cannot start. Add a row when a field
#: is removed; the text says what happened to it, because "unknown setting" is no
#: help to someone who set it when it worked.
_RETIRED_SETTINGS: dict[str, str] = {
    "BROWSER_PROFILE_REFRESH_DAYS": (
        "nothing ever refreshed a profile copy after N days (its only reader was "
        "deleted in F-892), so it did nothing"
    ),
}

# The backend is a SHARED singleton, and MCP clients launch it with cwd set to
# whatever project folder the user happened to open. A cwd-relative ``.env``
# therefore made this server absorb the HOST PROJECT's configuration (issues
# #55/#56): under ``extra="forbid"`` an ordinary Next.js ``.env`` holding
# ``DATABASE_URL`` killed the backend outright for every connected session, and
# a host ``PORT=3000`` / ``DEBUG=true`` was silently adopted as ours. Operator
# config now comes from our own state dir only — which is also what makes
# ``extra="forbid"`` correct again: strictness protects the operator from typos
# in a file they wrote, instead of punishing them for a file they did not.
#
# ``embedded/backend_registry.py``'s ``STATE_DIR`` is the CANONICAL definition of this
# path. It is duplicated here rather than imported because this module is a
# leaf (see the invariants above) and importing the package from it would break
# that constraint and risk the runpy import cycle. Keep the two in step.
_STATE_DIR_ENV_FILE = Path.home() / ".stealth-mcp" / ".env"


class Settings(BaseSettings):
    """Typed, validated view of every environment variable the tool reads."""

    model_config = SettingsConfigDict(
        env_prefix=_ENV_PREFIX,
        env_file=_STATE_DIR_ENV_FILE,
        extra="forbid",
        case_sensitive=False,
    )

    # -- Application config (STEALTH_MCP_* namespace) ------------------------
    no_auto_recovery: bool = False
    clone_output_dir: str | None = None
    browser_session_root: str | None = None
    clone_storage_cap_gb: float = 10.0
    clone_trash_retention_hours: float = 24.0
    # Trims idle named browser-session profiles over this cap (GB). M14+A1
    # (X-HARD) renamed the field from session_storage_cap_gb, so the env var is
    # now STEALTH_MCP_BROWSER_SESSION_STORAGE_CAP_GB (no back-compat alias).
    browser_session_storage_cap_gb: float = 20.0
    # Directory for the M3 observability file logs (default: the state-dir
    # convention, ``~/.stealth-mcp/logs`` — same idiom as ``clone_output_dir``).
    log_dir: str | None = None
    # Minimum level recorded by the M3 file logger. An unrecognized value
    # degrades to INFO at the point of use rather than failing startup —
    # logging setup must never be the reason the server won't boot.
    log_level: str = "INFO"

    # -- Login persistence (F-937; default ON, namespaced opt-outs) ----------
    # Two things sign a persistent profile out on every relaunch, and both are
    # fixed by default (see ``embedded/login_persistence.py``). Negative-form
    # flags, to match the house opt-out idiom above (``no_auto_recovery``).
    # Keep session cookies (Apple ID, Xero, Walmart Seller, ...): sets the
    # profile pref ``session.restore_on_startup`` to 1 on persistent profiles.
    no_persist_session_cookies: bool = False
    # Keep Google signed in: launches Chrome with Device Bound Session
    # Credentials disabled.
    no_disable_dbsc: bool = False
    # Chrome's own sign-in is off by default (F-938): its account reconcilor logs
    # a clone's Google cookies out server-side, which signs the master out too.
    # True stops passing ``--allow-browser-signin=false``.
    allow_browser_signin: bool = False
    # Clones never rotate Google's session cookies (F-939): requests to the
    # Google cookie-rotation endpoints are blocked on every target of a clone
    # browser, so only the master rotates. True lets clones rotate (and fork the
    # session's cookie chain, which Google's cookie-theft protection revokes).
    allow_clone_google_rotation: bool = False
    # A clone seeded while the master runs reads the master's LIVE cookies over
    # its debug port even when another backend drives it (F-939). True restores
    # the F-914 refusal for a master this backend does not drive.
    no_live_master_seed: bool = False

    # Every browser this backend drives is watched for a captcha checkbox from the
    # moment it is usable, and the checkbox is clicked (T-26615,
    # ``embedded/captcha_clicker.py``). True opts out: nothing is started on a spawn
    # or a re-attach; ``enable_captcha_auto_click`` still turns it on for one
    # instance, and ``--disable-captcha`` removes the tools and the watcher alike.
    no_captcha_auto_click: bool = False

    # The session every NEW clone and every NEW named session is copied from,
    # instead of the master-snapshot (F-952). Empty keeps the snapshot. Name a
    # session that exists (the shared "fleet" one); its LIVE cookies are handed
    # over when this backend drives it.
    seed_session: str = ""

    # -- Login vault (T-19366) -----------------------------------------------
    # UNSAFE, for the test suite: lets ``http://127.0.0.1`` pass the vault's login
    # URL and origin checks so a local login page can be driven. Never set it for
    # real logins: the password would travel unencrypted.
    vault_allow_http_loopback: bool = False

    # -- Client round trips (F-790) ------------------------------------------
    # Deadline for the ONE server->client request this product makes:
    # ``roots/list``, sent by clone_storage._client_session_seed() to name a
    # per-client profile clone. MCP ``roots`` is an OPTIONAL client capability,
    # so a conforming client may simply never answer; without a bound, the
    # default (auto-clone) spawn_browser path parked forever (measured to 420s
    # by hand, with no result, no error and no timeout). On expiry the seed
    # falls back to the same local chain an unsupported client already takes
    # (codex_workspace / claude_project_dir / pwd / cwd). 0 disables the round
    # trip entirely; a client that answers is unaffected.
    client_roots_timeout_seconds: float = Field(5.0, ge=0)

    # -- Response-body capture (F-605) ---------------------------------------
    # Body capture is OFF by default (metadata is always captured); when on, the
    # response-body store is byte-bounded. 0 on either byte cap = unbounded.
    network_capture_bodies: bool = False
    network_body_max_bytes: int = Field(5 * 1024 * 1024, ge=0)
    network_body_store_max_bytes: int = Field(128 * 1024 * 1024, ge=0)

    # -- Request capture bounding (A3) ---------------------------------------
    # Request metadata is always captured; the retained set is count-bounded
    # (oldest evicted FIFO) and each request's post_data is byte-bounded. This
    # mirrors the response-body caps above so a long session cannot leak memory
    # through unbounded request retention. 0 on either cap = unbounded.
    network_request_max_count: int = Field(10_000, ge=0)
    network_post_data_max_bytes: int = Field(5 * 1024 * 1024, ge=0)

    # -- Browser-internal traffic (F-803) ------------------------------------
    # Chrome emits its own non-web traffic on every launch (the new-tab page,
    # extensions, devtools, error pages). Capturing it drowned the real page
    # requests 24-to-1 in a live 2.0.0 measurement, so it is EXCLUDED by
    # default; flip this on (or pass capture_internal_urls=True to
    # set_network_capture_filters for one instance) to debug the browser itself.
    network_capture_internal_urls: bool = False

    # -- Legacy unprefixed config (names preserved verbatim via alias) -------
    # 0 = idle reaping disabled (never auto-close): the correct default for a
    # persistent server. The old server.py forced BROWSER_IDLE_TIMEOUT=0 via an
    # import-time os.environ.setdefault, so 0 was already the effective runtime
    # default; encoding it here removes that shadow write and the get_settings()
    # caching hazard it created.
    close_kill_timeout: float = Field(5.0, validation_alias="CLOSE_KILL_TIMEOUT", gt=0)
    browser_idle_timeout: int = Field(0, validation_alias="BROWSER_IDLE_TIMEOUT", ge=0)
    browser_idle_reaper_interval: int = Field(
        60, validation_alias="BROWSER_IDLE_REAPER_INTERVAL", ge=1
    )
    cdp_operation_timeout_seconds: float = Field(
        30.0, validation_alias="CDP_OPERATION_TIMEOUT_SECONDS", gt=0
    )
    execute_script_timeout_seconds: float = Field(
        10.0, validation_alias="EXECUTE_SCRIPT_TIMEOUT_SECONDS", gt=0
    )
    max_user_script_bytes: int = Field(
        100_000, validation_alias="MAX_USER_SCRIPT_BYTES"
    )
    browser_state_timeout_seconds: float = Field(
        10.0, validation_alias="BROWSER_STATE_TIMEOUT_SECONDS", gt=0
    )
    stealth_browser_debug: bool = Field(False, validation_alias="STEALTH_BROWSER_DEBUG")
    debug: bool = Field(False, validation_alias="DEBUG")
    browser_master_user_data_dir: str | None = Field(
        None, validation_alias="BROWSER_MASTER_USER_DATA_DIR"
    )
    browser_profile_clone_root: str | None = Field(
        None, validation_alias="BROWSER_PROFILE_CLONE_ROOT"
    )
    browser_master_snapshot_dir: str | None = Field(
        None, validation_alias="BROWSER_MASTER_SNAPSHOT_DIR"
    )
    browser_orphan_profile_max_age: int = Field(
        21600, validation_alias="BROWSER_ORPHAN_PROFILE_MAX_AGE", ge=0
    )
    stealth_chrome_profile_key: str | None = Field(
        None, validation_alias="STEALTH_CHROME_PROFILE_KEY"
    )
    browser_profile_key: str | None = Field(
        None, validation_alias="BROWSER_PROFILE_KEY"
    )
    port: int = Field(8000, validation_alias="PORT")
    xpool_safe_mode: bool = Field(False, validation_alias="XPOOL_SAFE_MODE")

    # -- Host / runtime detection (read verbatim; not operator config, but
    #    routed through Settings per the single-env-home directive 2026-07-06) -
    display: str | None = Field(None, validation_alias="DISPLAY")
    container: str | None = Field(None, validation_alias="container")
    kubernetes_service_host: str | None = Field(
        None, validation_alias="KUBERNETES_SERVICE_HOST"
    )
    user: str | None = Field(None, validation_alias="USER")
    username: str | None = Field(None, validation_alias="USERNAME")
    codex_workspace: str | None = Field(None, validation_alias="CODEX_WORKSPACE")
    claude_project_dir: str | None = Field(None, validation_alias="CLAUDE_PROJECT_DIR")
    pwd: str | None = Field(None, validation_alias="PWD")
    # The terminal's own say on colour (no-color.org; `TERM=dumb`): read by cli_style.
    no_color: str | None = Field(None, validation_alias="NO_COLOR")
    term: str | None = Field(None, validation_alias="TERM")

    # -- Observability (default ON; namespaced opt-out) ----------------------
    # Error reporting ships to the project's own hardcoded Sentry DSN (see
    # observability.py). There is deliberately NO ``sentry_dsn`` field: reading
    # ``SENTRY_DSN`` meant the shared backend adopted the host project's app
    # DSN as its own opt-in (issue #55). Negative-form flag to match the house
    # opt-out idiom above (``no_auto_recovery``).
    no_error_reporting: bool = False

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired_settings(cls, data: object) -> object:
        """A retired key in ``~/.stealth-mcp/.env`` or in the environment is
        dropped with one WARNING instead of failing ``extra="forbid"``.

        The ``.env`` FILE is where ``extra="forbid"`` bites (an environment
        variable the model has no field for is never read, so it never failed);
        the environment is looked at too, only so the warning is not file-only.
        """
        named: set[str] = set()
        if isinstance(data, dict):
            for key in [k for k in data if str(k).upper() in _RETIRED_SETTINGS]:
                named.add(str(key).upper())
                del data[key]
        named.update(
            key
            for key in os.environ  # noqa: TID251  PERMANENT(canonical env home)
            if key.upper() in _RETIRED_SETTINGS
        )
        for key in sorted(named):
            _logger.warning(
                "%s is a retired setting and is ignored: %s. Remove it from "
                "~/.stealth-mcp/.env or from the environment.",
                key,
                _RETIRED_SETTINGS[key],
            )
        return data

    @classmethod
    def _known_env_names(cls) -> set[str]:
        names: set[str] = set()
        for name, field in cls.model_fields.items():
            alias = field.validation_alias
            if isinstance(alias, str):
                names.add(alias.upper())
            else:
                names.add(f"{_ENV_PREFIX}{name}".upper())
        return names

    @model_validator(mode="after")
    def _reject_unknown_prefixed_env(self) -> "Settings":
        """zod ``.strict()`` for the app namespace: a typo'd ``STEALTH_MCP_*`` env
        var fails loudly. ``extra="forbid"`` only catches unknown keys in the
        ``.env`` file, not in ``os.environ``, so this covers the env-var case."""
        known = self._known_env_names()
        unknown = sorted(
            key
            for key in os.environ  # noqa: TID251  PERMANENT(canonical env home)
            if key.upper().startswith(_ENV_PREFIX) and key.upper() not in known
        )
        if unknown:
            raise ValueError(
                f"Unknown {_ENV_PREFIX}* environment variable(s): {unknown}. "
                "Every STEALTH_MCP_* key must map to a Settings field; "
                "check for a typo."
            )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide :class:`Settings`, built once from
    ``~/.stealth-mcp/.env`` + the environment.

    Cached: tests that mutate the environment call ``get_settings.cache_clear()``
    (see the autouse conftest fixture) so the change is re-read.
    """
    return Settings()
