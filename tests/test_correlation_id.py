"""Pinning tests for M3-5: correlation id via the section_tool chokepoint
(F-308), including the MANDATORY tools/list schema-snapshot pin.

This is the plan's highest-uncertainty step (risk #5): ``section_tool``'s
wrapper must set/reset ``correlation_id_var`` around every one of the 96
registered tool calls without FastMCP losing any tool's JSON schema. 91 of
the 96 registered functions are ``async def`` and 5 are plain ``def``
(``get_hook_documentation`` et al.), so the wrapper must preserve both.

``TestToolsListSchemaSnapshot`` pins the exact ``inputSchema``/``name`` FastMCP
produces for one representative tool per section, captured from the REAL
pre-change tree (``git log`` show this commit's parent for the capture
script) before ``section_tool`` was touched. If this test goes red, the
fallback in plan_M3 risk #5 is ``wrapper.__signature__ =
inspect.signature(func)``.
"""

import asyncio
import json
import logging

import pytest

from fakes import live_tools
from stealth_chrome_devtools_mcp.embedded.logging_setup import (
    CorrelationIdFilter,
    correlation_id_var,
    with_correlation_id,
)

# Captured from the pre-change tree: one representative tool's real FastMCP
# name + inputSchema per section (11 sections when captured; F-952 adds a
# session_lock section, whose tools are pinned by the HARD golden); T-19366 adds
# a logins section, represented here by ``login``. See M3-5's commit message for
# the capture method. A structural change here means section_tool's wrapper
# altered what a real MCP client sees in tools/list.
#
# F-896 adds ONE property, ``session``, to spawn_browser — a deliberate surface
# change landing in the same PR as the parameter, per CONTRIBUTING's golden
# discipline, and the same one property that moved in the HARD
# ``tests/goldens/tool_surface.json``. Nothing else in this snapshot moves,
# which is the thing it exists to say about a change of this shape.
#
# F-897 adds ONE more, ``seed_from``, on exactly the same terms and for the
# same reason: a new session may be copied from an existing one. Again nothing
# else in this snapshot moves, and again it is the same single property that
# moved in the HARD golden.
#
# F-943 drops every ``"title"`` key. fastmcp 2.14 prunes the per-parameter titles
# pydantic generates from the parameter name ("Block Resources" for
# ``block_resources``), so this is the dependency bump, not the wrapper. Names,
# types, defaults and ``required`` are unchanged here and in the HARD golden,
# which lost exactly its 333 titles and nothing else (measured: both sides
# compared with string-valued ``title`` keys removed, 94 tools, zero diffs).
#
# F-946 adds ONE key, fastmcp 3's: the top level says
# ``"additionalProperties": false``, which pydantic already enforced on every
# call. Removing it gives this snapshot as it was, and the HARD golden as it
# was across all 94 tools (94 flags, zero other diffs). fastmcp 3 would also
# copy each ``Args:`` line into its parameter's schema; ``section_tool`` keeps
# that text in the description alone, where fastmcp 2 put it.
# ``spawn_browser``'s ``browser_args``, ``block_resources`` and ``extra_headers`` now
# accept ``null`` (``anyOf`` the type or null): they were annotated without ``| None``
# while publishing a ``null`` default, so a client sending the default was refused.
# The same three properties moved, and nothing else, in the HARD golden.
# F-962 adds ONE property, on purpose, to every PAGE tool: ``tab_id`` (the
# tab to act on; ``tab_binding.scoped``, applied by ``section_tool``). The five
# page tools below carry it; the six instance-level ones are unchanged.
# The element tools that take a selector gain ONE optional property, ``frame`` (the
# frame to act in, the one ``type_text`` and ``click_element`` already had); the
# same property moved, and nothing else, in the HARD golden.
_GOLDEN_SCHEMA_JSON = r"""
{
  "browser-management": {
    "name": "spawn_browser",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "block_resources": {"anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}], "default": null},
        "browser_args": {"anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}], "default": null},
        "extra_headers": {"anyOf": [{"additionalProperties": {"type": "string"}, "type": "object"}, {"type": "null"}], "default": null},
        "headless": {"default": false, "type": "boolean"},
        "idle_timeout_seconds": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": null},
        "proxy": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "sandbox": {"anyOf": [{}, {"type": "null"}], "default": null},
        "seed_from": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "session": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "timezone_id": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "user_agent": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "user_data_dir": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "viewport_height": {"default": 1080, "type": "integer"},
        "viewport_width": {"default": 1920, "type": "integer"}
      },
      "type": "object"
    }
  },
  "cdp-functions": {
    "name": "list_cdp_commands",
    "inputSchema": {"additionalProperties": false, "properties": {}, "type": "object"}
  },
  "cookies-storage": {
    "name": "get_cookies",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "all_sites": {"default": false, "type": "boolean"},
        "instance_id": {"type": "string"},
        "tab_id": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "urls": {"anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}], "default": null}
      },
      "required": ["instance_id"],
      "type": "object"
    }
  },
  "debugging": {
    "name": "get_debug_view",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "include_all": {"default": false, "type": "boolean"},
        "max_errors": {"default": 50, "type": "integer"},
        "max_info": {"default": 50, "type": "integer"},
        "max_warnings": {"default": 50, "type": "integer"}
      },
      "type": "object"
    }
  },
  "dynamic-hooks": {
    "name": "create_dynamic_hook",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "function_code": {"type": "string"},
        "instance_ids": {"anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}], "default": null},
        "name": {"type": "string"},
        "priority": {"default": 100, "type": "integer"},
        "requirements": {"additionalProperties": true, "type": "object"}
      },
      "required": ["name", "requirements", "function_code"],
      "type": "object"
    }
  },
  "element-extraction": {
    "name": "extract_element_styles",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "include_computed": {"default": true, "type": "boolean"},
        "include_css_rules": {"default": true, "type": "boolean"},
        "include_inheritance": {"default": false, "type": "boolean"},
        "include_pseudo": {"default": true, "type": "boolean"},
        "instance_id": {"type": "string"},
        "tab_id": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "selector": {"type": "string"}
      },
      "required": ["instance_id", "selector"],
      "type": "object"
    }
  },
  "element-interaction": {
    "name": "query_elements",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "instance_id": {"type": "string"},
        "tab_id": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "frame": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "limit": {"anyOf": [{}, {"type": "null"}], "default": null},
        "selector": {"type": "string"},
        "text_filter": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "visible_only": {"default": true, "type": "boolean"}
      },
      "required": ["instance_id", "selector"],
      "type": "object"
    }
  },
  "file-extraction": {
    "name": "clone_element_to_file",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "extraction_options": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "instance_id": {"type": "string"},
        "tab_id": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "selector": {"type": "string"}
      },
      "required": ["instance_id", "selector"],
      "type": "object"
    }
  },
  "network-debugging": {
    "name": "list_network_requests",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "filter_type": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "instance_id": {"type": "string"}
      },
      "required": ["instance_id"],
      "type": "object"
    }
  },
  "progressive-cloning": {
    "name": "clone_element_progressive",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {
        "include_children": {"default": true, "type": "boolean"},
        "instance_id": {"type": "string"},
        "tab_id": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null},
        "selector": {"type": "string"}
      },
      "required": ["instance_id", "selector"],
      "type": "object"
    }
  },
  "tabs": {
    "name": "list_tabs",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {"instance_id": {"type": "string"}},
      "required": ["instance_id"],
      "type": "object"
    }
  },
  "logins": {
    "name": "login",
    "inputSchema": {
      "additionalProperties": false,
      "properties": {"instance_id": {"type": "string"}, "label": {"type": "string"}},
      "required": ["instance_id", "label"],
      "type": "object"
    }
  }
}
"""


