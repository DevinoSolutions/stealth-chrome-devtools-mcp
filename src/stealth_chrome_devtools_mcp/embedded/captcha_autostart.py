"""Watch a browser for captchas from the moment it is usable (T-26615).

The one place that decides whether a browser gets its ``captcha_clicker`` monitor
without anyone calling ``enable_captcha_auto_click``: the policy (a setting, a
disabled tool section, an instance already watched) is here, the scanning is
``captcha_clicker``'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import (
    browser_pid_registry,
    captcha_clicker,
    tool_registry,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.settings import get_settings

if TYPE_CHECKING:
    from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager
    from stealth_chrome_devtools_mcp.embedded.models import BrowserOptions

#: The PERSISTENT profiles (``user_data_dir`` of a session the caller named) whose
#: watcher a tool switched off, for as long as this backend lives. A browser the
#: health monitor relaunches is closed and spawned again under the same id and
#: profile (F-964): to whoever disabled its watcher that is the same browser, so the
#: relaunch must not switch it back on. A disposable clone is not remembered: its
#: directory is reused for the next unnamed spawn. Not persisted: a backend restart
#: re-attaches the browser and watches it again.
_opted_out: set[str] = set()


def autostart(
    instance_id: str,
    browser_manager: BrowserManager,
    watcher: captcha_clicker.CaptchaMonitor | None = None,
    *,
    options: BrowserOptions | None = None,
) -> bool:
    """Watch a browser that has just become usable, with no tool call.

    ``BrowserManager`` calls it where it registers a spawned instance and
    ``browser_reattach`` where it registers an adopted one (the startup pass and a
    held profile both end in the same ``_attach_one``), the only two writers of
    ``BrowserManager._instances``. The ``default`` and ``fleet`` sessions are spawns
    like any other. Answers whether it started one: not when the
    ``no_captcha_auto_click`` setting says no, not when the ``captcha`` section is
    disabled (``--disable-captcha``, ``--minimal``), not for an instance that is
    watched already (so an ``enable_captcha_auto_click`` interval is never undone),
    and not for a profile ``disable_captcha_auto_click`` switched off (``options``
    names it) until ``enable_captcha_auto_click``.

    Best effort: the watcher is a convenience, so whatever goes wrong here is
    logged and a browser that launched is still handed back.
    """
    try:
        watcher = captcha_clicker.monitor if watcher is None else watcher
        if (
            get_settings().no_captcha_auto_click
            or captcha_clicker.SECTION in tool_registry.DISABLED_SECTIONS
            or getattr(options, "user_data_dir", None) in _opted_out
            or watcher.status(instance_id)["active"]
        ):
            return False
        watcher.start(instance_id, browser_manager)
    except Exception as err:  # noqa: BLE001  PERMANENT(a failed start of a convenience must not fail the spawn or the re-attach it ends)
        debug_logger.log_warning(
            "captcha_autostart", "autostart", f"not watched: {type(err).__name__}"
        )
        return False
    return True


def forget(
    instance_id: str, watcher: captcha_clicker.CaptchaMonitor | None = None
) -> None:
    """Stop watching a browser that is being closed and forget what it clicked.
    ``BrowserManager.close_instance`` calls it before it touches the browser: a
    scan in flight sends through its tab, which reconnects when its socket is gone."""
    (captcha_clicker.monitor if watcher is None else watcher).cleanup(instance_id)


async def remember_opt_out(
    browser_manager: BrowserManager, instance_id: str, *, out: bool
) -> None:
    """Record that a tool switched ``instance_id``'s watcher off (or on again), for a
    persistent profile only (``browser_pid_registry.on_persistent_profile``, asked as
    ``chrome_log`` asks it)."""
    data = await browser_manager.get_instance(instance_id)
    options = data.get("options") if data else None
    directory = getattr(options, "user_data_dir", None)
    if directory and browser_pid_registry.on_persistent_profile(
        {
            "uses_custom_data_dir": True,
            "auto_clone": getattr(options, "auto_clone", False),
        }
    ):
        (_opted_out.add if out else _opted_out.discard)(directory)
