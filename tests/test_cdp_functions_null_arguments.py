"""``execute_cdp_command`` and ``call_javascript_function`` take an explicit null.

``params`` and ``args`` were annotated ``dict[str, Any] = None`` and ``list[Any] = None``.
FastMCP publishes the default (``null``) in the input schema, but the annotation
allowed no null, so a client that sends the schema's own default for an argument it
did not set (the MCP Inspector sends ``null`` for every untouched field) was refused
with "Input should be a valid dictionary" / "a valid list" before the tool ran. An
omitted argument worked; an explicit null did not. ``spawn_browser`` had the same
defect in three arguments (fixed on its own branch); these are the other two.

What is pinned:

* the published schema accepts ``null`` for each, so a schema-driven client is told
  the truth;
* a call with the argument set to ``null`` gets past argument validation into the
  tool body, as a call that leaves it out does. The body is stopped at its first line
  (``_require_tab``), so no browser is needed;
* a value of the wrong type is still refused.
"""

from __future__ import annotations

import pytest
from fastmcp.exceptions import ValidationError

from stealth_chrome_devtools_mcp.embedded import server
from stealth_chrome_devtools_mcp.embedded.tool_sections import cdp_functions

#: tool -> (its optional collection argument, the arguments it requires)
NULLABLE = {
    "execute_cdp_command": ("params", {"instance_id": "x", "command": "Page.reload"}),
    "call_javascript_function": (
        "args",
        {"instance_id": "x", "function_path": "document.getElementById"},
    ),
}

REACHED_THE_BODY = "stopped at the tool body's first step"


class _ReachedTheBodyError(Exception):
    """Raised from the body's first step: argument validation passed."""


@pytest.fixture
def stop_at_the_body(monkeypatch):
    async def _stop(*_args, **_kwargs):
        raise _ReachedTheBodyError(REACHED_THE_BODY)

    monkeypatch.setattr(cdp_functions, "_require_tab", _stop)


async def _tool(name: str):
    tools = {tool.name: tool for tool in await server.mcp.local_provider.list_tools()}
    return tools[name]


@pytest.mark.parametrize("name", sorted(NULLABLE))
async def test_the_published_schema_allows_null(name):
    argument, _required = NULLABLE[name]
    entry = (await _tool(name)).parameters["properties"][argument]
    assert entry["default"] is None, entry
    assert {"type": "null"} in entry.get("anyOf", []), (
        f"{name}.{argument} advertises a null default but refuses null: {entry}"
    )


@pytest.mark.parametrize("given", ["omitted", "null"])
@pytest.mark.parametrize("name", sorted(NULLABLE))
async def test_null_and_omitted_both_reach_the_body(name, given, stop_at_the_body):
    argument, required = NULLABLE[name]
    arguments = dict(required)
    if given == "null":
        arguments[argument] = None
    tool = await _tool(name)
    try:
        await tool.run(arguments)
    except ValidationError as refused:
        pytest.fail(f"argument validation refused {arguments}: {refused}")
    except Exception as error:  # noqa: BLE001  PERMANENT(the body's stop, as raised or as the tool wraps it)
        assert REACHED_THE_BODY in str(error), (
            f"the call failed for another reason: {error!r}"
        )
        return
    pytest.fail("the tool body was expected to stop at its first step")


@pytest.mark.parametrize("name", sorted(NULLABLE))
async def test_a_value_of_the_wrong_type_is_still_refused(name, stop_at_the_body):
    argument, required = NULLABLE[name]
    tool = await _tool(name)
    with pytest.raises(ValidationError):
        await tool.run({**required, argument: 5})
