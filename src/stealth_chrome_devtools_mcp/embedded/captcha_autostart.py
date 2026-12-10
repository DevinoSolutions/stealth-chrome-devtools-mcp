"""Watch a browser for captchas from the moment it is usable (T-26615).

The one place that decides whether a browser gets its ``captcha_clicker`` monitor
without anyone calling ``enable_captcha_auto_click``: the policy (a setting, a
disabled tool section, an instance already watched) is here, the scanning is
``captcha_clicker``'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import captcha_clicker, tool_registry
from stealth_chrome_devtools_mcp.settings import get_settings

if TYPE_CHECKING:
    from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager


def autostart(
    instance_id: str,
    browser_manager: BrowserManager,
    watcher: captcha_clicker.CaptchaMonitor | None = None,
) -> bool:
    """Watch a browser that has just become usable, with no tool call.

    ``BrowserManager`` calls it where it registers a spawned instance and
    ``browser_reattach`` where it registers an adopted one (the startup pass and a
    held profile both end in the same ``_attach_one``), the only two writers of
    ``BrowserManager._instances``. The ``default`` and ``fleet`` sessions are spawns
    like any other. Answers whether it started one: not when the
    ``no_captcha_auto_click`` setting says no, not when the ``captcha`` section is
    disabled (``--disable-captcha``, ``--minimal``), and not for an instance that is
    watched already, so an ``enable_captcha_auto_click`` interval is never undone.
    ``disable_captcha_auto_click`` stops the watcher and nothing starts it again
    until ``enable_captcha_auto_click``: an instance becomes usable once.
    """
    watcher = captcha_clicker.monitor if watcher is None else watcher
    if (
        get_settings().no_captcha_auto_click
        or captcha_clicker.SECTION in tool_registry.DISABLED_SECTIONS
    ):
        return False
    if watcher.status(instance_id)["active"]:
        return False
    watcher.start(instance_id, browser_manager)
    return True
