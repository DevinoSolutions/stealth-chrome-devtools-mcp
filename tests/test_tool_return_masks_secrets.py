"""A registered secret does not leave in ANY tool's answer or error (T-25100).

``type_secret`` keeps a password out of its own answer, but a page the agent typed it
into answers questions: ``execute_script("pw.value")``, ``get_page_content``, the network
record of the form's POST. The one place every tool's return passes is
``tool_registry.section_tool``; the masking sits there, with the same registry
(:mod:`secret_registry`) that already masks the log, the debug ring and the error report.
With nothing registered it changes nothing (the same object comes back).
"""

from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace

import pytest

from stealth_chrome_devtools_mcp.embedded import secret_registry, tool_registry
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.embedded.tool_registry import ToolRegistry

MARKER = "Mk7-answer-marker-2c1&=x"


class _FakeMcp:
    def __init__(self):
        self.local_provider = SimpleNamespace(remove_tool=lambda name: None)

    def add_tool(self, tool):
        return tool


@pytest.fixture(autouse=True)
def _registry(monkeypatch):
    monkeypatch.setattr(tool_registry, "SECTION_TOOLS", defaultdict(list))
    secret_registry.clear()
    yield
    secret_registry.clear()


def _tool(func):
    return ToolRegistry(_FakeMcp()).section_tool("tabs")(func).fn


async def test_a_registered_secret_is_masked_in_a_string_a_dict_and_a_list():
    secret_registry.register(MARKER)

    @_tool
    async def reads():
        return {
            "value": MARKER,
            "rows": [f"x {MARKER} y", {"nested": MARKER}],
            "n": 3,
        }

    answer = await reads()

    assert MARKER not in repr(answer)
    assert answer["value"] == secret_registry.MASK
    assert answer["rows"][0] == f"x {secret_registry.MASK} y"
    assert answer["n"] == 3  # noqa: PLR2004  PERMANENT(a number is untouched)


async def test_the_urlencoded_form_a_post_body_carries_is_masked_too():
    secret_registry.register(MARKER)

    @_tool
    async def reads():
        return "password=Mk7-answer-marker-2c1%26%3Dx&user=a"

    answer = await reads()

    assert "Mk7-answer-marker-2c1" not in answer
    assert secret_registry.MASK in answer


async def test_a_sync_tool_is_masked_too():
    secret_registry.register(MARKER)

    @_tool
    def reads():
        return MARKER

    assert reads() == secret_registry.MASK


async def test_an_error_message_is_masked():
    secret_registry.register(MARKER)

    @_tool
    async def fails():
        raise ToolError(f"the page said {MARKER}")

    with pytest.raises(ToolError) as caught:
        await fails()

    assert MARKER not in str(caught.value)
    assert secret_registry.MASK in str(caught.value)


async def test_nothing_registered_changes_nothing():
    payload = {"value": MARKER, "rows": [MARKER]}

    @_tool
    async def reads():
        return payload

    assert await reads() is payload


async def test_an_error_keeps_its_cause_chain_and_stays_the_same_exception():
    """Error classification (what Sentry drops, what a caller retries) walks
    ``__cause__``: the masking must not cut it."""
    secret_registry.register(MARKER)
    cause = ValueError("the underlying failure")
    raised = ToolError(f"failed with {MARKER}")

    @_tool
    async def fails():
        raise raised from cause

    with pytest.raises(ToolError) as caught:
        await fails()

    assert caught.value is raised
    assert caught.value.__cause__ is cause
    assert MARKER not in str(caught.value)


def test_a_sync_error_keeps_its_cause_chain_too():
    secret_registry.register(MARKER)
    cause = ValueError("the underlying failure")

    @_tool
    def fails():
        raise ToolError(f"failed with {MARKER}") from cause

    with pytest.raises(ToolError) as caught:
        fails()

    assert caught.value.__cause__ is cause
    assert MARKER not in str(caught.value)
