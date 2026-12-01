"""``stealthy login try --watch`` (T-22231): narration, the kept or closed window, the
debug bundle, and the live-trace route it reads. The backend is a fake ``call``/``poll``
pair (the real one is exercised by the real-Chrome login tests); the route is driven
through a real Starlette app with the bearer-token middleware in front of it."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import stat

import pytest
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from stealth_chrome_devtools_mcp import cli_login_try
from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    login_trace,
    vault_routes,
)

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SECRET = "Tr0ub4dor&3-marker"


class Backend:
    """A fake backend: records calls, answers ``login`` with ``result`` (or raises)."""

    def __init__(self, result=None, raises=None, shot="str"):
        self.result, self.raises, self.shot = result, raises, shot
        self.calls = []
        self.saved = None

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "spawn_browser":
            return {"instance_id": "inst-1"}
        if name == "login":
            if self.raises:
                raise RuntimeError(self.raises)
            return self.result
        if name == "take_screenshot":
            if self.shot == "str":
                return base64.b64encode(b"JPEGDATA").decode()
            return {"file_path": str(self.saved)}
        return {}

    def names(self):
        return [name for name, _ in self.calls]


async def no_poll():
    return []


def result(outcome, **more):
    return {
        "outcome": outcome,
        "detail": "said",
        "trace": [
            {"n": 1, "did": "opening its tab", "ms": 1},
            {
                "n": 2,
                "did": "loading the login page",
                "ms": 9,
                "page": "https://a.example/in",
            },
            {
                "n": 3,
                "did": "finished",
                "ms": 20,
                "page": "https://a.example/home",
                "saw": {"outcome": outcome},
            },
        ],
        **more,
    }


async def go(backend, tmp_path, *, share=False, poll=no_poll):
    out = []
    where = cli_login_try.Bundle(tmp_path / "bundle", "shop", share)
    where.directory.mkdir()
    done = await cli_login_try.try_it(backend.call, poll, out.append, where)
    return done, "\n".join(out)


async def test_a_failure_leaves_the_window_open_on_the_last_page_and_writes_the_trace(
    tmp_path,
):
    backend = Backend(
        result(
            "needs_user",
            cause="no_form",
            next="`stealthy login edit shop --login-url https://...`",
        )
    )
    (res, instance, files), said = await go(backend, tmp_path)
    assert instance == "inst-1" and files == ["trace.json"]
    assert "close_instance" not in backend.names()
    assert (
        "navigate",
        {"instance_id": "inst-1", "url": "https://a.example/home"},
    ) in backend.calls
    assert "needs_user: said" in said and "cause: no_form" in said
    assert "next: `stealthy login edit shop --login-url https://...`" in said
    assert "the window is left open" in said and "inst-1" in said
    bundle = json.loads(
        (tmp_path / "bundle" / "trace.json").read_text(encoding="utf-8")
    )
    assert bundle["outcome"] == "needs_user" and bundle["cause"] == "no_form"
    assert bundle["trace"][0]["did"] == "opening its tab"
    assert not list(
        (tmp_path / "bundle").glob("*.jpg")
    )  # no screenshot without --share
    assert "--share adds screenshots" in said


async def test_a_sign_in_closes_its_browser(tmp_path):
    backend = Backend(result("logged_in", cause="signed_in", next=""))
    (_res, _instance, _files), said = await go(backend, tmp_path)
    assert backend.names()[-1] == "close_instance"
    assert "its browser is closed" in said and "left open" not in said


async def test_a_refusal_is_an_outcome_with_a_cause_and_its_command(tmp_path):
    backend = Backend(
        raises="the page is not on a host this login may be used on; next: `stealthy login why shop` [trace: x]"
    )
    (res, _instance, _files), said = await go(backend, tmp_path)
    assert res["outcome"] == "refused" and res["cause"] == "host_not_allowed"
    assert res["next"] == "`stealthy login why shop`"
    assert (
        "close_instance" not in backend.names()
    )  # kept open on anything but a sign-in
    assert "refused:" in said


async def test_share_adds_screenshots_of_the_first_and_last_page_only(tmp_path):
    backend = Backend(result("needs_user", cause="no_form", next="`x`"))
    (_res, _instance, files), _said = await go(backend, tmp_path, share=True)
    assert files == ["trace.json", "first-page.jpg", "last-page.jpg"]
    assert (tmp_path / "bundle" / "first-page.jpg").read_bytes() == b"JPEGDATA"
    shots = [a for n, a in backend.calls if n == "navigate"]
    # the window is parked on the last page, then each page is loaded afresh for its shot
    assert [a["url"] for a in shots] == [
        "https://a.example/home",
        "https://a.example/in",
        "https://a.example/home",
    ]
    assert not any(
        n == "type_text" for n in backend.names()
    )  # nothing is ever typed here


async def test_share_takes_no_screenshot_after_a_sign_in(tmp_path):
    """The page after a sign-in can show the account's name."""
    backend = Backend(result("logged_in", cause="signed_in", next=""))
    (_res, _instance, files), said = await go(backend, tmp_path, share=True)
    assert files == ["trace.json"] and "take_screenshot" not in backend.names()
    assert "no screenshots after a sign-in" in said


