"""T-19644: a JS cloner aspect whose selector matches nothing RAISES.

``extract_structure.js`` / ``extract_events.js`` / ``extract_assets.js`` answer an
unresolved selector with ``{"error": "Element not found"}`` inside their JSON
string, and the aspects used to RETURN that record as a SUCCESS result — the
second error convention CLAUDE.md bans (F-872 §6 named it as a follow-up). They
now raise ``ToolError`` through ``js_aspect_answer.parsed``, the one home that
reads every aspect's answer, naming the selector like the dom tools do.
"""

import json
from pathlib import Path

import pytest

from fakes import FakeBrowserManager, FakeTab
from stealth_chrome_devtools_mcp.embedded.file_based_element_cloner import (
    file_based_element_cloner,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

MISS = json.dumps({"error": "Element not found"})

TOOLS = [
    "extract_element_structure",
    "extract_element_events",
    "extract_element_assets",
    "extract_element_animations",
]
FILE_TOOLS = [
    "extract_element_structure_to_file",
    "extract_element_events_to_file",
    "extract_element_assets_to_file",
]


@pytest.mark.parametrize("tool", TOOLS)
async def test_a_missing_element_raises_through_the_tool(
    tool, call_tool, patched_server
):
    srv = patched_server(
        browser_manager=FakeBrowserManager(tabs={"i1": FakeTab(evaluate_result=MISS)})
    )
    with pytest.raises(ToolError, match=r"Element not found: #gone"):
        await call_tool(srv, tool, instance_id="i1", selector="#gone")


@pytest.mark.parametrize("tool", FILE_TOOLS)
async def test_the_file_adapters_raise_and_write_nothing(
    tool, call_tool, patched_server
):
    out = Path(file_based_element_cloner.output_dir)

    def listing():
        return sorted(p.name for p in out.iterdir()) if out.exists() else []

    before = listing()
    srv = patched_server(
        browser_manager=FakeBrowserManager(tabs={"i1": FakeTab(evaluate_result=MISS)})
    )
    with pytest.raises(ToolError, match=r"Element not found: #gone"):
        await call_tool(srv, tool, instance_id="i1", selector="#gone")
    assert listing() == before


async def test_related_files_raises_a_script_error_record(call_tool, patched_server):
    """``extract_related_files`` takes no selector, so its script has no
    not-found guard; but it reads through the same home, so an error record from
    it raises too rather than coming back as a result."""
    srv = patched_server(
        browser_manager=FakeBrowserManager(
            tabs={"i1": FakeTab(evaluate_result=json.dumps({"error": "boom"}))}
        )
    )
    with pytest.raises(ToolError, match=r"^boom$"):
        await call_tool(srv, "extract_related_files", instance_id="i1")
