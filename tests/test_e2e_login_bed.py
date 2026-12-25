"""The login bed: the ``login`` tool against every sign-in shape, headed, real Chrome.

Why this file exists (owner, 2026-12-23): the vault login passed its tests and failed
the first real page it met, twice. The older login tests spawn the browser with the
vault file set aside, on a ``user_data_dir`` path, headless, and call ``login_flow.run``;
their identifier-first page is ``type=email``, which the real one was not. This bed
runs the way a person's agent does:

* the vault EXISTS and is unlocked before the browser is spawned (vault mode is on);
* the browser is the product's own unnamed clone (``spawn_browser()``), HEADED, under
  a throwaway session root; nothing of the owner's is read, and there is no
  passphrase prompt: the test makes the vault and its random credentials itself;
* the sign-in is the ``login`` TOOL;
* each case's login has its own label (the product remembers a label between logins,
  as it does for a person);
* every case states the outcome, the cause, whether the login is frozen, and whether
  the session cookie is in the profile afterwards (asked from the caller's own tab),
  and what must never have been sent.

The rule (same date): a login failure the owner reports becomes a shape in
``tests/login_bed_sites.py`` and a case here FIRST, is seen red, and is fixed after.
A case's ``reported`` names the report. The tool function is called in-process, as in
every other integration test here; the transport is ``tests/test_e2e_transport*.py``'s.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
from pathlib import Path

import pytest

import login_bed_sites as sites
from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    released,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import (
    backend_registry,
    display_context,
    login_home,
    tool_runtime,
    vault_crypto,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import LOOPBACK_ENV, password_entry, reset, unlocked_vault

pytestmark = integration_pytestmark()

#: The longest one step (a spawn, a login, a close) may take.
STEP_S = 150.0


@dataclasses.dataclass(frozen=True)
class Case:
    shape: str
    outcome: str
    cause: str
    cookie: bool  #: is the session cookie in the profile afterwards
    frozen: bool = False
    start: str = "login"  #: the entry's login_url, under ``/<shape>/``
    wrong: bool = False  #: the vault holds the WRONG password
    grant: bool = False  #: the profile is signed in before the login
    posts: int | None = None  #: exactly how many POSTs may reach the site
    never: tuple[str, ...] = ()  #: paths that must never be requested or posted to
    reported: str = ""
    #: Why this case is still RED: it is expected to fail, strictly, so the day a fix
    #: turns it green the suite says so and this line has to go.
    red: str = ""


IN = {"outcome": "logged_in", "cause": "signed_in", "cookie": True}
CASES = [
    Case("single", **IN),
    Case("user_first_hinted", **IN),
    Case("user_first_plain", **IN, reported="bestbuy 2026-12-23 (twice)"),
    Case("user_first_spa", **IN),
    Case(
        "user_first_formless",
        **IN,
        posts=1,
        reported="review 2026-12-25 (an email box in no <form> read as no form)",
    ),
    # a wrong password on that page: the site shows the email step again (an error in the
    # same document, or a new document). The page cannot say whether the username or
    # the password was wrong, so it is NOT a rejection (which freezes the entry): the
    # person looks at it. Never logged_in.
    Case(
        "user_first_formless_wrong",
        "needs_user",
        "not_confirmed",
        cookie=False,
        wrong=True,
        posts=1,
        reported="review 2026-12-25 (D: a rejection that lands on a formless email page)",
    ),
    Case(
        "user_first_formless_wrong_reload",
        "needs_user",
        "not_confirmed",
        cookie=False,
        wrong=True,
        posts=1,
    ),
    Case("frame_same_origin", **IN),
    Case("frame_cross_origin", **IN),
    Case(
        "security_question",
        "needs_user",
        "second_step",
        cookie=False,
        never=("/answer",),
        reported="jobbank 2026-12-23 (frozen on a false rejection)",
    ),
    Case("mfa", "needs_totp", "code_needed", cookie=False, never=("/code",)),
    Case("mfa_passthrough", **IN, reported="amazon 2026-12-23 (is logged_in true?)"),
    Case("already", "already_logged_in", "signed_in", cookie=True, grant=True, posts=0),
    Case(
        "wrong_error",
        "rejected",
        "password_rejected",
        cookie=False,
        frozen=True,
        wrong=True,
        posts=1,
    ),
    Case(
        "wrong_silent",
        "rejected",
        "password_rejected",
        cookie=False,
        frozen=True,
        wrong=True,
        posts=1,
    ),
    Case("banner", **IN),
    Case(
        "late_password",
        **IN,
        posts=1,
    ),
    Case(
        "newegg_both",
        **IN,
        start="",
        never=("/register",),
        reported="newegg 2026-12-23 (a register link was followed)",
    ),
    # the seller portal's sign-in widget: a frame on another host, email then password
    Case("newegg_frame", **IN, posts=1, never=("/register",)),
    Case(
        "reauth",
        "already_logged_in",
        "signed_in",
        cookie=True,
        grant=True,
        start="",
        posts=0,
        reported="amazon 2026-12-23 (signed in, sent to re-enter the password)",
    ),
    Case(
        "reauth_page",
        **IN,
        grant=True,
        start="signin",
        posts=1,
        reported="amazon 2026-12-23 (the re-entry page itself: type the password there)",
    ),
]


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture(autouse=True)
def _isolated(tmp_empty_root, tmp_path, monkeypatch):
    """A throwaway session root, browser record and vault. The owner's are untouched."""
    real = backend_registry.STATE_DIR / "vault.json"
    stamp = real.stat().st_mtime_ns if real.exists() else None
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    monkeypatch.setattr(
        tool_runtime.process_cleanup, "pid_file", tmp_path / "browser_pids.json"
    )
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", vault_dir / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", vault_dir / "audit.jsonl")
    monkeypatch.setenv(LOOPBACK_ENV, "1")
    # a real site's walk starts from its https root; the bed's site is its own root
    monkeypatch.setattr(login_home, "walk_root", login_home.root)
    get_settings.cache_clear()
    reset()
    yield tmp_empty_root
    reset()
    get_settings.cache_clear()
    now = real.stat().st_mtime_ns if real.exists() else None
    assert now == stamp, "a bed test touched the real vault file"


