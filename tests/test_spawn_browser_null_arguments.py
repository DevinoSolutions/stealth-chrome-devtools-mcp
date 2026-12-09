"""``spawn_browser`` takes an explicit null for its optional list and dict arguments.

``browser_args``, ``block_resources`` and ``extra_headers`` were annotated
``list[str] = None`` / ``dict[str, str] = None``. FastMCP publishes the default
(``null``) in the input schema but the annotation itself allowed no null, so a
client that sends the schema's own default for an argument it did not set (the MCP
Inspector sends ``null`` for every untouched field) was refused with
"Input should be a valid list". An omitted argument worked, an explicit null did not.

What is pinned:

* the published schema accepts ``null`` for each of the three, so a schema-driven
  client is told the truth;
* a call with the three set to ``null`` gets past argument validation into the tool
  body, exactly as a call that leaves them out does. The body is stopped at its first
  line that needs a real backend (``_resolved_sandbox``), so nothing is launched and
  no profile is touched.
"""

from __future__ import annotations

import pytest
from fastmcp.exceptions import ValidationError

from stealth_chrome_devtools_mcp.embedded import server
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.embedded.tool_sections import browser_management

OPTIONAL_COLLECTIONS = ("browser_args", "block_resources", "extra_headers")


REACHED_THE_BODY = "stopped at the first backend step"


class _ReachedTheBodyError(Exception):
    """Raised from the first spawn step that needs a backend: validation passed."""


@pytest.fixture
def stop_at_the_body(monkeypatch):
    def _stop(_sandbox):
        raise _ReachedTheBodyError(REACHED_THE_BODY)

    monkeypatch.setattr(browser_management, "_resolved_sandbox", _stop)


async def _spawn_tool():
    tools = {tool.name: tool for tool in await server.mcp.local_provider.list_tools()}
    return tools["spawn_browser"]


async def test_the_published_schema_allows_null_for_each_optional_collection():
    schema = (await _spawn_tool()).parameters["properties"]
    for name in OPTIONAL_COLLECTIONS:
        entry = schema[name]
        assert entry["default"] is None, name
        assert {"type": "null"} in entry.get("anyOf", []), (
            f"{name} advertises a null default but refuses null: {entry}"
        )


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({"headless": True}, id="omitted"),
        pytest.param(
            {
                "headless": True,
                "browser_args": None,
                "block_resources": None,
                "extra_headers": None,
            },
            id="all-null",
        ),
        pytest.param({"headless": True, "browser_args": None}, id="browser_args-null"),
        pytest.param(
            {"headless": True, "block_resources": None}, id="block_resources-null"
        ),
        pytest.param(
            {"headless": True, "extra_headers": None}, id="extra_headers-null"
        ),
        pytest.param(
            {
                "headless": True,
                "browser_args": ["--lang=en-US"],
                "block_resources": ["image"],
                "extra_headers": {"X-Test": "1"},
            },
            id="values",
        ),
    ],
)
async def test_nulls_and_omissions_both_reach_the_tool_body(
    arguments, stop_at_the_body
):
    tool = await _spawn_tool()
    try:
        await tool.run(arguments)
    except ValidationError as refused:
        pytest.fail(f"argument validation refused {arguments}: {refused}")
    except ToolError as error:
        # Past validation the body ran and hit the stop set above; the tool turns
        # that into its own ToolError, which carries the stop's message.
        assert REACHED_THE_BODY in str(error), (
            f"the body failed for another reason: {error!r}"
        )
        return
    pytest.fail("the tool body was expected to stop at the first backend step")


@pytest.mark.parametrize("name", OPTIONAL_COLLECTIONS)
async def test_a_value_of_the_wrong_type_is_still_refused(name, stop_at_the_body):
    tool = await _spawn_tool()
    with pytest.raises(ValidationError):
        await tool.run({"headless": True, name: 5})
