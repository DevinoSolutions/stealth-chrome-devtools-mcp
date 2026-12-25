"""The ``element-interaction`` tools. See ``tool_sections/__init__.py`` for the contract.

plan_SERVERSPLIT slice 11 — the LAST section to leave ``server.py`` and the
largest: twelve bodies covering every way a caller touches the page (query,
click, type, paste, select, upload, scroll, wait, read and screenshot) plus
``execute_script``, the default exec-family tool.

``execute_script`` is why this section went last. It is the only body that reads
THREE runtime knobs at once — ``rt._script_rejection_reason`` (and through it
``MAX_USER_SCRIPT_BYTES``), ``rt.EXECUTE_SCRIPT_TIMEOUT`` and
``rt._clamp_timeout`` — and every one of them is resolved against
``tool_runtime`` at CALL time, which is what keeps
``tests/conftest.py``'s ``patched_server`` reaching a guard whose body no longer
lives in ``server.py``. The guard itself never moved: it has lived in
``tool_runtime`` since slice 0, so what this slice proves is the LAST caller
reaching it from a section module.

With this slice ``server.py`` holds no tool bodies at all — only ``mcp``, the
registry, ``app_lifespan``, the four ``@mcp.resource`` handlers, the binding loop
that registers every one of these functions once per execution of its module body,
the xpool-safe gate, ``build_arg_parser`` and the ``__main__`` block, plus the
migration alias block slice 12 deletes.

Bodies moved verbatim: the only edits are the dropped registration decorator
(contract rule 2) and the rewrite of the singleton/knob reads to ``rt.<name>``
(contract rule 3). Docstrings and signatures are byte-identical — FastMCP
surfaces them and ``tests/goldens/tool_surface.json`` is a HARD golden for this
migration — and so are ``take_screenshot``'s two function-local imports (``io``
and ``PIL.Image``), carried as they stood rather than hoisted, because hoisting
them would put Pillow on this module's import graph at binding time.
"""

import asyncio
import base64
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from nodriver import Tab
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    element_resolution,
    frame_reach,
    secret_typing,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as rt
