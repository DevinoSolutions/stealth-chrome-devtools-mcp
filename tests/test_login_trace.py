"""The trace of a login: what a person can read about an attempt (T-22231).

No browser. ``login_trace`` is pinned on its own (what it keeps out, what it cuts),
then through ``login_flow.run`` with a scripted ``_sealed_login`` (every outcome
carries a trace, a refusal ends with one line of it, the audit line holds it), then
through the CLI that reads the audit log back (``--label``, ``--last``). The pages
and the real-Chrome fuzz (a password in the page's error text and in a URL query) are
in ``test_login_flow`` and ``test_login_frames``.
"""

from __future__ import annotations

import contextlib
import json
import types
import urllib.parse

import pytest

from stealth_chrome_devtools_mcp import cli
from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_cause,
    login_flow,
    login_launch,
    login_seal,
    login_trace,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

USER = "alice@example.test"
PASSWORD = "p@ss&w0rd<1>\"'x"
#: Characters a page could use to move a terminal's cursor or hide text.
ESC, RTL, ZERO_WIDTH = chr(0x1B), chr(0x202E), chr(0x200B)
SECRETS = [
    PASSWORD,
    urllib.parse.quote(PASSWORD, safe=""),
    urllib.parse.quote_plus(PASSWORD),
    "p@ss&amp;w0rd&lt;1&gt;&quot;&#x27;x",
]


@pytest.fixture
def running():
    """A trace that is running, for a login with the username shown or not."""

    def start(show_username=False):
        token = login_trace.start()
        login_trace.know(username=USER, password=PASSWORD, show_username=show_username)
        return token

    return start


# ------------------------------------------------------------------ clean_url


@pytest.mark.parametrize(
    ("url", "clean"),
    [
        ("https://a.example.com/login?next=/x&t=1#frag", "https://a.example.com/login"),
        ("https://u:pw@a.example.com/in", "https://a.example.com/in"),
        ("https://a.example.com:8443/p", "https://a.example.com:8443/p"),
        ("http://127.0.0.1:5000/home", "http://127.0.0.1:5000/home"),
        ("https://a.example.com", "https://a.example.com"),
        (
            "https://a.example.com/s/Zk3j9fQ2xLp8aB7cD1eRt5/in",
            "https://a.example.com/s/.../in",
        ),
        ("about:blank", "about:blank"),
        ("", ""),
        (None, ""),
        ("https://a.example.com:99999/x", "(an address that could not be read)"),
    ],
)
def test_a_url_keeps_its_scheme_host_and_path_and_nothing_after(url, clean):
    assert login_trace.clean_url(url) == clean


def test_a_long_path_is_cut():
    url = "https://a.example.com/" + "a/" * 200
    assert len(login_trace.clean_url(url)) <= 140
    assert login_trace.clean_url(url).endswith("...")


# ------------------------------------------------------------------ scrub


@pytest.mark.parametrize("secret", SECRETS)
def test_the_password_is_taken_out_in_every_spelling(running, secret):
    token = running()
    try:
        out = login_trace.scrub(f"wrong password {secret} for you")
    finally:
        login_trace.end(token)
    assert secret not in out
    assert out == "wrong password [redacted] for you"


def test_the_username_is_taken_out_whatever_its_case(running):
    token = running()
    try:
        out = login_trace.scrub(f"no account for {USER.upper()} here")
    finally:
        login_trace.end(token)
    assert out == "no account for [redacted] here"


def test_a_short_username_is_taken_out_only_as_a_whole_word():
    token = login_trace.start()
    login_trace.know(username="ab", password="long-password-1", show_username=False)
    try:
        assert login_trace.scrub("table ab cab") == "table [redacted] cab"
    finally:
        login_trace.end(token)


def test_page_text_is_cut_and_loses_its_control_characters(running):
    token = running()
    try:
        text = "line" + ESC + "[2J one" + chr(13) + chr(10) + "two" + RTL + ZERO_WIDTH
        out = login_trace.scrub(text + " " + "x" * 400)
    finally:
        login_trace.end(token)
    for control in (ESC, RTL, ZERO_WIDTH, chr(10), chr(13)):
        assert control not in out
    assert len(out) <= login_trace.TEXT_CAP


def test_scrub_outside_a_login_still_cleans_and_cuts():
    assert login_trace.scrub("a" + chr(0) + "b" + "y" * 300).startswith("a b")
    assert len(login_trace.scrub("y" * 300)) == login_trace.TEXT_CAP


# ------------------------------------------------------------------ the steps


def test_nothing_is_recorded_outside_a_login():
    login_trace.at("looking")
    login_trace.note(form=["password"])
    login_trace.page("https://a.example.com/x")
    login_trace.finish("logged_in")
    assert login_trace.snapshot() == []


