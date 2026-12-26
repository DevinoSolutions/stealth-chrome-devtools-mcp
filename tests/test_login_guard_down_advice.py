"""A browser with no DevTools guard is refused for a vault login, and the refusal says what to do.

Reported: a browser started BEFORE the vault existed has no guard, and every vault login in
it is refused with "this browser's DevTools guard is not running ..." and nothing else. That
sentence is a fact with no way out. A browser cannot be given a guard after it started, so
the way out is to close it and spawn a new one; the refusal now names the instance. The
cause code (``browser_not_ready``) and the sentence it opens with are unchanged.

No browser: the instance is a bare object with a port nobody guards.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_cause,
    login_flow,
    login_launch,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

INSTANCE = "0b6f3a52-1c1e-4d7f-9a0e-2f5a3c9d7e11"
UNGUARDED_PORT = 49321


class _Config:
    port = UNGUARDED_PORT


class _Browser:
    config = _Config()


class _Manager:
    async def get_instance(self, instance_id):
        return (
            {"browser": _Browser(), "options": None}
            if instance_id == INSTANCE
            else None
        )


@pytest.fixture(autouse=True)
def _no_launch_check(monkeypatch):
    async def fine(_options, _browser):
        return None

    monkeypatch.setattr(login_launch, "check", fine)
    assert UNGUARDED_PORT not in debug_port_guard.protected_ports()


async def _work(_tab):
    raise AssertionError("no tab may be opened in a browser that has no guard")


async def test_a_login_in_an_unguarded_browser_says_to_close_it_and_spawn_a_new_one():
    with pytest.raises(ToolError) as caught:
        await login_flow.sealed(_Manager(), INSTANCE, _work)
    said = str(caught.value)
    assert said.startswith(debug_port_guard.GUARD_DOWN), said
    assert INSTANCE in said, said
    assert "close_instance" in said and "spawn_browser" in said, said


async def test_the_cause_code_stays_browser_not_ready():
    with pytest.raises(ToolError) as caught:
        await login_flow.sealed(_Manager(), INSTANCE, _work)
    assert login_cause.of("refused", str(caught.value)) == "browser_not_ready"


async def test_the_advice_is_for_this_instance_only():
    assert login_launch.guard_down(INSTANCE) != login_launch.guard_down("other")
    assert "other" in login_launch.guard_down("other")


async def test_another_refusal_of_the_same_login_is_left_as_it_was(monkeypatch):
    async def refuses(_options, _browser):
        raise ToolError("the browser's command line could not be read")

    monkeypatch.setattr(login_launch, "check", refuses)
    with pytest.raises(ToolError) as caught:
        await login_flow.sealed(_Manager(), INSTANCE, _work)
    assert str(caught.value) == "the browser's command line could not be read"