from stealth_chrome_devtools_mcp.embedded.path_confinement import (
    discard_precreated,
    precreate_private_off_loop,
    refuse_secret_path,
    screenshot_dir,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import (
    CallerError,
    ToolError,
    _require_tab,
)

SECTION = "element-interaction"


def _waits_default(floor: float | None = None) -> float:
    """The whole-call limit of a tool whose element wait is the default one: what it
    always had (``floor``, the CDP limit unless it says), and never less than that wait
    for the element plus the frames' pass."""
    return frame_reach.call_limit(
        element_resolution._DEFAULT_WAIT_SECONDS,
        rt.CDP_OPERATION_TIMEOUT if floor is None else floor,
    )


async def query_elements(
    instance_id: str,
    selector: str,
    text_filter: str | None = None,
    visible_only: bool = True,
    limit: Any | None = None,
    frame: str | None = None,
) -> list[dict[str, Any]]:
    """
    Query DOM elements.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector or XPath (starts with '//'), resolved in the page's own document, which
            keeps the whole wait. Only when that wait is over with no match are the
            frames of the page's own origin searched, once (nested ones included), and
            the answer carries "frame_url"; an element only a frame of ANOTHER origin
            has is refused, naming it and the frame to pass. Matching in more than one
            frame is refused, naming them.
        text_filter (Optional[str]): Filter by text content.
        visible_only (bool): Only return visible elements.
        limit (Optional[Any]): Maximum number of elements to return.
        frame (Optional[str]): A host (github.com, which also names login.github.com) or a path (/appleauth, or host/path) of the URL of the frame the element is in: the frame is searched at once, whatever its origin, and the page's own document is not asked. The query and fragment are never matched. Blank means no frame. Needed for a frame of another origin (the refusal says which value to pass), and to pick one of several.

    Returns:
        List[Dict[str, Any]]: List of matching elements with their properties, each
            with "frame_url" when it is in a frame.
    """
    tab = await _require_tab(rt.browser_manager, instance_id)
    rt.debug_logger.log_info(
        "Server",
        "query_elements",
        f"Received limit parameter: {limit} (type: {type(limit)})",
    )
    elements = await rt._with_cdp_timeout(
        rt.dom_handler.query_elements(
            tab, selector, text_filter, visible_only, limit, frame
        ),
        timeout=_waits_default(),
        instance_id=instance_id,
    )
    rt.debug_logger.log_info(
        "Server", "query_elements", f"DOM handler returned {len(elements)} elements"
    )
    result = []
    for i, elem in enumerate(elements):
        try:
            if hasattr(elem, "model_dump"):
                elem_dict = elem.model_dump()
            else:
                elem_dict = elem.dict()
            result.append(elem_dict)
            rt.debug_logger.log_info(
                "Server",
                "query_elements",
                f"Converted element {i + 1} to dict: {list(elem_dict.keys())}",
            )
        except Exception as e:
            rt.debug_logger.log_error(
                "Server", "query_elements", e, {"element_index": i}
            )
    rt.debug_logger.log_info(
        "Server", "query_elements", f"Returning {len(result)} results to MCP client"
    )
    return result or []


async def click_element(
    instance_id: str,
    selector: str,
    text_match: str | None = None,
    timeout: int = 10000,
    frame: str | None = None,
) -> dict[str, Any]:
    """
    Click an element, and report where the click actually went.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector or XPath, resolved in the page's own document, which
            keeps the whole wait. Only when that wait is over with no match are the
            frames of the page's own origin searched, once (nested ones included), and
            the answer carries "frame_url"; a field in a frame is reached sooner with
            frame. A selector only a frame of ANOTHER origin has is refused, naming it:
            pass frame to act there. A selector that matches in more than one frame is
            refused, naming them.
        text_match (Optional[str]): Click element with matching text (in the page itself, never in a frame).
        timeout (int): Timeout in ms (default 10000, max 60000). Clicks rarely need more than 5s — only increase for dynamically loaded elements. Values above 60000 are capped.
        frame (Optional[str]): A host (github.com, which also names login.github.com) or a path (/appleauth, or host/path) of the URL of the frame to click in: the frame is searched at once, whatever its origin, and the page's own document is not asked. The query and fragment are never matched. Blank means no frame. Needed for a frame of another origin, and to pick one of several.

    Returns:
        Dict[str, Any]: {"selector", "dispatch", "point", "size", "target", "hit",
            "hit_is_target", "reason"}. "dispatch" is "coordinate" (a real trusted
            click at "point") or "synthetic" (the element has no box, so the click
            was an in-page el.click() — untrusted and not hit-tested). "hit" is the
            tag/id/classes of whatever document.elementFromPoint returned at that
            point, so an overlay that ate the click is visible. "reason" is null
            when the click reached the target, else one of "not-rendered",
            "off-viewport", "zero-size", "not-visible", "pointer-events-none",
            "covered", "disabled". Whether the PAGE then reacted is not claimed.
    """
    timeout = rt._clamp_timeout(timeout, default=10_000)
    tab = await _require_tab(rt.browser_manager, instance_id)
    return await rt._with_cdp_timeout(
        rt.dom_handler.click_element(tab, selector, text_match, timeout, frame),
        timeout=frame_reach.call_limit(timeout / 1000, rt.CDP_OPERATION_TIMEOUT),
        instance_id=instance_id,
    )


def _checked_paths(paths: list[object]) -> list[str]:
    """The real path of each, or ``ToolError``. Blocking (the rule resolves dozens of
    roots): the caller runs it on a worker thread."""
    return [
        str(
            refuse_secret_path(
                Path(str(raw)).expanduser(), tool="upload_file", action="attach"
            )
        )
        for raw in paths
    ]


async def upload_file(
    instance_id: str,
    selector: str,
    file_paths: str | list[str],
    timeout: int = 10000,
    frame: str | None = None,
) -> dict[str, Any]:
    """
    Upload local file(s) to a file input. USE THIS for file uploads.

    Sets the files directly on the <input type="file"> via CDP — reliable and
    non-blocking. Do NOT try to upload by fetching blobs / building base64 /
    DataTransfer inside execute_script: that hits mixed-content/CORS limits and
    can freeze the page. This tool is the supported path.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector or XPath for the <input type="file"> element,
            found as click_element's selector is (the page for the whole wait, then
            the frames of its origin once; "frame_url" in the answer for one in a frame).
        file_paths (Union[str, List[str]]): Absolute path, or list of paths, to attach.
            For multiple files the input must have the `multiple` attribute. A file in
            a credential store, browser profile or this server's state is refused.
        timeout (int): Element lookup timeout in ms (default 10000, max 60000).
        frame (Optional[str]): A host (github.com, which also names login.github.com) or a path (/appleauth, or host/path) of the URL of the frame the element is in: the frame is searched at once, whatever its origin, and the page's own document is not asked. The query and fragment are never matched. Blank means no frame. Needed for a frame of another origin (the refusal says which value to pass), and to pick one of several.

    Returns:
        Dict[str, Any]: {"selector", "requested", "attached", "multiple",
            "total_bytes", "replaced"} (plus "frame_url" for an input in a frame) — "attached", "multiple" and
            "total_bytes" are read from the input's own FileList after the
            attach, never from the request. "replaced" is true when the page's
            own change handler swapped the input for another as it took the
            files (the upload worked): "attached" and "multiple" are then what
            the input held when the page heard them, and "total_bytes" is null.
            No path or file name is echoed back. Raises if the input ends up
            holding a different number of files than were sent, which is what an
            input without `multiple` does with more than one path: Chrome keeps
            the first and reports no error. Raises, and does not send again, if
            the files landed on an input the page had already replaced.
    """
    timeout = rt._clamp_timeout(timeout, default=10_000)
    paths = [file_paths] if isinstance(file_paths, str) else list(file_paths)
    # F-1025: the deny-list runs on the REAL path (symlinks and junctions
    # followed) and its answer replaces the caller's spelling, so what is
    # attached is exactly what was checked. Before the tab lookup and before the
    # existence check, so a refusal never doubles as a probe for a secret file.
    paths = await asyncio.to_thread(_checked_paths, paths)
    tab = await _require_tab(rt.browser_manager, instance_id)
    return await rt._with_cdp_timeout(
        rt.dom_handler.upload_file(tab, selector, paths, timeout, frame),
        timeout=frame_reach.call_limit(timeout / 1000, rt.CDP_OPERATION_TIMEOUT),
        instance_id=instance_id,
    )


async def type_text(
    instance_id: str,
    selector: str,
    text: str,
    clear_first: bool = True,
    delay_ms: int = 50,
    parse_newlines: bool = False,
    shift_enter: bool = False,
    frame: str | None = None,
) -> bool | dict[str, Any]:
    """
    Type text into an input field.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector or XPath, resolved in the page's own document, which
            keeps the whole wait. Only when that wait is over with no match are the
            frames of the page's own origin searched, once (nested ones included); a
            field in a frame is reached sooner with frame. A selector only a frame of
            ANOTHER origin has (a third party's sign-in widget) is refused, naming it:
            pass frame to type there. A selector that matches in more than one frame
            is refused, naming them.
        text (str): Text to type.
        clear_first (bool): Clear field before typing.
        delay_ms (int): Delay between keystrokes in milliseconds.
        parse_newlines (bool): If True, parse \n as Enter key presses.
        shift_enter (bool): If True, use Shift+Enter instead of Enter (for chat apps).
        frame (Optional[str]): A host (github.com, which also names login.github.com) or a path (/appleauth, or host/path) of the URL of the frame the field is in: the frame is searched at once, whatever its origin, and the page's own document is not asked. The query and fragment are never matched. Blank means no frame. Needed for a frame of another origin, and to pick one of several.

    Returns:
        bool | Dict[str, Any]: True — the characters were typed AND the field's own
            read-back showed them land. For a field in a frame,
            {"typed": True, "frame_url": ...} (the frame's URL without its query).
            Raises if the element's text did not move (a readonly/range/color control,
            a non-editable element, or a script that cancels the input).
    """
    if isinstance(delay_ms, str):
        delay_ms = int(delay_ms)
    tab = await _require_tab(rt.browser_manager, instance_id)
    return await rt._with_cdp_timeout(
        rt.dom_handler.type_text(
            tab,
            selector,
            text,
            clear_first,
            delay_ms,
            parse_newlines,
            shift_enter,
            frame=frame,
        ),
        timeout=_waits_default(60),
        instance_id=instance_id,
    )


async def type_secret(
    instance_id: str,
    selector: str,
    source: str,
    clear_first: bool = True,
    delay_ms: int = 50,
    frame: str | None = None,
) -> dict[str, Any]:
    """
    Type a secret you cannot see into an input field.

    The backend reads the secret from the first line of a local file and types it exactly
    as type_text types text (the field is focused and checked to hold the focus, and what
    it holds is read back), so the password never passes through you: it is not in the
    answer, an error, the backend log, the debug view, any tool answer or any file a tool
    writes (it is masked out of them, in its literal, URL-encoded and JSON-escaped
    forms, for the next 30 minutes and then no longer).

    What this does NOT give: the password is in the page's field, so a script YOU run in
    that page can read it back in a form no mask matches (base64, reversed), a page's own
    script sees it, and how long the call takes still tells its length. A secret shorter
    than four characters is not masked, and one that is a word this server uses in its
    own answers (true, success, instance_id, a parameter name) is refused. To type a STORED login's password use the `login`
    tool, which types it in a tab you cannot reach; there is no vault: source here.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector or XPath of the field. Searched in the page and its
            frames exactly as type_text does (a frame of another origin needs frame).
        source (str): The path of a local file (at most 4096 bytes, a regular file) whose
            first line is the secret. The vault, its audit log, the backend token, browser
            profiles and other credential stores are refused as files. A file has no hosts
            to check: which page it is typed into is your decision.
        clear_first (bool): Clear field before typing.
        delay_ms (int): Delay between keystrokes in milliseconds.
        frame (Optional[str]): A host or a path of the URL of the frame the field is in, as for type_text.

    Returns:
        Dict[str, Any]: {"typed": True} (plus "frame_url" for a field in a frame) when the characters were typed AND the field's
            own read-back showed them land; never the value or its length. Raises when
            nothing was typed, or the field did not take it.
    """
    if isinstance(delay_ms, str):
        delay_ms = int(delay_ms)
    tab = await _require_tab(rt.browser_manager, instance_id)
    try:
        return await rt._with_cdp_timeout(
            secret_typing.type_secret(
                tab,
                selector,
                source,
                type_text=rt.dom_handler.type_text,
                clear_first=clear_first,
                delay_ms=delay_ms,
                frame=frame,
            ),
            timeout=_waits_default(60),
            instance_id=instance_id,
        )
    except ToolError:
        raise
    except Exception as error:
        # Its class only reaches the caller: the text of an unknown failure could
        # carry the secret. The detail goes to the log, where the registry masks it.
        rt.debug_logger.log_error("element-interaction", "type_secret", error)
        raise ToolError(
            f"type_secret failed unexpectedly ({type(error).__name__}); "
            "the backend log has the detail"
        ) from None


async def paste_text(
    instance_id: str,
    selector: str,
    text: str,
    clear_first: bool = True,
    frame: str | None = None,
) -> bool | dict[str, Any]:
    """
    Paste text instantly into an input field.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector or XPath, resolved in the page's own document, which
            keeps the whole wait. Only when that wait is over with no match are the
            frames of the page's own origin searched, once (nested ones included), and
            the answer carries "frame_url"; an element only a frame of ANOTHER origin
            has is refused, naming it and the frame to pass. Matching in more than one
            frame is refused, naming them.
        text (str): Text to paste.
        clear_first (bool): Clear field before pasting.
        frame (Optional[str]): A host (github.com, which also names login.github.com) or a path (/appleauth, or host/path) of the URL of the frame the element is in: the frame is searched at once, whatever its origin, and the page's own document is not asked. The query and fragment are never matched. Blank means no frame. Needed for a frame of another origin (the refusal says which value to pass), and to pick one of several.

    Returns:
        bool | Dict[str, Any]: True — the text was pasted AND the page took it; for
            a field in a frame, {"pasted": True, "frame_url": ...}. Raises if the
            element's text did not move (a readonly/range/color control, a
            non-editable element, or a script that cancels the input).
    """
    tab = await _require_tab(rt.browser_manager, instance_id)
    return await rt._with_cdp_timeout(
        rt.dom_handler.paste_text(tab, selector, text, clear_first, frame),
        timeout=_waits_default(),
        instance_id=instance_id,
    )


async def select_option(
    instance_id: str,
    selector: str,
    value: str | None = None,
    text: str | None = None,
    index: Any | None = None,
    frame: str | None = None,
) -> dict[str, Any]:
    """
    Select an option from a dropdown, and report what the control now holds.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector for the select element, resolved in the page's own document, which
            keeps the whole wait. Only when that wait is over with no match are the
            frames of the page's own origin searched, once (nested ones included), and
            the answer carries "frame_url"; an element only a frame of ANOTHER origin
            has is refused, naming it and the frame to pass. Matching in more than one
            frame is refused, naming them.

        value (Optional[str]): Option value attribute (exact match).
        text (Optional[str]): Option text or label. Matched exactly first, then
            as a case-insensitive prefix; a disabled option is never matched.
        index (Optional[Any]): Option index (0-based). Can be string or int.
        frame (Optional[str]): A host (github.com, which also names login.github.com) or a path (/appleauth, or host/path) of the URL of the frame the element is in: the frame is searched at once, whatever its origin, and the page's own document is not asked. The query and fragment are never matched. Blank means no frame. Needed for a frame of another origin (the refusal says which value to pass), and to pick one of several.

    Returns:
        Dict[str, Any]: {"selector", "by", "selected_index", "selected_count",
            "option_count", "multiple", "changed"} (plus "frame_url" for a control in a frame). "by" is which criterion was
            used ("text", "value" or "index" — in that precedence). "changed" is
            false when the control was already on that option, which is a
            success. No option text or value is echoed back. Raises if the
            element is not a <select>, if no option matches, or if the page did
            not keep the selection.
            The "input" and "change" events this fires are UNTRUSTED
            (isTrusted: false), and are dispatched only when the selection
            actually moved. A page that gates on event.isTrusted will not react.
    """
    tab = await _require_tab(rt.browser_manager, instance_id)

    converted_index = None
    if index is not None:
        try:
            converted_index = int(index)
        except (ValueError, TypeError):
            raise CallerError(f"Invalid index value: {index}. Must be a number.")

    return await rt._with_cdp_timeout(
        rt.dom_handler.select_option(
            tab, selector, value, text, converted_index, frame
        ),
        timeout=_waits_default(),
        instance_id=instance_id,
    )


async def get_element_state(
    instance_id: str, selector: str, frame: str | None = None
) -> dict[str, Any]:
    """
    Get complete state of an element.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector or XPath, resolved in the page's own document, which
            keeps the whole wait. Only when that wait is over with no match are the
            frames of the page's own origin searched, once (nested ones included), and
            the answer carries "frame_url"; an element only a frame of ANOTHER origin
            has is refused, naming it and the frame to pass. Matching in more than one
            frame is refused, naming them.
        frame (Optional[str]): A host (github.com, which also names login.github.com) or a path (/appleauth, or host/path) of the URL of the frame the element is in: the frame is searched at once, whatever its origin, and the page's own document is not asked. The query and fragment are never matched. Blank means no frame. Needed for a frame of another origin (the refusal says which value to pass), and to pick one of several.

    Returns:
        Dict[str, Any]: Element state including attributes, style, position, etc.
            (plus "frame_url" for an element in a frame).
    """
    tab = await _require_tab(rt.browser_manager, instance_id)
    return await rt._with_cdp_timeout(
        rt.dom_handler.get_element_state(tab, selector, frame),
        timeout=_waits_default(),
        instance_id=instance_id,
    )


async def wait_for_element(
    instance_id: str,
    selector: str,
    timeout: int = 30000,
    visible: bool = True,
    text_content: str | None = None,
    frame: str | None = None,
) -> bool | dict[str, Any]:
    """
    Wait for an element to appear.

    Args:
        instance_id (str): Browser instance ID.
        selector (str): CSS selector or XPath, resolved in the page's own document, which
            keeps the whole wait. Only when that wait is over with no match are the
            frames of the page's own origin searched, once (nested ones included), and
            the answer carries "frame_url"; an element only a frame of ANOTHER origin
            has is refused, naming it and the frame to pass. Matching in more than one
            frame is refused, naming them.

        timeout (int): Timeout in ms (default 30000, max 60000). Most elements appear within 5-10s — only increase for very slow async content. Values above 60000 are capped.
        visible (bool): Wait for element to be visible.
        text_content (Optional[str]): Wait for specific text content.
        frame (Optional[str]): A host (github.com, which also names login.github.com) or a path (/appleauth, or host/path) of the URL of the frame the element is in: the frame is searched at once, whatever its origin, and the page's own document is not asked. The query and fragment are never matched. Blank means no frame. Needed for a frame of another origin (the refusal says which value to pass), and to pick one of several.

    Returns:
        bool | Dict[str, Any]: True if element found; for an element in a frame,
            {"found": True, "frame_url": ...}. False when none appeared in time.
    """
    timeout = rt._clamp_timeout(timeout, default=30_000)
    tab = await _require_tab(rt.browser_manager, instance_id)
    return await rt._with_cdp_timeout(
        rt.dom_handler.wait_for_element(
            tab, selector, timeout, visible, text_content, frame
        ),
        timeout=frame_reach.call_limit(timeout / 1000, rt.CDP_OPERATION_TIMEOUT),
        instance_id=instance_id,
    )


async def scroll_page(
    instance_id: str, direction: str = "down", amount: int = 500, smooth: bool = True
) -> dict[str, object]:
    """
    Scroll the page and report where it ended up.

    Waits for the position to stop changing before answering, so a smooth scroll
    is reported at where it LANDED, not where it had reached.

    Drives the page's REAL scroller, which is not always the document: a page
    laid out as an app shell (`body{overflow:hidden}` plus a scrolling `div`)
    is scrolled by that div, and the record names whichever element was driven.

    Args:
        instance_id (str): Browser instance ID.
        direction (str): 'down', 'up', 'left', 'right', 'top', or 'bottom'.
        amount (int): Pixels to scroll (ignored for 'top' and 'bottom'). A
            distance, never negative — the direction carries the sign.
        smooth (bool): Use smooth scrolling.

    Returns:
        Dict[str, object]: ``scrolled`` (the scroll OFFSET changed — a page that
        merely grew while standing still is not scrolled), ``at_edge`` (the
        scroller is as far as ``direction`` goes — true when there is nothing to
        scroll, i.e. ``max_scroll_y`` is 0), ``settled`` (the offset stopped
        changing within the budget; false means it was still moving),
        ``settle_seconds``, the requested ``direction``/``amount``/``smooth``,
        ``scroll_x_before``/``scroll_y_before``/``scroll_x_after``/
        ``scroll_y_after``/``max_scroll_x``/``max_scroll_y``, plus ``scroller``
        (``{tag, id, classes}`` of the element that was driven) and
        ``scroller_is_document`` (false when it was a nested scroller).
    """
    if isinstance(amount, str):
        amount = int(amount)
    tab = await _require_tab(rt.browser_manager, instance_id)
    return await rt._with_cdp_timeout(
        rt.dom_handler.scroll_page(tab, direction, amount, smooth),
        instance_id=instance_id,
    )


async def execute_script(
    instance_id: str,
    script: str,
    args: list[Any] | None = None,
    timeout_ms: int | None = None,
) -> dict[str, Any]:
    """
    Execute JavaScript source in the active page and return its value.

    The default exec-family tool; prefer a sibling when it fits — `inject_and_execute_script`
    (specific execution context), `call_javascript_function`/`execute_function_sequence`
    (invoke defined functions), `execute_python_in_browser` (Python), `execute_cdp_command` (raw CDP).

    ASYNC IS SUPPORTED (F-883). Top-level `await` works, and a Promise the script
    returns is awaited for you and answered with the value it resolves to:
    `return fetch(u).then(r => r.text())` and
    `const d = await (await fetch(u)).json(); return d.id;` both give you the data.
    A Promise that REJECTS raises with its reason — it is never reported as a
    success. A script that never settles is killed at `timeout_ms`, exactly like a
    blocking one; a Promise that settles AFTER `timeout_ms` is discarded and the
    instance stays usable. Note the flip side: a TRAILING expression that is a
    Promise is now awaited too — `fetch('/slow')` as the last statement blocks up
    to `timeout_ms` where it used to answer `{}` at once; write `void fetch(...)`
    for fire-and-forget. (Before this fix a returned Promise came back as `{}`
    and a rejection as `{}` with `success: true`.)

    ⚠️ Non-blocking code only. The script runs on the page's main thread, so
    anything that blocks it freezes the whole tab and makes every later call time
    out. Specifically:
      • NEVER use synchronous XHR — `xhr.open(url, false)`. Use `await fetch(url)`.
      • NEVER use infinite/blocking loops — `while(true)`, `for(;;)`, busy-waits.
      • NEVER call `alert()` / `confirm()` / `prompt()` — they block automation.
      • To UPLOAD FILES, use the `upload_file` tool — do NOT fetch blobs or build
        base64/DataTransfer here (mixed-content/CORS limits and can freeze the page).
      • Keep scripts small (< ~100KB); don't inline large payloads.

    A top-level `var` / `function` declaration still lands on the page: the source
    is evaluated as written first, and only Chrome's own "illegal return" /
    "await is only valid in async functions" complaint sends it round again inside
    an async wrapper.

    Args:
        instance_id (str): Browser instance ID.
        script (str): JavaScript to execute; non-blocking. Top-level 'return' and
            top-level 'await' are both OK.
        args (Optional[List[Any]]): Arguments passed to the script body.
        timeout_ms (Optional[int]): Max run time in ms (default 10000, max 60000).
            A blocking script — or a Promise that never settles — is killed at
            this limit instead of hanging the tab.

    Returns:
        Dict[str, Any]: {"success": bool, "result": Any, "error": Optional[str]}.
    """
    rejection = rt._script_rejection_reason(script)
    if rejection:
        return {"success": False, "result": None, "error": rejection}
    tab = await _require_tab(rt.browser_manager, instance_id)
    if timeout_ms is not None:
        timeout_s = (
            rt._clamp_timeout(timeout_ms, default=int(rt.EXECUTE_SCRIPT_TIMEOUT * 1000))
            / 1000
        )
    else:
        timeout_s = rt.EXECUTE_SCRIPT_TIMEOUT
    try:
        result = await rt._with_cdp_timeout(
            rt.dom_handler.execute_script(tab, script, args),
            timeout=timeout_s,
            instance_id=instance_id,
        )
        return {"success": True, "result": result, "error": None}
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(str(e))


async def get_page_content(
    instance_id: str, include_frames: bool = False
) -> dict[str, Any]:
    """
    Get page HTML and text content.

    Args:
        instance_id (str): Browser instance ID.
        include_frames (bool): Include iframe information.

    Returns:
        Dict[str, Any]: Page content including HTML, text, and metadata.
    """
    tab = await _require_tab(rt.browser_manager, instance_id)
    content = await rt._with_cdp_timeout(
        rt.dom_handler.get_page_content(tab, include_frames), instance_id=instance_id
    )

    return rt.response_handler.handle_response(
        content,
        "page_content",
        {"instance_id": instance_id, "include_frames": include_frames},
    )


#: The formats ``take_screenshot`` accepts, by every spelling it takes, mapped to
#: the one name nodriver and PIL are given (T-10043).
SCREENSHOT_FORMATS = {"png": "png", "jpeg": "jpeg", "jpg": "jpeg"}


async def _capture(
    tab: Tab, path: Path, instance_id: str, *, image_format: str, full_page: bool
) -> None:
    """``Tab.save_screenshot`` under the CDP budget, with Chrome's refusal of the
    capture raised as a ``ToolError`` naming Chrome's reason (T-10034, Sentry
    STEALTH-CHROME-DEVTOOLS-MCP-E7: ``Internal error`` and ``Session with given
    id not found`` escaped this tool as a raw ``ProtocolException``). A
    ``ToolError`` and not a ``CallerError``: the browser failed, not the
    caller's input, so it stays a Sentry issue.

    *image_format* and *full_page* are handed to nodriver every time (T-10043):
    its defaults are ``jpeg`` and the viewport, so a call that named neither
    wrote JPEG bytes into a ``.png`` and never captured beyond the viewport,
    whatever the caller asked for."""
    try:
        await rt._with_cdp_timeout(
            tab.save_screenshot(path, format=image_format, full_page=full_page),
            instance_id=instance_id,
        )
    except ProtocolException as error:
        raise ToolError(f"Chrome could not capture the page: {error}") from error


async def take_screenshot(
    instance_id: str,
    full_page: bool = False,
    format: str = "png",
    file_path: str | None = None,
    overwrite: bool = False,
) -> str | dict[str, Any]:
    """
    Take a screenshot of the page.

    Args:
        instance_id (str): Browser instance ID.
        full_page (bool): Capture full page (not just viewport).
        format (str): Image format ('png' or 'jpeg').
        file_path (Optional[str]): Optional file path to save screenshot to. Created owner-only (0600). Refused: a credential store, browser profile or this server's state (except ~/.stealth-mcp/shots, the folder for screenshots, and only that one); a folder code is loaded or started from (site-packages, the Python and virtual-environment trees, this package, startup and shell-profile folders); and a file name code runs by (.py, .pth, .bat, .ps1, .sh, .exe ...).
        overwrite (bool): Replace `file_path` if it already exists (default: False,
            an existing file is refused).

    Returns:
        Union[str, Dict]: File path if file_path provided, otherwise optimized base64 data or file info dict.
    """
    import io

    from PIL import Image

    # One spelling per format before anything reaches Chrome (T-10043): nodriver
    # renames only ``jpg``/``JPEG`` and hands any other value to CDP, which
    # answers ``Invalid image format`` -- a refusal of the CALLER's input that
    # would otherwise read as a browser failure.
    image_format = SCREENSHOT_FORMATS.get(format.lower())
    if image_format is None:
        raise CallerError(
            f"format={format!r} is not a screenshot format; accepted values are "
            "'png' and 'jpeg'."
        )
    tab = await _require_tab(rt.browser_manager, instance_id)

    if file_path:
        save_path, created = await precreate_private_off_loop(
            file_path,
            tool="take_screenshot",
            overwrite=overwrite,
            allow_under=screenshot_dir(),
        )
        try:
            await _capture(
                tab,
                save_path,
                instance_id,
                image_format=image_format,
                full_page=full_page,
            )
        except BaseException:
            discard_precreated(save_path, created)
            raise
        return f"Screenshot saved. AI agents should use the Read tool to view this image: {save_path!s}"

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_file:
        tmp_path = Path(tmp_file.name)

    try:
        # Lossless capture; the requested format is applied by the re-encode below.
        await _capture(
            tab, tmp_path, instance_id, image_format="png", full_page=full_page
        )

        with Image.open(tmp_path) as img:
            if img.mode in ("RGBA", "LA", "P") and image_format == "jpeg":
                background = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                background.paste(
                    img, mask=img.split()[-1] if img.mode in ("RGBA", "LA") else None
                )
                img = background

            output_buffer = io.BytesIO()

            if image_format == "jpeg":
                img.save(output_buffer, format="JPEG", quality=85, optimize=True)
            else:
                img.save(output_buffer, format="PNG", optimize=True)

            compressed_bytes = output_buffer.getvalue()

            base64_size = len(compressed_bytes) * 1.33
            estimated_tokens = int(base64_size / 4)

            if estimated_tokens > 20000:
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                screenshot_filename = (
                    f"screenshot_{timestamp}_{instance_id[:8]}.{image_format}"
                )
                screenshot_path = rt.response_handler.clone_dir / screenshot_filename

                with open(screenshot_path, "wb") as f:
                    f.write(compressed_bytes)

                file_size_kb = len(compressed_bytes) / 1024
                return {
                    "file_path": str(screenshot_path),
                    "filename": screenshot_filename,
                    "file_size_kb": round(file_size_kb, 2),
                    "estimated_tokens": estimated_tokens,
                    "reason": "Screenshot too large, automatically saved to file",
                    "message": f"Screenshot saved. AI agents should use the Read tool to view this image: {screenshot_path!s}",
                }

            return base64.b64encode(compressed_bytes).decode("utf-8")

    finally:
        if tmp_path.exists():
            os.unlink(tmp_path)


#: Surface order, which is the order ``server.py``'s binding loop registers them
#: in and therefore the order they appear in
#: ``SECTION_TOOLS["element-interaction"]``.
TOOLS = (
    query_elements,
    click_element,
    upload_file,
    type_text,
    type_secret,
    paste_text,
    select_option,
    get_element_state,
    wait_for_element,
    scroll_page,
    execute_script,
    get_page_content,
    take_screenshot,
)