@pytest.fixture
def bed_for():
    """Start the site of one shape; every site started is stopped afterwards."""
    started = []

    def start(shape):
        bed = sites.Bed(shape)
        bed.start()
        started.append(bed)
        return bed

    yield start
    for bed in started:
        bed.stop()


def _entry(bed, *, start="login", wrong=False):
    return password_entry(
        site="127.0.0.1",
        login_url=bed.url(f"/{start}"),
        hosts=["127.0.0.1"],
        username=sites.USER,
        password=sites.WRONG if wrong else sites.RIGHT,
    )


async def _bounded(what, awaitable):
    try:
        async with asyncio.timeout(STEP_S):
            return await awaitable
    except TimeoutError:
        raise AssertionError(f"{what} took over {STEP_S:g} s") from None


@contextlib.asynccontextmanager
async def _browser(**spawn_args):
    """The product's own spawn, headed, with the vault already there."""
    if not display_context.can_show_windows():
        pytest.skip("this context cannot show a window, and the bed is headed")
    assert vault_store.VAULT_PATH.exists(), "the vault must exist before the spawn"
    spawned = await _bounded(
        "spawn_browser",
        get_fn("spawn_browser")(headless=False, **spawn_args, **sandbox_kwargs()),
    )
    assert spawned["headless"] is False, spawned
    iid = spawned["instance_id"]
    directory = spawned["spawn_diagnostics"]["profile_selection"]["user_data_dir"]
    try:
        yield iid, spawned
    finally:
        close = get_fn("close_instance")
        named = {"session": spawn_args["session"]} if "session" in spawn_args else {}
        with contextlib.suppress(Exception):
            await _bounded("close_instance", close(instance_id=iid, **named))
        await released(directory)


async def _login(iid, label):
    """The ``login`` tool's answer; a refusal is turned into one so a case can say
    what it got in one line."""
    try:
        return await _bounded("login", get_fn("login")(instance_id=iid, label=label))
    except ToolError as error:
        return {"outcome": "REFUSED", "cause": "", "detail": str(error), "trace": []}


async def _whoami(iid, bed):
    await get_fn("navigate")(instance_id=iid, url=bed.url("/whoami"))
    return str(await eval_js(iid, "return document.body.innerText;")).strip()


def _story(result, bed):
    """What happened, for a red case's message: no secret is in any of it."""
    steps = [
        " ".join(
            str(step.get(key, ""))
            for key in ("step", "did", "page", "saw")
            if step.get(key)
        )[:260]
        for step in result.get("trace") or []
        if isinstance(step, dict)
    ]
    posts = [post["path"] for post in bed.posts]
    return (
        f"\noutcome={result.get('outcome')} cause={result.get('cause')}"
        f"\ndetail={str(result.get('detail'))[:600]}"
        f"\nGETs={[g.split('?')[0] for g in bed.gets]}\nPOSTs={posts}\ntrace:\n  "
        + "\n  ".join(steps)
    )


def _param(case: Case) -> object:
    marks = [pytest.mark.xfail(reason=case.red, strict=True)] if case.red else []
    return pytest.param(case, id=case.shape, marks=marks)