def test_a_step_has_what_it_did_where_and_how_long(running):
    token = running()
    login_trace.at("opening its tab")
    login_trace.page("https://a.example.com/login?token=abc#x")
    login_trace.at("typing the username")
    login_trace.note(form=["username"])
    steps = login_trace.end(token)
    assert [step["n"] for step in steps] == [1, 2]
    assert steps[0]["did"] == "opening its tab"
    assert steps[0]["page"] == "https://a.example.com/login"  # said once it was known
    assert steps[1]["page"] == "https://a.example.com/login"
    assert steps[1]["saw"] == {"form": ["username"]}
    assert all(isinstance(step["ms"], int) for step in steps)


def test_the_steps_are_capped_and_the_rest_counted(running):
    token = running()
    for n in range(login_trace.MAX_STEPS + 5):
        login_trace.at(f"step {n}")
    steps = login_trace.end(token)
    assert len(steps) == login_trace.MAX_STEPS + 1
    assert steps[-1] == {
        "n": login_trace.MAX_STEPS + 1,
        "did": "dropped",
        "saw": {"steps": 5},
    }


def test_a_nested_login_does_not_disturb_the_outer_trace(running):
    outer = running()
    login_trace.at("outer")
    inner = login_trace.start()
    login_trace.at("inner")
    assert [step["did"] for step in login_trace.end(inner)] == ["inner"]
    assert [step["did"] for step in login_trace.end(outer)] == ["outer"]


def test_a_note_with_no_step_starts_one(running):
    token = running()
    login_trace.note(via="work")
    assert login_trace.end(token)[0]["did"] == "starting"


def test_a_login_that_never_began_has_no_last_step(running):
    token = running()
    login_trace.finish("refused")
    assert login_trace.end(token) == []


def test_the_username_is_kept_only_for_a_show_username_login(running):
    for shown in (False, True):
        token = running(show_username=shown)
        login_trace.at("typing the username")
        login_trace.typed_username(USER)
        login_trace.note(error=f"no account for {USER}")
        saw = login_trace.end(token)[0]["saw"]
        assert saw["error"] == "no account for [redacted]"
        assert saw.get("username") == (USER if shown else None)


def test_the_field_kinds_are_noted_not_values(running):
    token = running()
    login_trace.at("waiting")
    login_trace.fields(
        {"username": True, "password": False, "otp": True, "error": True}
    )
    assert login_trace.end(token)[0]["saw"] == {
        "form": ["username", "otp"],
        "page_error": True,
    }


def test_a_value_that_reaches_a_step_is_scrubbed_when_it_is_read_out(running):
    """The caller that forgets: a secret put straight into a step is still taken out."""
    token = running()
    login_trace.at("typing")
    login_trace.note(
        link=f"sign in {PASSWORD}", candidates=[{"text": PASSWORD, "score": 3}]
    )
    steps = login_trace.end(token)
    flat = json.dumps(steps)
    for secret in SECRETS:
        assert secret not in flat
    assert steps[0]["saw"]["candidates"] == [{"text": "[redacted]", "score": 3}]


def test_an_error_text_may_be_longer_than_other_text(running):
    token = running()
    login_trace.at("reading")
    login_trace.note(error="e" * 190, link="l" * 190)
    saw = login_trace.end(token)[0]["saw"]
    assert len(saw["error"]) == 190
    assert len(saw["link"]) == login_trace.TEXT_CAP


def test_a_trace_is_one_line_for_a_refusal(running):
    token = running()
    login_trace.at("loading the login page")
    login_trace.page("https://a.example.com/login?x=1")
    login_trace.at("looking for the password field")
    login_trace.note(gate="not typed: the form's action is on evil.example")
    line = login_trace.compact(login_trace.end(token))
    assert line == (
        "loading the login page @ https://a.example.com/login; looking for the "
        "password field @ https://a.example.com/login (not typed: the form's action "
        "is on evil.example)"
    )


def test_the_trace_reads_as_lines_without_control_characters():
    steps = [
        {"n": 1, "did": "typing", "ms": 5, "page": "https://a.example.com/x" + ESC},
        {
            "n": 2,
            "did": "saw",
            "ms": 9,
            "saw": {"frames": [{"frame": "page", "host": "a"}]},
        },
        "junk",
    ]
    text = chr(10).join(login_trace.lines(steps))
    assert ESC not in text
    assert "typing  https://a.example.com/x" in text
    assert "frames[1]: frame page, host a" in text
    assert login_trace.lines("not a list") == []


# ---------------------------------------------------------------- login_flow.run


