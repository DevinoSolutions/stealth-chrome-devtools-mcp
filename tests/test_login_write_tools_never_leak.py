"""``add_login`` and ``edit_login`` take a password and keep it out of every sink.

The owner's rule: an agent may put a password in, and the password is never returned to
an agent and never written to a log. So this test gives the two tools a unique marker
password through a REAL backend process and a REAL MCP client, over the wire (so
FastMCP's own argument validation is on the path), and then reads every file the
backend wrote, byte for byte, plus every answer, error and debug record, for the marker
(plain, JSON-escaped and URL-encoded).

The cases are the ones where a password most easily escapes: a call that works, a call
whose OTHER argument fails FastMCP's validation (the error text is built from the
arguments), a call our own validation refuses, a call to a locked vault, a taken label,
an edit that would move where the stored password is typed, a missing label.

The marker is random per run and the vault is a temp one with fake credentials; nothing
here touches the real vault.
"""

from __future__ import annotations

import json
import secrets
import urllib.parse
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from stealth_chrome_devtools_mcp.embedded import backend_probe, backend_token
from vault_helpers import password_entry
from vault_world import World

MARKER = "Mk" + secrets.token_urlsafe(14) + "&=+/%"
SECOND = "Sd" + secrets.token_urlsafe(14) + "&=+/%"
FORMS = [
    form
    for secret in (MARKER, SECOND)
    for form in (
        secret,
        json.dumps(secret)[1:-1],
        urllib.parse.quote(secret),
        urllib.parse.quote_plus(secret),
    )
]
USER = "leak-writer@example.test"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(tmp_path_factory.mktemp("leakwrite"))
    made.make_vault({"work": password_entry()})
    made.start_backend()
    try:
        yield made
    finally:
        made.stop_backend()


def _client(world: World) -> Client:
    transport = StreamableHttpTransport(
        url=f"http://127.0.0.1:{world.port}{backend_probe.MCP_PATH}",
        headers=backend_token.auth_headers(world.state / "backend.token"),
    )
    return Client(transport)


def _text(result) -> str:
    return json.dumps(
        {
            "error": result.is_error,
            "content": [getattr(block, "text", str(block)) for block in result.content],
            "structured": result.structured_content,
        },
        default=str,
    )


async def _call(client: Client, tool: str, arguments: dict) -> tuple[bool, str]:
    """``(is_error, everything the caller was told)``; a refusal is data here."""
    result = await client.call_tool(tool, arguments, raise_on_error=False)
    return result.is_error, _text(result)


def _every_byte_the_backend_wrote(world: World) -> dict[str, str]:
    """Every file under the isolated root, but the encrypted vault, as text."""
    seen: dict[str, str] = {}
    for path in sorted(world.root.rglob("*")):
        if path.is_file() and path.name != "vault.json":
            seen[str(path.relative_to(world.root))] = path.read_bytes().decode(
                "utf-8", errors="replace"
            )
    return seen


@pytest.fixture
def unlocked(world):
    world.lock()
    world.make_vault({"work": password_entry()})
    world.unlock()
    return world


