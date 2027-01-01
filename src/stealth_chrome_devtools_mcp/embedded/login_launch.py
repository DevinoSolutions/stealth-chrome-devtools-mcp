"""May this browser be used for a vault login? (T-19366; moved out of ``login_flow``.)

A proxy, a host-resolver rule or a relaxed certificate check lets the page on the other
end be a different host than its URL says, so the origin check would pass a phishing
page.
:func:`check` reads the browser's own command line, environment, profile and policy
(:mod:`browser_trust` owns the rules) and raises ``ToolError`` with the reason when any
of them fails. ``login_flow.sealed`` asks it before a sealed tab is opened, for a login
and for a person's walk to a sign-in form alike.
"""

from __future__ import annotations

import asyncio

from stealth_chrome_devtools_mcp.embedded import (
    browser_cmdline,
    browser_trust,
    debug_port_guard,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

#: A live Linux Chrome reads an EMPTY argv for a moment while its launcher execs.
_ARGV_ATTEMPTS = 5
_ARGV_RETRY_S = 0.2


async def check(options: object, browser: object) -> None:
    """Raise ``ToolError`` unless ``browser`` (launched with ``options``) can be shown
    free of the overrides that make a page's host not what its URL says."""
    pid = getattr(browser, "_process_pid", None) or getattr(
        getattr(browser, "_process", None), "pid", None
    )
    cmdline: list[str] = []
    for attempt in range(_ARGV_ATTEMPTS):
        cmdline = browser_cmdline.arguments(pid) if pid else []
        if cmdline:
            break
        if attempt < _ARGV_ATTEMPTS - 1:
            await asyncio.sleep(_ARGV_RETRY_S)
    if not cmdline:
        raise ToolError(
            "the browser's command line could not be read, so it cannot be shown "
            "free of proxy and certificate overrides; vault logins are refused "
            "(try again, or use a browser from `spawn_browser`)"
        )
    reason = (
        browser_trust.switch_refusal(options, cmdline)
        or browser_trust.environment_refusal(
            browser_trust.process_environment(pid) if pid else None
        )
        or browser_trust.profile_refusal(
            getattr(options, "user_data_dir", None)
            or browser_trust.user_data_dir_of(cmdline)
        )
        or browser_trust.policy_refusal()
    )
    if reason:
        raise ToolError(reason)


def guard_down(instance_id: str) -> str:
    """:data:`debug_port_guard.GUARD_DOWN` and what to do about it, for the browser
    ``instance_id``: a browser cannot be given a guard once it is running (it was
    started before the vault existed, or its guard's connection dropped), so it is
    closed and a new one spawned. The sentence still opens with ``GUARD_DOWN`` and names
    the browser, so the cause code stays ``browser_not_ready``."""
    return (
        f"{debug_port_guard.GUARD_DOWN}. A browser cannot be given a guard once it "
        f"is running: close this one (close_instance, instance_id {instance_id}) and "
        "spawn a new one (spawn_browser, with the same session= if it was a named "
        "session), then run the login in that"
    )


def advise(error: ToolError, instance_id: str) -> None:
    """Make ``error`` say what to do, when it is the guard's refusal (a refusal of
    anything else is left as it was)."""
    if error.args == (debug_port_guard.GUARD_DOWN,):
        error.args = (guard_down(instance_id),)