@pytest.fixture()
def captured_backend_records():
    records = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger = logging.getLogger("stealth.backend")
    handler = _ListHandler()
    handler.addFilter(CorrelationIdFilter())
    logger.addHandler(handler)
    prior_level = logger.level
    logger.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(prior_level)


class TestWithCorrelationIdUnit:
    """Direct unit tests of the wrapper itself, independent of FastMCP."""

    async def test_async_function_gets_id_and_resets_after(self):
        assert correlation_id_var.get() == "-"

        @with_correlation_id
        async def _tool():
            return correlation_id_var.get()

        result = await _tool()
        assert result != "-"
        assert correlation_id_var.get() == "-"

    def test_sync_function_gets_id_and_resets_after(self):
        assert correlation_id_var.get() == "-"

        @with_correlation_id
        def _tool():
            return correlation_id_var.get()

        result = _tool()
        assert result != "-"
        assert correlation_id_var.get() == "-"

    async def test_concurrent_async_calls_get_distinct_ids(self):
        # ContextVar isolation across asyncio tasks (plan_M3 risk #6).
        @with_correlation_id
        async def _tool():
            await asyncio.sleep(0.02)
            return correlation_id_var.get()

        id_a, id_b = await asyncio.gather(_tool(), _tool())
        assert id_a != "-"
        assert id_b != "-"
        assert id_a != id_b

    def test_wraps_preserves_name_doc_and_signature(self):
        import inspect

        def _original(a: int, b: str = "x") -> str:
            """Original docstring."""
            return b * a

        wrapped = with_correlation_id(_original)
        assert wrapped.__name__ == "_original"
        assert wrapped.__doc__ == "Original docstring."
        assert inspect.signature(wrapped) == inspect.signature(_original)

    async def test_async_wraps_preserves_name_doc_and_signature(self):
        import inspect

        async def _original(a: int, b: str = "x") -> str:
            """Original async docstring."""
            return b * a

        wrapped = with_correlation_id(_original)
        assert wrapped.__name__ == "_original"
        assert wrapped.__doc__ == "Original async docstring."
        assert inspect.signature(wrapped) == inspect.signature(_original)


