"""Tool registry: the one registration + section-gating mechanism for the MCP
tool surface (F-101/F-505/F-612).

``server.py`` builds a :class:`ToolRegistry` around the FastMCP app and exposes
its ``section_tool`` decorator; every tool registers through that single path,
which stamps M3's per-call correlation id (``with_correlation_id``, F-308),
makes the return payload encodable (``_surrogate_safe_returns``, F-823) and
records the tool's section in ``SECTION_TOOLS``. ``apply_disabled_sections``
unregisters whole sections at startup per the ``--disable-sections`` / env
policy.

Verb taxonomy (F-760) — the ONE tool-naming rule, documented here and handed to
M14. Tools are NOT renamed in Ph1; renames happen once, at the Ph2 per-section
move, from this taxonomy:

* ``list_*``                              — enumerate many
* ``get_*``                               — fetch one / detail
* ``create_*`` / ``spawn_*``              — make
* ``execute_*`` / ``call_*``              — run code
* ``extract_*`` / ``clone_*``             — element capture
* ``set_*`` / ``modify_*`` / ``clear_*``  — mutate
* ``discover_*`` / ``inspect_*``          — introspect

Two surfaces, one backend (F-700): the MCP tool surface (this registry) drives
the browser for an AI client; the ops ``cli`` inspects and operates the same
backend for a human and never reimplements browser logic. They are deliberately
separate surfaces over one backend — not merged.
"""

import functools
import inspect
from collections import defaultdict

from fastmcp.tools import Tool

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_seal,
    secret_registry,
    tab_binding,
    vault_mode,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.logging_setup import with_correlation_id
from stealth_chrome_devtools_mcp.embedded.response_handler import surrogate_safe

DISABLED_SECTIONS: set[str] = set()
SECTION_TOOLS: dict[str, list[str]] = defaultdict(list)


def _surrogate_safe_returns(func):
    """Wrap a tool so its payload cannot carry a lone surrogate out (F-823).

    ``section_tool`` is the one path every tool return travels, and the crash
    it prevents is not a large-response problem: FastMCP UTF-8 encodes the
    result of EVERY tool (``pydantic_core.to_json(data, fallback=str)``), and
    UTF-8 has no encoding for the unpaired ``\\ud83d`` a page hands back when
    something sliced an emoji in half. Sentry caught it on ``execute_script``,
    which never touches ``ResponseHandler`` — so the repair has to sit here,
    where every tool passes, not in the large-response path.

    The policy itself is not duplicated: ``response_handler.surrogate_safe`` is
    the one implementation, and ``json_safe`` calls the same helper so the
    spill file gets the same treatment. This function is only the plumbing that
    puts it on the return path — and it is deliberately the *inner* wrapper, so
    the repair happens inside the correlation-id context that logs the call.

    Mirrors ``with_correlation_id``'s async/sync split for the same reason
    (Python has no one syntax that both ``await``s and doesn't), and keeps
    ``functools.wraps`` so the schema FastMCP introspects is unchanged.
    """
    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args: object, **kwargs: object) -> object:
            return surrogate_safe(await func(*args, **kwargs))

        return async_wrapper

    @functools.wraps(func)
    def sync_wrapper(*args: object, **kwargs: object) -> object:
        return surrogate_safe(func(*args, **kwargs))

    return sync_wrapper


def _masking_secrets(func):
    """Mask every registered secret out of a tool's answer and its errors (T-25100).

    The log, the debug ring and the error report already pass their text through
    :mod:`secret_registry`. The fourth place a secret reaches a model is a tool's own
    answer: a page the agent typed a password into hands it back to
    ``execute_script("pw.value")``, ``get_page_content`` and the network record of the
    form's POST, so a guarantee that stops at ``type_secret``'s own return is not one.
    ``section_tool`` is where every return passes, so the masking is here and not in
    the tools. Values only: a dict's KEYS are how the caller reads the answer (an
    instance id, a field name), and a secret equal to one must not rename it. An
    error's message is masked in place (``args``): the exception itself is
    the one that was raised, with its cause chain, which error classification reads.
    With nothing registered a call pays one truthiness check and gets its own object
    back.
    """

    def mask_in_place(error: Exception) -> None:
        error.args = tuple(secret_registry.redact_value(arg) for arg in error.args)

    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args: object, **kwargs: object) -> object:
            try:
                return secret_registry.redact_value(
                    await func(*args, **kwargs), keys=False
                )
            except Exception as error:
                mask_in_place(error)
                raise  # the same exception, its cause chain and traceback intact

        return async_wrapper

    @functools.wraps(func)
    def sync_wrapper(*args: object, **kwargs: object) -> object:
        try:
            return secret_registry.redact_value(func(*args, **kwargs), keys=False)
        except Exception as error:
            mask_in_place(error)
            raise

    return sync_wrapper