@pytest.fixture
def scripted(monkeypatch):
    """``login_flow.run`` with every browser step stubbed and the audit captured."""
    audits = []
    entry = {
        "kind": "password",
        "site": "example.test",
        "login_url": "https://accounts.example.test/in",
        "hosts": ["accounts.example.test"],
        "username": USER,
        "password": PASSWORD,
        "show_username": False,
        "frozen": None,
    }
    browser = types.SimpleNamespace(config=types.SimpleNamespace(port=1))

    async def nothing(*_args):
        return None

    async def closed(*_args):
        return True

    @contextlib.asynccontextmanager
    async def watch(_browser):
        yield

    class Manager:
        async def get_instance(self, _iid):
            return {"browser": browser, "options": None}

    monkeypatch.setattr(vault_store, "entry", lambda _label: entry)
    monkeypatch.setattr(vault_store, "audit", lambda *a, **k: audits.append((a, k)))
    monkeypatch.setattr(vault_store, "freeze", lambda _label: None)
    monkeypatch.setattr(login_launch, "check", nothing)
    monkeypatch.setattr(login_flow, "_open_sealed_tab", nothing)
    monkeypatch.setattr(login_flow, "_finish", closed)
    monkeypatch.setattr(login_seal, "begin", lambda *_a: None)
    monkeypatch.setattr(debug_port_guard, "watch", watch)
    monkeypatch.setattr(debug_port_guard, "closed_windows", lambda _b: 0)

    def script(outcome=None, detail="", raises=None, steps=()):
        async def sealed(_tab, _entry):
            for step in steps:
                login_flow._at(step)
            login_trace.page("https://accounts.example.test/in?token=abc#x")
            login_trace.note(form=["username", "password"])
            if raises is not None:
                raise raises
            return outcome, detail() if callable(detail) else detail

        monkeypatch.setattr(login_flow, "_sealed_login", sealed)

    async def run(label="work"):
        return await login_flow.run(Manager(), "inst-1", label, "agent")

    return script, run, audits, entry


@pytest.mark.parametrize(
    ("outcome", "detail"),
    [
        ("logged_in", "signed in"),
        ("already_logged_in", "no form"),
        ("needs_totp", "a one-time code is being asked for"),
        ("needs_user", "the page gave no clear answer"),
        ("rejected", "the login form came back"),
    ],
)
async def test_every_outcome_carries_a_trace_that_ends_with_it(
    scripted, outcome, detail
):
    script, run, audits, _entry = scripted
    script(outcome, detail, steps=["typing the password"])
    result = await run()
    assert result["outcome"] == outcome
    trace = result["trace"]
    assert [step["did"] for step in trace] == [
        "opening its tab",
        "typing the password",
        "finished",
    ]
    assert trace[-1]["saw"] == {"outcome": outcome}
    assert trace[1]["page"] == "https://accounts.example.test/in"
    assert trace[1]["saw"] == {"form": ["username", "password"]}
    [(_args, kwargs)] = audits
    assert kwargs["trace"] == trace


async def test_a_needs_user_names_its_cause_and_its_command(scripted):
    script, run, audits, _entry = scripted
    script("needs_user", "the page gave no clear answer")
    result = await run()
    assert result["cause"] == "not_confirmed"
    assert result["next"] == "`stealthy login try work --watch`"
    assert result["detail"].endswith("; next: `stealthy login try work --watch`")
    # a command the PRODUCT built into the sentence is kept, nothing added after it
    own = "stealthy login edit work --host x"
    script("needs_user", lambda: f"no form; run {login_cause.command(own)}")
    again = await run()
    assert again["detail"] == "no form; run `stealthy login edit work --host x`"
    assert again["next"] == "`stealthy login edit work --host x`"
    # and the audit line keeps the cause, the command and the sentence
    facts = audits[-1][1]["facts"]
    assert facts["cause"] == again["cause"] and facts["next"] == again["next"]


async def test_a_refusal_ends_with_the_trace_as_one_line(scripted):
    script, run, audits, _entry = scripted
    script(raises=ToolError("the page is not on a host this login may be used on"))
    with pytest.raises(ToolError) as caught:
        await run()
    message = str(caught.value)
    assert message.startswith(
        "the page is not on a host this login may be used on; next: "
        "`stealthy login why work` [trace: "
    )
    assert message.endswith(
        "opening its tab @ https://accounts.example.test/in; "
        "finished @ https://accounts.example.test/in]"
    )
    for secret in (*SECRETS, USER, "token", "abc"):
        assert secret not in message
    [(args, kwargs)] = audits
    assert args[3] == "refused"
    assert kwargs["trace"][-1]["saw"] == {"outcome": "refused"}


async def test_a_login_that_timed_out_keeps_its_own_outcome_and_a_trace(scripted):
    script, run, audits, _entry = scripted
    script(raises=login_flow.LoginTimedOutError("the login did not finish"))
    with pytest.raises(login_flow.LoginTimedOutError) as caught:
        await run()
    assert "[trace: " in str(caught.value)
    assert audits[0][0][3] == "timed_out"