async def test_the_two_tools_are_served_and_return_no_secret(unlocked):
    collected: dict[str, str] = {}
    async with _client(unlocked) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert {"add_login", "edit_login"} <= names

        failed, said = await _call(
            client,
            "add_login",
            {"site": "leak.example", "username": USER, "password": MARKER},
        )
        assert not failed, said
        assert '"added": true' in said.lower() or "added" in said
        collected["add ok"] = said

        failed, said = await _call(
            client, "edit_login", {"label": "leak", "password": SECOND}
        )
        assert not failed, said
        collected["edit ok"] = said

        # what an agent is shown afterwards names the login and nothing it holds
        failed, said = await _call(client, "list_logins", {})
        assert not failed
        assert "leak" in said
        collected["list"] = said

        # 1. the OTHER argument fails FastMCP's own validation (hosts must be a list)
        failed, said = await _call(
            client,
            "add_login",
            {
                "site": "bad.example",
                "username": USER,
                "password": MARKER,
                "hosts": "not-a-list",
            },
        )
        assert failed
        collected["validation error"] = said

        # 2. our own validation refuses the site
        failed, said = await _call(
            client,
            "add_login",
            {"site": "not a site", "username": USER, "password": MARKER},
        )
        assert failed
        collected["site refused"] = said

        # 3. a label that exists
        failed, said = await _call(
            client,
            "add_login",
            {
                "site": "work.example",
                "label": "leak",
                "username": USER,
                "password": MARKER,
            },
        )
        assert failed and "already exists" in said
        collected["label taken"] = said

        # 4. an edit that would let the stored password go to a new host: refused,
        #    and with a password supplied it is judged as a sign-in page of another site
        failed, said = await _call(
            client,
            "edit_login",
            {
                "label": "work",
                "login_url": "https://evil.example/signin",
                "hosts": ["evil.example"],
            },
        )
        assert failed
        collected["widening refused"] = said
        failed, said = await _call(
            client,
            "edit_login",
            {
                "label": "work",
                "password": MARKER,
                "login_url": "https://evil.example/signin",
                "hosts": ["evil.example"],
            },
        )
        assert failed
        collected["other site refused"] = said

        # 5. no such login
        failed, said = await _call(
            client, "edit_login", {"label": "nowhere", "password": MARKER}
        )
        assert failed and "nowhere" in said
        collected["missing"] = said

        # 6. a locked vault: the same sentence the other tools use
        unlocked.lock()
        failed, said = await _call(
            client,
            "add_login",
            {"site": "late.example", "username": USER, "password": MARKER},
        )
        assert failed and "stealthy login unlock" in said
        collected["locked add"] = said
        failed, said = await _call(
            client, "edit_login", {"label": "work", "password": MARKER}
        )
        assert failed and "stealthy login unlock" in said
        collected["locked edit"] = said
        unlocked.unlock()

        # the backend's own records, asked for over the same wire
        failed, said = await _call(client, "get_debug_view", {"include_all": True})
        assert not failed
        collected["get_debug_view"] = said
        export = unlocked.root / "debug-export.json"
        failed, said = await _call(
            client,
            "export_debug_logs",
            {"filename": str(export), "format": "json", "include_all": True},
        )
        assert not failed, said
        collected["export_debug_logs"] = export.read_text(encoding="utf-8")

    # the vault really holds them (the test is not vacuous), and none of it came out
    stored = unlocked.entries()
    assert stored["leak"]["password"] == SECOND
    assert stored["work"]["password"] == password_entry()["password"]

    collected.update(_every_byte_the_backend_wrote(unlocked))
    assert len(collected) > 14, "the backend wrote no files: the search is vacuous"
    # the backend DID log these calls (by name): the files searched are the right ones
    logged = [
        where
        for where, text in collected.items()
        if where.startswith("logs") and "add_login" in text
    ]
    assert logged, (
        "no backend log mentions add_login: the search covers the wrong files"
    )
    leaks = [
        f"{where} holds {form!r}"
        for where, text in collected.items()
        for form in FORMS
        if form in text
    ]
    assert leaks == []
    assert USER not in "".join(
        text for where, text in collected.items() if where.startswith("list")
    )


async def test_the_audit_log_names_the_writes_and_never_a_value(unlocked):
    async with _client(unlocked) as client:
        failed, said = await _call(
            client,
            "add_login",
            {"site": "audit.example", "username": USER, "password": MARKER},
        )
        assert not failed, said
        failed, said = await _call(
            client,
            "edit_login",
            {"label": "audit", "password": SECOND, "username": USER + ".other"},
        )
        assert not failed, said
    audit = Path(unlocked.state / "vault-audit.jsonl")
    rows = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    mine = [row for row in rows if row.get("label") == "audit"]
    assert [row["outcome"] for row in mine] == ["added", "edited"]
    assert {row["caller"] for row in mine} == {"add_login tool", "edit_login tool"}
    assert "fields: password, unfreeze, username" in json.dumps(mine[1])
    blob = audit.read_text(encoding="utf-8")
    assert not [form for form in FORMS if form in blob]
    assert USER not in blob
