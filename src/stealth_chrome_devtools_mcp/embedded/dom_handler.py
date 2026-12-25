"""DOM manipulation and element interaction utilities."""

import asyncio
from pathlib import Path
from typing import Any

from nodriver import Tab

from stealth_chrome_devtools_mcp.embedded import (
    click_target,
    control_state,
    element_wait,
    frame_reach,
    frame_scope,
    page_natives,
    script_evaluation,
    scroll_position,
    text_entry,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.element_box import ElementBoxError
from stealth_chrome_devtools_mcp.embedded.element_resolution import (
    ElementDisconnected,
    act_on_current,
    detached_element,
    node_is_visible,
    refresh_element,
    require_connected_or,
    resolve_by_text,
    resolve_element,
    resolve_elements,
    retry_detached,
)
from stealth_chrome_devtools_mcp.embedded.models import ElementInfo, FramedElementInfo
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError


class DOMHandler:
    """Handles DOM queries and element interactions."""

    @staticmethod
    async def query_elements(  # noqa: C901,PLR0912,PLR0913,PLR0915  PERMANENT(stable-but-complex per stage0/metrics)
        tab: Tab,
        selector: str,
        text_filter: str | None = None,
        visible_only: bool = True,
        limit: Any | None = None,
        frame: str | None = None,
    ) -> list[ElementInfo]:
        """
        Query elements with advanced filtering.

        Args:
            tab (Tab): The browser tab object.
            selector (str): CSS or XPath selector for elements.
            text_filter (Optional[str]): Filter elements by text content.
            visible_only (bool): Only include visible elements.
            limit (Optional[Any]): Limit the number of results.
            frame (Optional[str]): Host or path of the URL of the frame to query.

        Returns:
            List[ElementInfo]: List of element information objects, each with
                ``frame_url`` when they are in a frame (``frame_reach``).
        """
        processed_limit = None
        if limit is not None:
            try:
                if isinstance(limit, int):
                    processed_limit = limit
                elif isinstance(limit, str) and limit.isdigit():
                    processed_limit = int(limit)
                elif isinstance(limit, str) and limit.strip() == "":
                    processed_limit = None
                else:
                    debug_logger.log_warning(
                        "DOMHandler",
                        "query_elements",
                        f"Invalid limit parameter: {limit} (type: {type(limit)})",
                    )
                    processed_limit = None
            except (ValueError, TypeError) as e:
                debug_logger.log_error(
                    "DOMHandler",
                    "query_elements",
                    e,
                    {"limit_value": limit, "limit_type": type(limit)},
                )
                processed_limit = None

        debug_logger.log_info(
            "DOMHandler",
            "query_elements",
            f"Starting query with selector: {selector}",
            {
                "text_filter": text_filter,
                "visible_only": visible_only,
                "limit": limit,
                "processed_limit": processed_limit,
            },
        )
        try:
            # CSS or XPath is decided inside element_resolution (F-831), so both
            # inherit its stale-document/handler-race recovery. This used to
            # branch on ``selector.startswith("//")`` and call ``tab.xpath``
            # directly -- a second, unprotected way to resolve a selector that
            # only this one tool had.
            listing = await frame_reach.locate_all(
                tab, selector, frame, None, resolve_elements
            )
            if listing is None:
                return []
            where, elements = listing
            tab = where.tab
            debug_logger.log_info(
                "DOMHandler",
                "query_elements",
                f"Selector resolved to {len(elements)} elements",
            )

            results = []
            for idx, elem in enumerate(elements):
                try:
                    # NEVER ``elem.update()``: it is a DOM.getDocument (F-884).
                    # With ``visible_only`` the visibility read below is the
                    # connectivity read too (that script answers ``no`` for a
                    # node that is not in a document): one read per row.
                    if not await refresh_element(
                        tab, elem, read_connectivity=not visible_only
                    ):
                        # The page removed or replaced it after the resolution
                        # (T-10034, STEALTH-…-EP). A listing answers with what
                        # IS on the page, so it is dropped rather than described
                        # from a stale node; re-resolving would restart the whole
                        # listing per departure. A page race: info, not ERROR.
                        debug_logger.log_info(
                            "dom_handler",
                            "query_elements",
                            f"Element {idx} left the document after resolution; "
                            "dropped from the result",
                        )
                        continue

                    tag_name = elem.tag_name if hasattr(elem, "tag_name") else "unknown"
                    text_content = elem.text_all if hasattr(elem, "text_all") else ""
                    attrs = elem.attrs if hasattr(elem, "attrs") else {}

                    if text_filter and text_filter.lower() not in text_content.lower():
                        continue

                    is_visible = True
                    if visible_only:
                        # A read that failed raises (``node_is_visible``): it is
                        # not "visible", and no catch here may say it is.
                        is_visible = await node_is_visible(elem, "the element")
                        if not is_visible:
                            continue

                    bbox = None
                    try:
                        position = await elem.get_position()
                        if position:
                            bbox = {
                                "x": position.x,
                                "y": position.y,
                                "width": position.width,
                                "height": position.height,
                            }
                    except (
                        AttributeError,
                        RuntimeError,
                        ConnectionError,
                        Exception,
                    ) as e:
                        debug_logger.log_info(
                            "dom_handler",
                            "query_elements",
                            f"Position unavailable for element: {type(e).__name__}",
                        )

                    is_clickable = False

                    children_count = 0
                    try:
                        if hasattr(elem, "children"):
                            children = elem.children
                            children_count = len(children) if children else 0
                    except (AttributeError, TypeError):
                        pass  # children property not iterable or element detached

                    element_info = (
                        ElementInfo if where.url is None else FramedElementInfo
                    )(
                        selector=selector,
                        tag_name=tag_name,
                        text=text_content[:500] if text_content else None,
                        attributes=attrs or {},
                        is_visible=is_visible,
                        is_clickable=is_clickable,
                        bounding_box=bbox,
                        children_count=children_count,
                        **({} if where.url is None else {"frame_url": where.url}),
                    )

                    results.append(element_info)

                    if processed_limit and len(results) >= processed_limit:
                        debug_logger.log_info(
                            "DOMHandler",
                            "query_elements",
                            f"Reached limit of {processed_limit} results",
                        )
                        break

                except ToolError as unreadable:
                    # A connectivity read that FAILED (``refresh_element``,
                    # T-10284) is neither a departure nor a failure this loop may
                    # absorb. The handler below logs an element it cannot describe
                    # and moves on, which here would answer "not on the page" for a
                    # node that may be (a getter that throws on a connected one),
                    # silently. Only the page's own ``no`` drops an element; an
                    # unreadable one fails the listing, saying which.
                    raise ToolError(
                        f"element {idx} of {selector!r}: {unreadable}"
                    ) from unreadable
                except Exception as elem_error:
                    debug_logger.log_error(
                        "DOMHandler",
                        "query_elements",
                        elem_error,
                        {"element_index": idx, "selector": selector},
                    )
                    continue

            debug_logger.log_info(
                "DOMHandler", "query_elements", f"Returning {len(results)} results"
            )
            return results

        except ToolError:
            # The resolution layer already raised THE canonical error for this
            # selector, names the selector itself, and logged its own diagnosis.
            # Re-wrapping would spell the selector twice in one message and bury
            # that diagnosis under a generic prefix.
            raise
        except Exception as e:
            debug_logger.log_error(
                "DOMHandler",
                "query_elements",
                e,
                {"selector": selector, "tab": str(tab)},
            )
            raise ToolError(
                f"Failed to query elements for selector {selector!r}: {e!s}"
            ) from e

    @staticmethod
    async def click_element(
        tab: Tab,
        selector: str,
        text_match: str | None = None,
        timeout: int = 10000,  # noqa: ASYNC109  plan_M7
        frame: str | None = None,
    ) -> dict[str, Any]:
        """
        Click an element with smart retry logic, in the page or in a frame.

        The selector is searched in the page's own document for the whole wait, then
        once in the frames of the page's origin (``frame_reach``); ``frame`` (a host
        or a path of a frame's URL) acts in that frame at once, whatever its origin,
        and the answer of a click in a frame carries ``frame_url``.
        ``text_match`` is matched in the page itself, never in a frame.

        Where the click WENT belongs to ``click_target``; what lives here is the
        ORDER (F-876). The aim is read once, AFTER ``scroll_into_view`` and
        BEFORE the click, so the record describes the page the click was aimed
        at: reading it afterwards would describe a page the click may already
        have changed, and a ``display:none`` target has no box left to ask
        about. The synthetic fallback is kept — for such a target it is the only
        thing that reaches the element at all — and is now LABELLED rather than
        silent.

        **The element leaving the page (T-10034, STEALTH-…-ER).** The page can
        remove or replace the element between its resolution and its use. The
        DISPATCH BOUNDARY is the click's first input, recorded explicitly:
        ``click_target.InputSent`` turns true in ``click_target._send_mouse``
        just before the first ``Input.dispatchMouseEvent`` (a probe
        ``mouseMoved``, or the plain path's press). Until then everything only
        reads or scrolls, so ``element_resolution.retry_detached`` re-runs the
        whole attempt against the element the page holds NOW, bounded, and
        within ONE deadline: the caller's ``timeout`` spans every attempt's
        resolution. From the first input on — and for the synthetic
        ``el.click()``, which is input too — a failure is never re-run and never
        answered with the synthetic click: it raises, saying the click may have
        reached the page and was not repeated.

        Args:
            tab (Tab): The browser tab object.
            selector (str): CSS selector for the element.
            text_match (Optional[str]): Match element by text content.
            timeout (int): Timeout in milliseconds, for the whole resolution
                across re-runs (the text path spends it too).
            frame (Optional[str]): Host or path of the URL of the frame to click in.

        Returns:
            Dict[str, Any]: where the click went — see ``click_target.record``.

        Raises:
            ToolError: the selector resolved to nothing, the page could not
                be asked where a click on it would land, the element left the
                page before any input (after the bounded re-runs), or a click
                failed after input may have reached the page (at once).
        """
        try:
            if text_match and frame_reach.given(frame):
                raise ToolError("text_match cannot be used with frame")

            async def attempt(
                budget: float,
            ) -> tuple[dict[str, object], str, str | None]:
                if text_match:
                    found = await resolve_by_text(
                        tab, text_match, best_match=True, timeout=budget
                    )
                    if not found:
                        raise ToolError(f"Element not found: {selector}")
                    at = frame_reach.Reached(tab, None, None, found)
                else:
                    at = await frame_reach.find(
                        tab, selector, frame, budget, resolve_element
                    )
                element = at.element
                with frame_scope.within(at.tab, at.scope):
                    await element.scroll_into_view()
                    await asyncio.sleep(0.5)
                    aim = await DOMHandler._aim(element, selector)
                    dispatch = await DOMHandler._dispatch_click(
                        at.tab, element, selector, aim
                    )
                return aim, dispatch, at.url

            try:
                aim, dispatch, url = await retry_detached(
                    f"click {selector!r}", attempt, timeout / 1000
                )
            except Exception as exc:
                # A raw departure only ever escapes BEFORE any input
                # (``_dispatch_click`` wraps everything after it), so this one
                # is "nothing was clicked", after the bounded re-runs.
                if detached_element(exc) is not None:
                    raise ToolError(
                        f"'{selector}' left the page each time it was resolved, "
                        "before any input was sent, so nothing was clicked; "
                        "query it again once the page settles"
                    ) from exc
                if detached_element(exc.__cause__) is not None:
                    raise ToolError(
                        f"'{selector}' left the page while it was being clicked; "
                        "input may already have reached the page, so the click "
                        "was not repeated. Query the element again before acting "
                        "on it"
                    ) from exc
                raise

            record = click_target.record(selector, aim, dispatch)
            return record if url is None else {**record, "frame_url": url}

        except Exception as e:
            raise ToolError(f"Failed to click element: {e!s}")

    @staticmethod
    async def _aim(element: Any, selector: str) -> dict[str, object]:
        """``click_target.aim``, raising the departure when the page says it left.

        A node the page removed still answers the read through the script's
        reference to it, with no box -- the same answer a ``display:none``
        target gives (T-10034, STEALTH-…-ER). ``isConnected`` tells them apart,
        and a departure is raised as ``ElementDisconnected``, which
        ``detached_element`` classifies like Chrome's own reply: nothing has
        been sent yet, so ``retry_detached`` re-resolves it. Only the page's
        ``no`` is a departure: a read that failed is a ``ToolError``
        (``click_target.connectivity``), and nothing is re-resolved or sent.
        """
        aim = await click_target.aim(element, selector)
        if not click_target.connectivity(aim.get("connected"), f"'{selector}'"):
            raise ElementDisconnected(f"'{selector}' is no longer in its document")
        return aim

    @staticmethod
    async def _dispatch_click(
        tab: Tab, element: Any, selector: str, aim: dict[str, object]
    ) -> str:
        """The coordinate click, or the synthetic one when NO input went out.

        ``click_target.click`` raises a plain error only before its press; what
        decides whether the synthetic ``el.click()`` may answer it is
        ``InputSent``, not the error: once any input was sent (a probe move, or
        the plain path's press and release), a second, synthetic click could
        land on top of a delivered one. Every failure from then on — and of the
        synthetic click itself — becomes a ``ToolError``, which is never re-run.
        A departure with nothing sent propagates raw, for the caller to re-run.

        A node removed AFTER the aim fails its quad read with the same error a
        ``display:none`` one does, so the synthetic click asks the page itself,
        in the same page-side call, whether the node is still in its document
        (``click_target.synthetic_click``). Its ``False`` is a departure before
        any input and is raised as ``ElementDisconnected`` for the re-run.
        """
        ledger = click_target.InputSent()
        try:
            await click_target.click(tab, element, selector, aim, ledger)
        except page_natives.ReadError as failed:
            # A probe read (``page_natives.run``) that failed: once input went
            # out, that is the same "may have reached the page" as any other
            # failure here; before it, nothing was sent.
            if ledger.sent:
                raise ToolError(
                    f"click on '{selector}' failed after input was sent "
                    f"({type(failed).__name__}); it may have reached the page, "
                    "so it was not repeated"
                ) from failed
            raise
        except ToolError:
            raise
        except Exception as e:
            if ledger.sent:
                raise ToolError(
                    f"click on '{selector}' failed after input was sent "
                    f"({type(e).__name__}); it may have reached the page, so it "
                    "was not repeated"
                ) from e
            if detached_element(e) is not None:
                raise
            debug_logger.log_debug("dom_handler", "click_element", str(e))
            try:
                clicked = await click_target.synthetic_click(element, selector, ledger)
            except page_natives.ReadError as failed:
                raise ToolError(
                    f"the synthetic click on '{selector}' failed "
                    f"({type(failed).__name__}); it may have reached the page, "
                    "so it was not repeated"
                ) from failed
            except ToolError:
                raise
            except Exception as synthetic:
                raise ToolError(
                    f"the synthetic click on '{selector}' failed "
                    f"({type(synthetic).__name__}); it may have reached the page, "
                    "so it was not repeated"
                ) from synthetic
            if not clicked:
                raise ElementDisconnected(
                    f"'{selector}' left its document before the synthetic click"
                )
            return click_target.SYNTHETIC
        return click_target.COORDINATE

    @staticmethod
    async def upload_file(
        tab: Tab,
        selector: str,
        file_paths: list[str],
        timeout: int = 10000,  # noqa: ASYNC109  plan_M7
        frame: str | None = None,
    ) -> dict[str, Any]:
        """
        Attach local file(s) to a file input via CDP (DOM.setFileInputFiles).

        The correct, non-blocking way to upload: it sets the files directly on
        the input without touching the network or the renderer's main thread
        (unlike fetch/base64/DataTransfer hacks run through execute_script).

        What the input IS and HOLDS belongs to ``control_state``; what lives
        here is the ORDER (F-877, T-23749), whose why is stated there.

        Args:
            tab (Tab): The browser tab object.
            selector (str): CSS selector or XPath for the <input type="file">.
            file_paths (List[str]): Absolute paths of the file(s) to attach.
            timeout (int): Element lookup timeout in milliseconds.
            frame (Optional[str]): Host or path of the URL of the frame it is in.

        Returns:
            Dict[str, Any]: what the input holds — see
                ``control_state.upload_record`` (plus ``frame_url`` in a frame).

        Raises:
            ToolError: a path does not exist, the selector resolved to something
                that is not a file input, or the input holds a different number
                of files than were sent.
        """
        try:
            if not file_paths:
                raise ToolError("No file paths provided")

            resolved: list[str] = []
            for position, raw_path in enumerate(file_paths, start=1):
                path = Path(str(raw_path)).expanduser()  # noqa: ASYNC240  plan_M7
                if not path.is_file():
                    # Shape and position, never the path (F-877): an absolute
                    # path names the operating user, and this message reaches
                    # the caller, the debug ring and Sentry exactly as the
                    # leaf's do. The suffix stays — a file TYPE, not a name.
                    raise ToolError(
                        f"File not found: path {position} of {len(file_paths)} "
                        f"does not exist ({len(str(path))} characters, suffix "
                        f"{path.suffix or 'none'!r})"
                    )
                resolved.append(str(path.resolve()))

            async def attach(element: Any) -> dict[str, object]:
                return await control_state.attach_files(element, selector, resolved)

            where = frame_reach.Locator(tab, selector, frame)
            facts = await act_on_current(
                tab,
                selector,
                attach,
                noun="File input",
                verb="attached",
                timeout=timeout / 1000,
                locate=where,
            )
            control_state.verify_attached(selector, len(resolved), facts)

            record = control_state.upload_record(selector, len(resolved), facts)
            return frame_reach.tagged(record, where.url)

        except Exception as e:
            raise ToolError(f"Failed to upload file: {e!s}")

    @staticmethod
    async def type_text(  # noqa: PLR0913  PERMANENT(function interface)
        tab: Tab,
        selector: str,
        text: str,
        clear_first: bool = True,
        delay_ms: int = 50,
        parse_newlines: bool = False,
        shift_enter: bool = False,
        frame: str | None = None,
    ) -> bool | dict[str, Any]:
        """
        Type text with human-like delays and optional newline parsing.

        Every key press, the order of a line's characters and its Enter, and the
        "did the page take it" check belong to ``text_entry.type_lines`` (F-873,
        T-24641): what lives here is the resolve. A field the page replaced after
        it was resolved is re-resolved before the first key only; once a key is
        out, the call stops with the number of keys that went where.

        Args:
            tab (Tab): The browser tab object.
            selector (str): CSS selector for the input element.
            text (str): Text to type.
            clear_first (bool): Clear input before typing.
            delay_ms (int): Delay between keystrokes in milliseconds.
            parse_newlines (bool): If True, parse \n as Enter key presses.
            shift_enter (bool): If True, use Shift+Enter instead of Enter
                (for chat apps).
            frame: A host or a path of the URL of the frame the field is in
                (``frame_reach``); blank means none.

        Returns:
            bool: True \u2014 the characters were typed AND the page took them; for a
                field in a frame, ``{"typed": True, "frame_url": ...}`` instead.

        Raises:
            ToolError: the selector resolved to nothing, the element could not
                be read back, or every key event was delivered and the
                element's text did not move.
        """
        try:
            async with frame_reach.reach(
                tab, selector, frame, resolve=resolve_element
            ) as at:
                await text_entry.type_lines(
                    at.tab,
                    at.element,
                    selector,
                    text,
                    clear_first=clear_first,
                    delay=delay_ms / 1000,
                    parse_newlines=parse_newlines,
                    shift_enter=shift_enter,
                )

            return True if at.url is None else {"typed": True, "frame_url": at.url}

        except Exception as e:
            raise ToolError(f"Failed to type text: {e!s}")

    @staticmethod
    async def paste_text(
        tab: Tab,
        selector: str,
        text: str,
        clear_first: bool = True,
        frame: str | None = None,
    ) -> bool | dict[str, Any]:
        """
        Paste text instantly using nodriver's insert_text method.
        This is much faster than typing character by character.

        The read-back that decides whether the page TOOK the text is
        ``text_entry``'s, shared with ``type_text`` (F-876): the baseline is read
        AFTER the clear — a baseline read before it would be the preset value,
        and a control that refused everything would still look like it had moved
        — and an empty ``text`` is skipped, because pasting nothing that changes
        nothing is not a refusal.

        Args:
            tab (Tab): The browser tab object.
            selector (str): CSS selector for the input element.
            text (str): Text to paste.
            clear_first (bool): Clear input before pasting.
            frame (Optional[str]): Host or path of the URL of the frame it is in.

        Returns:
            bool: True — the text was pasted AND the page took it; for a field in
                a frame, ``{"pasted": True, "frame_url": ...}`` instead.

        Raises:
            ToolError: the selector resolved to nothing, the element could not
                be read back, or the insert was delivered and the element's text
                did not move.
        """
        try:
            async with frame_reach.reach(
                tab, selector, frame, resolve=resolve_element
            ) as at:
                await text_entry.paste(
                    at.tab, at.element, selector, text, clear_first=clear_first
                )

            return True if at.url is None else {"pasted": True, "frame_url": at.url}

        except Exception as e:
            raise ToolError(f"Failed to paste text: {e!s}")

    @staticmethod
    async def select_option(  # noqa: PLR0913  PERMANENT(function interface)
        tab: Tab,
        selector: str,
        value: str | None = None,
        text: str | None = None,
        index: int | None = None,
        frame: str | None = None,
    ) -> dict[str, Any]:
        """
        Select an option from a dropdown, and report what the control now holds.

        Which option a criterion names, and whether the control took it, belong
        to ``control_state``; what lives here is the ORDER (F-877) — read
        before any write, read back after the events — and why each half of it
        is load-bearing is stated there. Criterion precedence: text, value,
        index.

        Args:
            tab (Tab): The browser tab object.
            selector (str): CSS selector for the select element.
            value (Optional[str]): Option value to select.
            text (Optional[str]): Option text (or label) to select.
            index (Optional[int]): Option index to select.
            frame (Optional[str]): Host or path of the URL of the frame it is in.

        Returns:
            Dict[str, Any]: what the control holds — see
                ``control_state.select_record`` (plus ``frame_url`` in a frame).

        Raises:
            ToolError: the selector resolved to nothing or to a non-``<select>``,
                no option matches the criterion, the options changed underneath,
                or the control did not keep the selection.
        """

        async def select(select_element: Any) -> dict[str, Any]:
            if text is not None:
                by = control_state.BY_TEXT
            elif value is not None:
                by = control_state.BY_VALUE
            elif index is not None:
                by = control_state.BY_INDEX
            else:
                raise ToolError(
                    "No selection criteria provided (value, text, or index)"
                )

            before = await control_state.read_select(select_element, selector)
            options = control_state.options_of(before)
            target = control_state.resolve_option(
                options, by=by, value=value, text=text, index=index
            )
            control_state.verify_matched(selector, by, before, target, index)

            after = await control_state.apply_selection(
                select_element,
                selector,
                target,
                control_state.value_at(options, target),
            )
            control_state.verify_selected(selector, target, after)

            return control_state.select_record(selector, by, before, after)

        try:
            where = frame_reach.Locator(tab, selector, frame)
            record = await act_on_current(
                tab,
                selector,
                select,
                noun="Select element",
                verb="selected",
                locate=where,
            )
            return frame_reach.tagged(record, where.url)
        except Exception as e:
            raise ToolError(f"Failed to select option: {e!s}")

    @staticmethod
    async def get_element_state(
        tab: Tab, selector: str, frame: str | None = None
    ) -> dict[str, Any]:
        """
        Get complete state of an element.

        Args:
            tab (Tab): The browser tab object.
            selector (str): CSS selector for the element.
            frame (Optional[str]): Host or path of the URL of the frame it is in.

        Returns:
            Dict[str, Any]: Dictionary of element state properties (plus
                ``frame_url`` for an element in a frame).
        """
        where = frame_reach.Locator(tab, selector, frame)

        async def read(element: Any) -> dict[str, Any]:
            if not await refresh_element(where.tab, element):
                raise ElementDisconnected(f"'{selector}' is gone from its document")
            try:
                return await DOMHandler._state_of(element)
            except ElementBoxError as no_box:
                # Replaced since (read on its successor), or layout lagging its
                # insertion (measured under churn: the same read works a moment
                # later), or rendering nothing (it fails again).
                await require_connected_or(element, no_box)
                return await DOMHandler._state_of(element)

        try:
            state = await act_on_current(
                tab, selector, read, noun="Element", verb="read", locate=where
            )
            return frame_reach.tagged(state, where.url)
        except Exception as e:
            raise ToolError(f"Failed to get element state: {e!s}")

    @staticmethod
    async def _state_of(element: Any) -> dict[str, Any]:
        """The state record of an element that was just found to be in the page."""
        return {
            "tag_name": element.tag_name if hasattr(element, "tag_name") else "unknown",
            "text": element.text if hasattr(element, "text") else "",
            "text_all": element.text_all if hasattr(element, "text_all") else "",
            "attributes": element.attrs if hasattr(element, "attrs") else {},
            "is_visible": True,
            "is_clickable": False,
            "is_enabled": True,
            "value": element.attrs.get("value") if hasattr(element, "attrs") else None,
            "href": element.attrs.get("href") if hasattr(element, "attrs") else None,
            "src": element.attrs.get("src") if hasattr(element, "attrs") else None,
            "class": element.attrs.get("class") if hasattr(element, "attrs") else None,
            "id": element.attrs.get("id") if hasattr(element, "attrs") else None,
            "position": await element.get_position()
            if hasattr(element, "get_position")
            else None,
            "computed_style": {},
            "children_count": len(element.children)
            if hasattr(element, "children") and element.children
            else 0,
            "parent_tag": None,
        }

    @staticmethod
    async def wait_for_element(  # noqa: PLR0913  PERMANENT(function interface)
        tab: Tab,
        selector: str,
        timeout: int = 30000,  # noqa: ASYNC109  plan_M7
        visible: bool = True,
        text_content: str | None = None,
        frame: str | None = None,
    ) -> bool | dict[str, Any]:
        """
        Wait for element to appear and match conditions (``element_wait``).

        Args:
            tab (Tab): The browser tab object.
            selector (str): CSS selector for the element.
            timeout (int): Timeout in milliseconds.
            visible (bool): Wait for element to be visible.
            text_content (Optional[str]): Wait for element to contain text.
            frame (Optional[str]): Host or path of the URL of the frame to look in.

        Returns:
            bool: True if element matches conditions, False otherwise; for an
                element in a frame, ``{"found": True, "frame_url": ...}``.
        """
        return await element_wait.wait(
            tab, selector, timeout, visible, text_content, frame
        )

    @staticmethod
    async def execute_script(
        tab: Tab, script: str, args: list[Any] | None = None
    ) -> Any:
        """
        Execute caller-authored JavaScript in the page and return its value.

        A one-line delegation to ``script_evaluation.run`` — THE one home for
        running caller JS and reading its answer (F-795/F-812/F-832/F-883). It
        moved out of this file when F-883 gave the seam a fourth decision to
        carry (a Promise is a value, and a script may ``await``) and this file
        was at 997 of its 1000-LOC budget; what stays here is the handler's
        delegation, so every other DOM tool still reaches the page through the
        one object it always did.

        Args:
            tab (Tab): The browser tab object.
            script (str): JavaScript code to execute.
            args (Optional[List[Any]]): Arguments for the script.

        Returns:
            Any: Result of script execution, as a plain JSON value (F-832),
            with a returned Promise resolved to what it resolves to (F-883).
        """
        return await script_evaluation.run(tab, script, args)

    @staticmethod
    async def get_page_content(
        tab: Tab, include_frames: bool = False
    ) -> dict[str, str]:
        """
        Get page HTML and text content.

        Args:
            tab (Tab): The browser tab object.
            include_frames (bool): Include iframe contents.

        Returns:
            Dict[str, str]: Dictionary with page content.
        """
        try:
            html = await tab.get_content()
            text = await tab.evaluate("document.body.innerText")

            content = {
                "html": html,
                "text": text,
                "url": await tab.evaluate("window.location.href"),
                "title": await tab.evaluate("document.title"),
            }

            if include_frames:
                frames = []
                iframe_elements = await resolve_elements(tab, "iframe")

                for i, iframe in enumerate(iframe_elements):
                    try:
                        src = (
                            iframe.attrs.get("src")
                            if hasattr(iframe, "attrs")
                            else None
                        )
                        if src:
                            frames.append(
                                {
                                    "index": i,
                                    "src": src,
                                    "id": iframe.attrs.get("id")
                                    if hasattr(iframe, "attrs")
                                    else None,
                                    "name": iframe.attrs.get("name")
                                    if hasattr(iframe, "attrs")
                                    else None,
                                }
                            )
                    except Exception as e:
                        debug_logger.log_debug(
                            "dom_handler", "get_page_content", str(e)
                        )
                        continue

                content["frames"] = frames

            return content

        except Exception as e:
            raise ToolError(f"Failed to get page content: {e!s}")

    @staticmethod
    async def scroll_page(
        tab: Tab, direction: str = "down", amount: int = 500, smooth: bool = True
    ) -> dict[str, object]:
        """
        Scroll the page and report where it actually ended up (F-875, F-878).

        The answer used to be an unconditional ``True``, which reported that the
        evaluate did not throw while promising that the page scrolled — three
        different states wearing one word. It is a record now: the position
        before and after, the page's extent, the element that was driven, and
        what was asked for, so "arrived", "still moving when the budget ran out"
        and "there was nothing to scroll" are all sayable. Picking the scroller,
        reading its position and waiting for it to stop are all
        ``scroll_position``'s; this method owns the budget and the record.

        Args:
            tab (Tab): The browser tab object.
            direction (str): 'down', 'up', 'right', 'left', 'top' or 'bottom'.
            amount (int): Pixels to scroll (ignored for 'top' and 'bottom'); a
                distance, never negative.
            smooth (bool): Use smooth scrolling.

        Returns:
            Dict[str, object]: ``scrolled`` (the scroll OFFSET changed, never
            the extent), ``at_edge``, ``settled`` (the offset stopped moving
            within the budget), ``settle_seconds``, the requested
            ``direction``/``amount``/``smooth``, the six offsets, and
            ``scroller``/``scroller_is_document`` — see the tool's own
            docstring.

        Raises:
            ToolError: an invalid direction or a negative amount (both decided
            before any round trip), or an operational failure of the evaluate
            itself. A page with nothing to scroll is NOT one of these: a
            one-viewport document is a legitimate page, and it is reported.
        """
        try:
            # ONE pick per call, and it validates first: an invalid direction or
            # a negative amount must cost no round trip at all — not even this
            # one, which since F-878 is the first (F-875 guarded the before-read
            # by building the script first; the pick now stands in that place).
            on = await scroll_position.scroller(tab, direction, amount)
            scroll_js = scroll_position.script(direction, amount, smooth, on)
            before = (await scroll_position.read(tab, on)).position
            # ONE round trip: arms the end-of-scroll latch ON THE SCROLLER and
            # scrolls it.
            scrolled = await scroll_position.start(tab, scroll_js)
            # The page's own answer to "will anything move", not a guess from
            # the offsets: a scroll that moves nothing never fires `scrollend`,
            # so waiting for one would burn the whole budget. This is what keeps
            # a one-viewport page and an instant scroll on the fast path.
            settled = await scroll_position.settle(
                tab,
                before,
                awaiting_end=scrolled.moves and scrolled.supported,
                start_grace=None if scrolled.moves else 0.0,
                on=on,
            )
            after = settled.position
            return {
                # OFFSETS only, and only when both readings are about the same
                # element — ``Position.moved_from`` is the one home for that
                # comparison and its docstring is the why.
                "scrolled": after.moved_from(before),
                "at_edge": after.at_edge(direction),
                "settled": settled.settled,
                "settle_seconds": round(settled.seconds, 3),
                "direction": direction,
                "amount": amount,
                "smooth": smooth,
                "scroll_x_before": before.x,
                "scroll_y_before": before.y,
                "scroll_x_after": after.x,
                "scroll_y_after": after.y,
                "max_scroll_x": after.max_x,
                "max_scroll_y": after.max_y,
                # Both from the FINAL READ, never from the pick: a path that
                # went stale fell back to the document, and the record has to
                # name what it actually drove (F-878).
                "scroller": after.descriptor,
                "scroller_is_document": after.is_document,
            }

        except ToolError:
            # ``scroll_position.script``/``read`` already speak the error
            # convention and already name what went wrong. Re-wrapping them
            # doubled the message ("Failed to scroll page: Invalid scroll
            # direction: …") and dropped the cause.
            raise
        except Exception as e:
            raise ToolError(f"Failed to scroll page: {e!s}") from e
