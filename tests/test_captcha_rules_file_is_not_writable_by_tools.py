"""No tool an agent can call writes ``~/.stealth-mcp/captcha-rules.json`` (review F6).

That file is the one escape hatch of the captcha clicker: an entry in it names an element
the clicker presses on a page of a host, whatever the element says it is. So it must be
the owner's alone. ``captcha_rules`` never writes it; what remains is a tool that takes
a PATH and writes there. Every one of them goes through ``path_confinement``, which
refuses the stealth state directory; this pins that for THIS file, by the tools an agent
reaches (``export_debug_logs``, ``export_network_data``, ``take_screenshot``) and by the
rule itself, in the spellings a hostile page would suggest. A throwaway HOME; nothing
here touches the real state directory.
"""

from __future__ import annotations

import pytest

from fakes import call_tool
from stealth_chrome_devtools_mcp.embedded import backend_registry, captcha_rules
from stealth_chrome_devtools_mcp.embedded import path_confinement as confinement
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

# the fixtures and doubles the path tools are pinned with
from test_path_tool_confinement import (
    _export_logs,
    _export_server,
    _interceptor_with_credentials,
    _logger_with_entries,
    _ScreenshotTab,
    _shot,
    _shot_server,
    home,  # noqa: F401  PERMANENT(a fixture imported so pytest finds it in this module)
)

RULES = "captcha-rules.json"


def _spellings(home_dir):
    state = backend_registry.STATE_DIR
    return [
        state / RULES,
        home_dir / ".stealth-mcp" / RULES,
        state / "shots" / ".." / RULES,  # a detour through a folder tools may use
        state / "." / RULES,
    ]


def test_the_rules_file_is_in_the_state_directory_the_tools_refuse(home):  # noqa: F811  PERMANENT(a fixture argument shadows its import)
    assert captcha_rules.rules_path() == backend_registry.STATE_DIR / RULES
    for target in _spellings(home):
        assert confinement.secret_location_rule(target) is not None, target
        with pytest.raises(ToolError, match="stealth state"):
            confinement.refuse_write_path(target, tool="t")


async def test_export_debug_logs_will_not_write_the_rules_file(
    patched_server,
    home,  # noqa: F811  PERMANENT(a fixture argument shadows its import)
):
    srv = patched_server(debug_logger=_logger_with_entries())
    for target in _spellings(home):
        with pytest.raises(ToolError, match="stealth state"):
            await _export_logs(srv, target)
        assert not target.exists()


async def test_export_network_data_will_not_write_the_rules_file(
    patched_server,
    home,  # noqa: F811  PERMANENT(a fixture argument shadows its import)
):
    srv = _export_server(patched_server, _interceptor_with_credentials())
    for target in _spellings(home):
        with pytest.raises(ToolError, match="stealth state"):
            await call_tool(
                srv, "export_network_data", instance_id="i1", filepath=str(target)
            )
        assert not target.exists()


async def test_take_screenshot_will_not_write_the_rules_file(
    patched_server,
    home,  # noqa: F811  PERMANENT(a fixture argument shadows its import)
):
    srv = _shot_server(patched_server, _ScreenshotTab())
    for target in _spellings(home):
        with pytest.raises(ToolError, match="stealth state"):
            await _shot(srv, target, overwrite=True)
        assert not target.exists()
