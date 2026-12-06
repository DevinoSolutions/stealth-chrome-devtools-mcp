"""A login's step times cannot tell how long its secrets are (T-25002).

The backend types a vault entry's username and password key by key, so the time that
step takes grows with the text: measured on the base, 828 / 831 / 829 ms for an
18-character password, about 46 ms a character. The trace the caller gets (``ms`` of
each step, the "read N s after it loaded" fact), the audit line that holds the same
steps, and the ``tool login end (N ms)`` line of the backend log all counted it, so
the difference between the "typing the password" step and the next one, or between
any two steps either side of it, was the password's length to within a character.

No browser and no wall-clock tolerance. The time source is replaced by the real one
plus an offset that the stubbed typing advances (46 ms a character), so a run that
"types" 40 characters is 1.5 s longer than one that types 6 *by construction*, and what
is asserted is that the trace, the audit line and the log line do not show it: the
typing step and the step after it carry the same time, and every step of a run with
the long text carries (to within the real overhead of the stubs) the time of the same
step of the run with the short one. The margin between the two is 1.5 s against a bound
of 100 ms.
"""

from __future__ import annotations

import contextlib
import logging
import re
import time
import types

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_flow,
    login_form,
    login_form_action,
    login_frames,
    login_launch,
    login_seal,
    login_trace,
    text_entry,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.logging_setup import with_correlation_id

PER_CHAR_S = 0.046  # measured on the base: about 46 ms a character
SHORT, LONG = 6, 40
#: Far below the 1.5 s the two lengths differ by, far above the stubs' real overhead.
BOUND_MS = 100
HOSTS = ["accounts.example.test"]
STEP_KEYS = {"n", "did", "page", "ms", "saw"}


@pytest.fixture
def typing_clock(monkeypatch):
    """``time.monotonic`` plus an offset the stubbed typing advances, so typing a
    character costs 46 ms of trace time without a test that sleeps."""
    real, offset = time.monotonic, [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: real() + offset[0])

    async def type_characters(_tab, _element, text, _delay, *, before_key):
        offset[0] += PER_CHAR_S * len(text)

    async def nothing(*_args, **_kwargs):
        return None

    async def found(_tab, _kind):
        return object(), "frame-1"

    async def allowed(*_args):
        return ""

    async def holds(_element, _length):
        return True

    monkeypatch.setattr(text_entry, "type_characters", type_characters)
    monkeypatch.setattr(login_form_action, "watch", nothing)
    monkeypatch.setattr(login_form_action, "unwatch", nothing)
    monkeypatch.setattr(debug_port_guard, "verify_clean", nothing)
    monkeypatch.setattr(login_form, "find_field", found)
    monkeypatch.setattr(login_form, "wait_for_frame", nothing)
    monkeypatch.setattr(login_form, "holds", holds)
    monkeypatch.setattr(login_frames, "type_gate", allowed)