@pytest.mark.parametrize("case", [_param(case) for case in CASES])
async def test_shape(case, bed_for):
    bed = bed_for(case.shape)
    unlocked_vault({bed.shape: _entry(bed, start=case.start, wrong=case.wrong)})
    async with _browser() as (iid, _spawned):
        if case.grant:
            await get_fn("navigate")(instance_id=iid, url=bed.url("/grant"))
            assert await _whoami(iid, bed) == "SIGNED-IN"
            bed.gets.clear()
        result = await _login(iid, bed.shape)
        story = _story(result, bed)
        signed_in = await _whoami(iid, bed) == "SIGNED-IN"
    said = str(result) + str(bed.gets)
    assert sites.RIGHT not in said and sites.WRONG not in said, "a password leaked"
    frozen = bool(vault_store.entry(bed.shape).get("frozen"))
    wrong = []
    if result.get("outcome") != case.outcome:
        wrong.append(f"outcome {result.get('outcome')!r}, wanted {case.outcome!r}")
    if result.get("cause") != case.cause:
        wrong.append(f"cause {result.get('cause')!r}, wanted {case.cause!r}")
    if signed_in != case.cookie:
        wrong.append(
            f"session cookie in the profile: {signed_in}, wanted {case.cookie}"
        )
    if frozen != case.frozen:
        wrong.append(f"frozen: {frozen}, wanted {case.frozen}")
    if case.posts is not None and len(bed.posts) != case.posts:
        wrong.append(f"{len(bed.posts)} POSTs, wanted {case.posts}")
    wrong.extend(
        f"{path} was requested, and must never be"
        for path in case.never
        if bed.fetched(path) or bed.posted_to(path)
    )
    for post in bed.posts:
        sent = post.get("password", "") + post.get("answer", "")
        if sent and not post["path"].endswith(("/login", "/pass", "/api")):
            wrong.append(f"a password was posted to {post['path']}")
    assert not wrong, "; ".join(wrong) + story


async def test_a_register_link_is_never_followed_as_a_sign_in_link(bed_for):
    """REPORTED (newegg 2026-12-23). The page's only account link says CREATE AN
    ACCOUNT. Nothing is typed anywhere and the register page is never opened."""
    bed = bed_for("newegg_register_only")
    unlocked_vault({bed.shape: _entry(bed, start="")})
    async with _browser() as (iid, _spawned):
        result = await _login(iid, bed.shape)
        story = _story(result, bed)
    assert not bed.fetched("/register"), "the register page was opened" + story
    assert bed.posts == [], "something was posted" + story
    assert result.get("outcome") == "needs_user", story
    assert result.get("cause") == "no_form", story
    assert not vault_store.entry(bed.shape).get("frozen"), story


#: REPORTED (2026-12-23, twice). What the owner's shared profile has turned on in
#: chrome://flags, read from its ``Local State`` that day.
OWNER_FLAGS = [
    "enable-standard-device-bound-session-credentials-federated-sessions@3",
    "enable-standard-device-bound-session-credentials@3",
    "enable-standard-device-bound-session-google@2",
]


def _flags(profile: Path) -> list[str]:
    state = json.loads((profile / "Local State").read_text(encoding="utf-8"))
    return list((state.get("browser") or {}).get("enabled_labs_experiments") or [])


async def test_a_login_in_the_default_session_reaches_every_new_clone(
    bed_for, _isolated
):
    """REPORTED (2026-12-23, twice): ``login`` is refused in ``default``, the one
    session every clone is copied from, so a vault login never restores the shared
    sign-ins. Here ``default`` has the owner's flags, the login runs in it, and a
    clone spawned afterwards must be signed in: once while ``default`` is still
    open, and once after it is closed (what a restart leaves)."""
    bed = bed_for("default_session")
    unlocked_vault({bed.shape: _entry(bed)})
    master = Path(_isolated["master"])
    async with _browser(session="default"):
        pass  # first run: Chrome makes the profile
    state_file = master / "Local State"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state.setdefault("browser", {})["enabled_labs_experiments"] = OWNER_FLAGS
    state_file.write_text(json.dumps(state), encoding="utf-8")
    problems = []
    async with _browser(session="default") as (iid, _spawned):
        assert _flags(master), "Chrome dropped the flags, so this proves nothing"
        result = await _login(iid, bed.shape)
        story = _story(result, bed)
        if result.get("outcome") != "logged_in":
            problems.append(f"login in default: {result.get('outcome')!r}")
        elif await _whoami(iid, bed) != "SIGNED-IN":
            problems.append("default itself is not signed in after logged_in")
        async with _browser() as (clone, _c):
            if await _whoami(clone, bed) != "SIGNED-IN":
                problems.append("a clone spawned while default is open: signed out")
    async with _browser() as (clone, _c):
        if await _whoami(clone, bed) != "SIGNED-IN":
            problems.append("a clone spawned after default closed: signed out")
    assert not problems, "; ".join(problems) + story