def _refusing_sealed_tabs(func):
    """Refuse a call into a vault login's sealed tab (T-19366).

    The chokepoint for the same reason :func:`_surrogate_safe_returns` is: every
    tool passes through ``section_tool``, so the refusal cannot be missed by a
    tool nobody remembered to list. It sits just OUTSIDE :func:`tab_binding.scoped`,
    whose signature (with ``tab_id``) is what the call's arguments are bound
    against, so a positional call and a keyword call are read the same way.
    While no login is running (:func:`login_seal.any_sealing`) it costs one dict
    truthiness check. A call whose arguments do not bind is left for the tool to
    reject with Python's own ``TypeError``. It is also where vault mode is asked
    (:func:`vault_mode.admit`), for the tools it gates and only for them.
    """
    name = func.__name__
    signature = inspect.signature(func)

    loads_url = name in debug_port_guard.URL_ARGUMENTS
    gated = name in vault_mode.GATED

    def check(args: tuple[object, ...], kwargs: dict[str, object]) -> None:
        if not (gated or loads_url or login_seal.any_sealing()):
            return
        try:
            arguments = signature.bind_partial(*args, **kwargs).arguments
        except TypeError:
            if gated:  # the tool rejects what does not bind; the mode still applies
                vault_mode.admit(name)
            return
        if gated:
            vault_mode.admit(name, arguments)  # T-19366: vault mode, one home
        if loads_url:
            debug_port_guard.refuse_urls(name, arguments)  # T-19366
        login_seal.refuse_if_sealed(name, arguments)

    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args: object, **kwargs: object) -> object:
            check(args, kwargs)
            return await func(*args, **kwargs)

        return async_wrapper

    @functools.wraps(func)
    def sync_wrapper(*args: object, **kwargs: object) -> object:
        check(args, kwargs)
        return func(*args, **kwargs)

    return sync_wrapper


class ToolRegistry:
    """Owns the ``section_tool`` decorator + section gating over a FastMCP app.

    Constructed with the ``mcp`` instance (passed in, not imported — this keeps
    the module free of a ``server.py`` import cycle). The decorator registers
    each tool through ``mcp.add_tool`` after wrapping it with M3's correlation-id
    stamp over F-823's return-payload repair, and returns the ``FunctionTool``
    it built, so ``server.<tool>.fn`` is the wrapped function. (fastmcp 3's
    ``mcp.tool`` returns the bare function instead, F-946.)
    ``apply_disabled_sections`` removes whole sections via
    ``mcp.local_provider.remove_tool``.
    """

    def __init__(self, mcp) -> None:
        self._mcp = mcp

    def section_tool(self, section: str):
        """Decorator that registers tools and tracks section membership."""

        def decorator(func):
            # Idempotent by design: embedded/server.py's module body runs more
            # than once per process (canonical import, plus the entry point's
            # runpy.run_path of server.py; see embedded/__init__.py). Since
            # SECTION_TOOLS now lives in this one shared module rather than per
            # server-module, a re-execution must not double-count a tool, so
            # record each name at most once per section.
            names = SECTION_TOOLS[section]
            if func.__name__ not in names:
                names.append(func.__name__)
            # F-962: a page tool also takes `tab_id`; every other tool is as-is.
            scoped = tab_binding.scoped(func)
            # A secret may not equal a word the tools answer in (a tool or parameter)
            secret_registry.note_protocol_words(
                [func.__name__, *inspect.signature(scoped).parameters]
            )
            guarded = _refusing_sealed_tabs(scoped)
            wrapped = with_correlation_id(
                _surrogate_safe_returns(_masking_secrets(guarded))
            )
            # The WHOLE docstring is the description, as fastmcp 2 made it.
            # fastmcp 3 left alone keeps only its first paragraph, dropping
            # every ``Returns:`` section and any note after ``Args:`` (F-946).
            description = inspect.getdoc(wrapped)
            # And fastmcp 3 copies each ``Args:`` line into that parameter's
            # schema too, which repeats text the description already carries
            # and grows ``tools/list`` by a quarter. It has no switch for that;
            # it parses whatever docstring the function it is handed carries,
            # so the wrapper (OUR object, built just above) carries none. The
            # tool's own function keeps its docstring, one ``__wrapped__`` down.
            wrapped.__doc__ = None
            return self._mcp.add_tool(
                Tool.from_function(wrapped, description=description)
            )

        return decorator

    def apply_disabled_sections(self) -> None:
        """Apply section disable rules by unregistering tools from FastMCP."""
        for section in sorted(DISABLED_SECTIONS):
            for tool_name in SECTION_TOOLS.get(section, []):
                try:
                    self._mcp.local_provider.remove_tool(tool_name)
                except Exception as e:
                    # Tool may already be removed by another section policy.
                    debug_logger.log_debug("server", "apply_disabled_sections", str(e))
                    continue