async def test_a_login_that_is_not_stored_says_how_to_list_them(scripted, monkeypatch):
    _script, run, audits, _entry = scripted

    def missing(_label):
        raise KeyError

    monkeypatch.setattr(vault_store, "entry", missing)
    with pytest.raises(ToolError) as caught:
        await run("nope")
    message = str(caught.value)
    assert "no stored login named 'nope'" in message
    assert "`stealthy login list`" in message
    assert "[trace" not in message  # it never took a step
    assert audits[0][0][3] == "refused"
    assert not audits[0][1].get("trace")


async def test_the_username_is_in_the_result_only_for_a_show_username_login(
    scripted, monkeypatch
):
    _script, run, _audits, entry = scripted
    entry["show_username"] = True

    async def sealed(_tab, _entry):
        login_flow._at("typing the username")
        login_trace.typed_username(USER)
        login_trace.note(error=f"no account called {USER}")
        return "needs_user", "x"

    monkeypatch.setattr(login_flow, "_sealed_login", sealed)
    result = await run()
    flat = json.dumps(result["trace"])
    assert flat.count(USER) == 1
    assert '"username": "alice@example.test"' in flat


# ------------------------------------------------------------------ the audit log


def _row(label, outcome, trace=None, n=0):
    row = {
        "time": f"t{n}",
        "label": label,
        "instance": "i",
        "caller": "c",
        "outcome": outcome,
    }
    return {**row, **({"trace": trace} if trace else {})}


@pytest.fixture
def audit(tmp_path, monkeypatch, capsys):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(vault_store, "AUDIT_PATH", path)

    def run(rows, *argv):
        path.write_text(
            chr(10).join(json.dumps(r) for r in rows) + chr(10), encoding="utf-8"
        )
        capsys.readouterr()
        assert cli.main(["login", "audit", *argv]) == 0
        return capsys.readouterr().out

    return run


STEPS = [
    {"n": 1, "did": "opening its tab", "ms": 1},
    {
        "n": 2,
        "did": "looking for the username field",
        "ms": 40,
        "page": "https://a.example.com/in",
        "saw": {
            "frames": [{"frame": "frame", "host": "b.example.com", "allowed": False}]
        },
    },
]


def test_audit_label_shows_only_that_logins_attempts(audit):
    rows = [
        _row("work", "logged_in", n=1),
        _row("shop", "needs_user", n=2),
        _row("work", "rejected", n=3),
    ]
    assert audit(rows, "--label", "work").splitlines() == [
        "t1  work  i  c  logged_in",
        "t3  work  i  c  rejected",
    ]
    assert audit(rows, "--label", "nope") == ""


def test_audit_last_expands_the_trace_of_the_last_attempt(audit):
    rows = [_row("work", "logged_in", n=1), _row("work", "needs_user", STEPS, n=2)]
    out = audit(rows, "--last")
    lines = out.splitlines()
    assert lines[0] == "t2  work  i  c  needs_user"
    assert "opening its tab" in lines[1]
    assert "looking for the username field  https://a.example.com/in" in lines[2]
    assert "frames[1]: frame frame, host b.example.com, allowed False" in lines[3]
    assert "t1" not in out


def test_audit_last_with_a_label_is_that_logins_last_attempt(audit):
    rows = [_row("work", "needs_user", STEPS, n=1), _row("shop", "logged_in", n=2)]
    out = audit(rows, "--last", "--label", "work")
    assert out.splitlines()[0] == "t1  work  i  c  needs_user"
    assert "shop" not in out


def test_audit_last_says_so_when_the_attempt_has_no_steps_or_there_is_none(audit):
    assert "recorded no steps" in audit([_row("work", "logged_in", n=1)], "--last")
    none = audit([_row("work", "logged_in")], "--last", "--label", "x")
    assert "no such attempt" in none


def test_a_hand_edited_audit_line_cannot_move_the_cursor(audit):
    hostile = [
        {"n": 1, "did": "typing" + ESC + "[2J", "ms": 1, "saw": {"error": ESC + "]0;t"}}
    ]
    out = audit([_row("work", "needs_user", hostile)], "--last")
    assert ESC not in out


def test_since_load_counts_readings_of_one_document_and_restarts_on_a_new_one():
    assert login_trace.since_load() is None  # outside a login
    token = login_trace.start()
    try:
        login_trace.page("https://a.example/x", "doc-1")
        login_trace.fields({})
        login_trace.fields({})
        login_trace.page("https://a.example/x", "doc-1")  # the same document
        ms, readings = login_trace.since_load()
        assert readings == 2
        assert 0 <= ms < 5000
        login_trace.page("https://a.example/y", "doc-2")  # a new one
        assert login_trace.since_load()[1] == 0
    finally:
        login_trace.end(token)
