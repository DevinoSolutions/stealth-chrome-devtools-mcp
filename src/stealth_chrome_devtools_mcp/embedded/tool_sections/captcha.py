"""The ``captcha`` tools. See ``tool_sections/__init__.py`` for the contract.

Changes the background captcha-checkbox clicker of one browser instance. It is
ON from the moment a browser is usable (a spawn or a re-attach starts it:
``captcha_autostart.autostart``), so nothing here has to be called for a captcha to
be clicked; these tools set its interval, switch it off for an instance and read
what it did. The detection and the click live in ``embedded/captcha_clicker.py``;
this module is only the tool surface.
"""

from stealth_chrome_devtools_mcp.embedded import captcha_autostart
from stealth_chrome_devtools_mcp.embedded import tool_runtime as rt
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError, _require_browser

SECTION = rt.captcha_clicker.SECTION


async def enable_captcha_auto_click(
    instance_id: str,
    interval_seconds: float = rt.captcha_clicker.DEFAULT_INTERVAL,
) -> dict[str, object]:
    """
    Set the interval of automatic captcha clicking, or switch it back on.

    Every browser is already watched for captchas from the moment it is usable
    (unless the backend was started with STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK set;
    with the captcha section disabled these tools do not exist), so this is
    only needed to change the interval or to undo disable_captcha_auto_click.
    The background monitor looks at all tabs:
    one that shows a widget every `interval_seconds`, one that does not only
    when Chrome reports a new frame and every few seconds as a safety net. It
    finds Cloudflare Turnstile, Google reCAPTCHA v2, and hCaptcha checkboxes
    and clicks them automatically via a trusted coordinate click. Widgets are
    found by their frame's URL through CDP, so one inside a closed shadow root
    is found too. A site's own "I'm not a robot" checkbox in the page (no
    iframe, no provider) is clicked the same way: a visible, enabled, unchecked
    checkbox (input or role=checkbox) whose label says it is a human check, in
    English, French, Spanish or German, in the page or a same-origin frame;
    "Remember me", "I agree" and the like are never touched. A widget the
    detector misses can be named in ~/.stealth-mcp/captcha-rules.json, a JSON
    list of {"host": "example.com", "selector": "css", "note": "..."} (a host
    matches itself and its subdomains; the first visible element the selector
    matches is clicked; the product never writes this file). It only clicks the
    checkbox: it does not solve image puzzles or sliders, and the captcha
    provider decides whether the click passes. A widget still unsolved is
    clicked again after a pause (1.5 s for Turnstile, 6 s for the others), at
    most 5 times; a reCAPTCHA or hCaptcha click its checkbox never reacted to
    is retried once after 0.5 s instead. Nothing is clicked while a puzzle is
    showing, while the checkbox is busy, or on a widget something else covers
    (a banner, a sticky header).
    Enabling an instance that is already monitored restarts the monitor with
    the new interval.

    Args:
        instance_id (str): Browser instance ID.
        interval_seconds (float): Seconds between scans (default 0.25, min 0.1, max 30).

    Returns:
        Dict[str, Any]: enabled (True), instance_id and interval_seconds.
    """
    low, high = rt.captcha_clicker.MIN_INTERVAL, rt.captcha_clicker.MAX_INTERVAL
    if not low <= interval_seconds <= high:
        raise ToolError(
            f"interval_seconds must be between {low} and {high}, got {interval_seconds}"
        )
    await _require_browser(rt.browser_manager, instance_id)
    await captcha_autostart.remember_opt_out(rt.browser_manager, instance_id, out=False)
    rt.captcha_clicker.monitor.start(instance_id, rt.browser_manager, interval_seconds)
    return {
        "enabled": True,
        "instance_id": instance_id,
        "interval_seconds": interval_seconds,
    }


async def disable_captcha_auto_click(instance_id: str) -> dict[str, object]:
    """
    Disable automatic captcha clicking for a browser instance.

    For a named session (spawn_browser(session=...)) it stays off for that
    profile until enable_captcha_auto_click, also when the backend relaunches
    the browser after a crash or a freeze and when the browser is closed and
    opened again. A disposable clone (an unnamed spawn) is off for that browser
    only: the next unnamed spawn is watched. Nothing outlives the backend:
    after a restart a re-attached browser is watched again. The record of
    clicks already made stays readable through get_captcha_status.

    Args:
        instance_id (str): Browser instance ID.

    Returns:
        Dict[str, Any]: enabled (False) and instance_id.
    """
    await _require_browser(rt.browser_manager, instance_id)
    await captcha_autostart.remember_opt_out(rt.browser_manager, instance_id, out=True)
    rt.captcha_clicker.monitor.stop(instance_id)
    return {"enabled": False, "instance_id": instance_id}


async def get_captcha_status(instance_id: str) -> dict[str, object]:
    """
    Get captcha auto-click status and recent click history for an instance.

    `active` is true on a browser nobody has disabled it on. Each click says
    what became of it in `state`: "pending" (not read yet), "solved" (a box
    reads checked, a provider's response token is filled, or its checkbox reads
    aria-checked), "unsolved" (none of that after the wait, or the click was
    dropped, so it is clicked again; held while a puzzle is on screen, which a
    person may still solve), "unknown" (the widget left the page, so nothing says
    it passed) or "unsafe" (another origin's frame, not a captcha provider's,
    was where the press went: no box or rule of that page's ORIGIN is clicked again
    until the backend restarts, however the page names or places it). Types: turnstile,
    recaptcha-v2, hcaptcha, checkbox (a page's own "I'm not a robot" box) and
    rule (an entry of the user's ~/.stealth-mcp/captcha-rules.json: a list of
    {"host", "selector", "note"}).

    Args:
        instance_id (str): Browser instance ID.

    Returns:
        Dict[str, Any]: active, interval_seconds (None when not active), clicks
        (a list of type, clicked_at {x, y}, src, attempt, timestamp, state and,
        for a checkbox or rule, label) and supported_types.
    """
    await _require_browser(rt.browser_manager, instance_id)
    state = rt.captcha_clicker.monitor.status(instance_id)
    return {
        "active": state["active"],
        "interval_seconds": state["interval"],
        "clicks": state["clicks"],
        "supported_types": list(rt.captcha_clicker.SUPPORTED_TYPES),
    }


TOOLS = (enable_captcha_auto_click, disable_captcha_auto_click, get_captcha_status)