@pytest.fixture
def login(monkeypatch, typing_clock):
    """``login_flow.run`` of an entry whose username and password have the lengths the
    test names; ``(result, audit lines)``. Its sealed part types both, then presses
    Enter, so a step sits before, between and after the two typings."""
    audits = []
    entry = {
        "kind": "password",
        "site": "example.test",
        "login_url": "https://accounts.example.test/in",
        "hosts": HOSTS,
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

    async def sealed(_tab, _entry):
        tab = types.SimpleNamespace(browser=None)
        login_flow._at("loading the login page")
        for kind in ("username", "password"):
            await login_flow._type_into(tab, kind, entry[kind], HOSTS)
        login_flow._at("pressing Enter after the password")
        login_flow._at("waiting for the page's answer")
        return "logged_in", "signed in"

    monkeypatch.setattr(vault_store, "entry", lambda _label: entry)
    monkeypatch.setattr(vault_store, "audit", lambda *a, **k: audits.append((a, k)))
    monkeypatch.setattr(login_launch, "check", nothing)
    monkeypatch.setattr(login_flow, "_open_sealed_tab", nothing)
    monkeypatch.setattr(login_flow, "_finish", closed)
    monkeypatch.setattr(login_seal, "begin", lambda *_a: None)
    monkeypatch.setattr(debug_port_guard, "watch", watch)
    monkeypatch.setattr(debug_port_guard, "closed_windows", lambda _b: 0)
    monkeypatch.setattr(login_flow, "_sealed_login", sealed)

    async def run(*, username, password):
        entry["username"], entry["password"] = "u" * username, "p" * password
        result = await login_flow.run(Manager(), "inst-1", "work", "agent")
        return result, audits[-1][1]["trace"]

    return run


def _times(trace):
    return {step["n"]: step.get("ms") for step in trace}


def _step(trace, did):
    [step] = [step for step in trace if step["did"] == did]
    return step


def _after(trace, did):
    return trace[_step(trace, did)["n"]]  # n is 1-based: the step that follows


@pytest.mark.parametrize("kind", ["username", "password"])
async def test_the_typing_step_and_the_one_after_it_carry_the_same_time(login, kind):
    """The difference between a step and the next one was the typing time itself."""
    lengths = {"username": SHORT, "password": SHORT, kind: LONG}
    result, audited = await login(**lengths)
    for trace in (result["trace"], audited):
        typing = _step(trace, f"typing the {kind}")
        assert typing.get("ms") == _after(trace, f"typing the {kind}").get("ms")
        assert set(typing) <= STEP_KEYS  # no second timing field beside ms


@pytest.mark.parametrize("kind", ["username", "password"])
async def test_no_step_time_changes_with_the_length_of_what_was_typed(login, kind):
    """Every step either side of the typing carries the time it had with a text of
    another length: the typing cannot be recomputed from any two steps."""
    short, _ = await login(username=SHORT, password=SHORT)
    other = {"username": SHORT, "password": SHORT, kind: LONG}
    long, audited = await login(**other)
    assert [step["did"] for step in long["trace"]] == [
        step["did"] for step in short["trace"]
    ]
    for trace in (long["trace"], audited):
        for n, ms in _times(trace).items():
            assert abs(ms - _times(short["trace"])[n]) < BOUND_MS, (kind, n)


async def test_the_audit_line_holds_the_steps_the_caller_got(login):
    result, audited = await login(username=LONG, password=LONG)
    assert audited == result["trace"]


async def test_the_backend_log_line_of_a_tool_does_not_count_the_typing(login):
    """``tool login end (N ms)`` is one line of the backend log (and, at INFO, a Sentry
    breadcrumb on the next error): its N counted the typing too."""
    seen = []

    class Collect(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    logger = logging.getLogger("stealth.backend")
    handler, level = Collect(), logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    async def sign_in():
        return await login(username=LONG, password=LONG)

    sign_in.__name__ = "login"
    try:
        await with_correlation_id(sign_in)()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    [ended] = [line for line in seen if line.startswith("tool login end")]
    assert float(re.search(r"\(([\d.]+)ms\)", ended).group(1)) < BOUND_MS, ended


# ------------------------------------------------- the clock the three of them read


def test_a_clock_stands_still_while_a_secret_is_typed(monkeypatch):
    from stealth_chrome_devtools_mcp.embedded import secret_clock

    real, offset = time.monotonic, [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: real() + offset[0])
    before = secret_clock.now()
    with secret_clock.hidden():
        offset[0] += 5
        assert secret_clock.now() - before < 1  # not even inside the block
    assert secret_clock.now() - before < 1  # and not after it


def test_a_clock_is_restored_when_the_typing_raises(monkeypatch):
    from stealth_chrome_devtools_mcp.embedded import secret_clock

    real, offset = time.monotonic, [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: real() + offset[0])
    before = secret_clock.now()
    with pytest.raises(RuntimeError), secret_clock.hidden():
        offset[0] += 5
        raise RuntimeError
    offset[0] += 2  # time outside a block counts again
    assert 1.5 < secret_clock.now() - before < 2.5


async def test_since_load_does_not_count_the_typing(typing_clock):
    """The "read N s after it loaded" fact reads the same clock."""
    token = login_trace.start("work")
    try:
        login_trace.page("https://accounts.example.test/in", "doc-1")
        tab = types.SimpleNamespace(browser=None)
        await login_flow._type_into(tab, "password", "p" * LONG, HOSTS)
        ms, _readings = login_trace.since_load()
        assert ms < BOUND_MS
    finally:
        login_trace.end(token)