def test_a_bundle_directory_name_is_a_vault_label_and_nothing_else(
    tmp_path, monkeypatch
):
    from stealth_chrome_devtools_mcp.embedded import backend_registry

    monkeypatch.setattr(backend_registry, "STATE_DIR", tmp_path)
    for bad in ("../x", "a/b", "A", "a b", "", "-a", "a" * 64, "a\b"):
        with pytest.raises(ValueError):
            cli_login_try.bundle_dir(bad)
    assert not (tmp_path / "login-debug").exists()
    good = cli_login_try.bundle_dir("shop-1")
    assert good.parent == tmp_path / "login-debug"


async def test_a_large_screenshot_the_backend_saved_is_taken_and_removed(tmp_path):
    saved = tmp_path / "big.jpeg"
    saved.write_bytes(b"BIG")
    backend = Backend(result("needs_user"), shot="file")
    backend.saved = saved
    (_res, _instance, files), _said = await go(backend, tmp_path, share=True)
    assert "first-page.jpg" in files
    assert not saved.exists()


async def test_the_steps_are_narrated_in_order_as_they_arrive(tmp_path):
    seen = iter(
        [
            [{"n": 1, "did": "opening its tab", "ms": 1}],
            [
                {"n": 1, "did": "opening its tab", "ms": 1, "saw": {"form": []}},
                {"n": 2, "did": "loading the login page", "ms": 5},
            ],
        ]
    )

    async def poll():
        return next(seen, [])

    original = cli_login_try.POLL_S
    cli_login_try.POLL_S = 0.01
    try:
        backend = Backend(result("needs_user"))

        async def slow_login(name, arguments, base=backend.call):
            if name == "login":
                await asyncio.sleep(0.2)
            return await base(name, arguments)

        backend.call = slow_login
        (_r, _i, _f), said = await go(backend, tmp_path, poll=poll)
    finally:
        cli_login_try.POLL_S = original
    lines = said.splitlines()
    first = next(i for i, line in enumerate(lines) if "opening its tab" in line)
    facts = next(i for i, line in enumerate(lines) if "form: none" in line)
    second = next(i for i, line in enumerate(lines) if "loading the login page" in line)
    assert first < facts < second  # a step's facts come before the next step's line
    assert (
        said.count("opening its tab") == 1 and said.count("loading the login page") == 1
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_a_bundle_file_is_owner_only(tmp_path):
    path = tmp_path / "f"
    cli_login_try._put(path, b"x")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# ------------------------------------------------------------- the live route


@pytest.fixture
def client():
    server = FastMCP("trace-route-test")
    vault_routes.install(server)
    app = server.http_app(
        path="/mcp/",
        middleware=[Middleware(backend_token.BearerTokenMiddleware, token=TOKEN)],
    )
    return TestClient(app)


def test_the_live_route_returns_the_scrubbed_steps_of_a_running_login(client):
    token = login_trace.start("shop")
    try:
        login_trace.know(
            username="alice-the-user", password=SECRET, show_username=False
        )
        login_trace.at("reading the page")
        login_trace.note(error=f"bad {SECRET} for alice-the-user")
        reply = client.get(
            vault_routes.TRACE_PATH, params={"label": "shop"}, headers=AUTH
        )
        body = reply.json()
        assert reply.status_code == 200 and body["running"] is True
        assert body["steps"][0]["did"] == "reading the page"
        assert SECRET not in reply.text and "alice-the-user" not in reply.text
        other = client.get(
            vault_routes.TRACE_PATH, params={"label": "other"}, headers=AUTH
        )
        assert other.json() == {"running": False, "steps": []}
    finally:
        login_trace.end(token)
    done = client.get(vault_routes.TRACE_PATH, params={"label": "shop"}, headers=AUTH)
    assert done.json() == {"running": False, "steps": []}


def test_the_live_route_needs_the_bearer_token(client):
    assert (
        client.get(vault_routes.TRACE_PATH, params={"label": "shop"}).status_code == 401
    )
    assert (
        client.get(
            vault_routes.TRACE_PATH, headers={"Authorization": "Bearer nope"}
        ).status_code
        == 401
    )


def test_a_nested_login_ends_its_own_trace_and_leaves_the_outer_one_running():
    outer = login_trace.start("a")
    inner = login_trace.start("b")
    login_trace.end(inner)
    assert login_trace.live("b") is None
    assert login_trace.live("a") == []
    login_trace.end(outer)
    assert login_trace.live("a") is None