class TestSectionToolIntegration:
    """A real registered tool, called end to end through FastMCP's own Tool
    object — not just the bare wrapper in isolation."""

    async def test_real_tool_call_stamps_correlation_id_on_log_lines(
        self, captured_backend_records
    ):
        from stealth_chrome_devtools_mcp.embedded import server

        tools = await live_tools(server.mcp)
        # Sync, static-documentation tool - no browser instance needed.
        tool = tools["get_hook_documentation"]

        assert correlation_id_var.get() == "-"
        await tool.run({})
        assert correlation_id_var.get() == "-"  # reset after the call

        ids = {
            record.correlation_id
            for record in captured_backend_records
            if getattr(record, "correlation_id", "-") != "-"
        }
        assert ids, (
            "expected at least one stealth.backend record stamped with a "
            "real (non-default) correlation id during the tool call"
        )


class TestToolsListSchemaSnapshot:
    """MANDATORY per plan risk #5: section_tool's wrapper must not change
    what a real MCP client sees in tools/list for any of the 96 tools."""

    async def test_representative_tool_schema_unchanged_per_section(self):
        golden = json.loads(_GOLDEN_SCHEMA_JSON)

        from stealth_chrome_devtools_mcp.embedded import server

        tools = await live_tools(server.mcp)

        for section, expected in sorted(golden.items()):
            name = expected["name"]
            assert name in tools, f"{section}: tool {name!r} no longer registered"
            mcp_tool = tools[name].to_mcp_tool(name=name)
            assert mcp_tool.name == expected["name"], section
            assert mcp_tool.inputSchema == expected["inputSchema"], (
                f"{section}: inputSchema for {name!r} changed - the "
                f"section_tool wrapper must preserve FastMCP's schema exactly"
            )
