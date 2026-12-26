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
import re
import time
from pathlib import Path

import pytest

import login_bed_identity as identity
import login_bed_provider as fakegle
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
    login_providers,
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
    says: tuple[str, ...] = ()  #: words the detail must hold
    unsent: tuple[str, ...] = ()  #: form fields no POST may carry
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
    # ---- reported from a laptop on 2.1.80, 2026-12-26 (``tests/login_bed_forms.py``)
    Case(
        "two_host_password",
        **IN,
        posts=2,
        reported="bestbuy 2026-12-26 (the password step is on another host)",
    ),
    Case(
        "two_host_code",
        "needs_totp",
        "code_needed",
        cookie=False,
        posts=2,
        says=("code",),
        reported="bestbuy 2026-12-26 (then an e-mailed code: /u/mfa-email-challenge)",
    ),
    # the second host is one this login does not allow: nothing is typed there, and the
    # refusal names the host (a ToolError, which the helper turns into REFUSED)
    Case(
        "two_host_not_allowed",
        "REFUSED",
        "",
        cookie=False,
        posts=1,
        says=("localhost",),
        reported="bestbuy 2026-12-26 (the second host is not one this login allows)",
    ),
    Case(
        "amazon_picker",
        "needs_totp",
        "code_needed",
        cookie=False,
        start="ap/signin",
        posts=1,
        never=("/privacy-notice",),
        reported="amazon 2026-12-26 (Switch accounts, then the password, then /ap/mfa)",
    ),
    # the page lists another person's account only: it is never pressed (the stored
    # password would go to that account), and "Add account" is the way to sign in as ours
    Case(
        "amazon_picker_other",
        "needs_totp",
        "code_needed",
        cookie=False,
        start="ap/signin",
        posts=1,
        never=("?remembered=other", "/privacy-notice"),
        reported="amazon 2026-12-26 (a remembered account that is not this login's)",
    ),
    Case(
        "hn_two_forms",
        **IN,
        start="login",
        posts=1,
        unsent=("creating",),
        reported="hackernews 2026-12-26 (a login form and a create-account form)",
    ),
    Case(
        "hn_two_forms_wrong",
        "rejected",
        "password_rejected",
        cookie=False,
        frozen=True,
        wrong=True,
        posts=1,
        unsent=("creating",),
        says=("Bad login.",),
        reported="hackernews 2026-12-26 (rejected, and no error text read)",
    ),
    Case(
        "landing_home_signin",
        **IN,
        posts=1,
        says=("/members", "--home-url"),
        reported="domainagents, tiktok developers, gocardless 2026-12-26 (not_confirmed)",
    ),
    # the invisible reCAPTCHA badge is on the signed-in page and on the login page: it is
    # no puzzle, so the landing page still counts and a wrong password is still a freeze
    Case(
        "landing_badge",
        **IN,
        posts=1,
        says=("/members", "--home-url"),
        reported="review 2026-12-26 (a signed-in landing page with a reCAPTCHA badge)",
    ),
    Case(
        "badge_rejected",
        "rejected",
        "password_rejected",
        cookie=False,
        frozen=True,
        wrong=True,
        posts=1,
        says=("Invalid email or password",),
        reported="review 2026-12-26 (a real rejection on a page with a reCAPTCHA badge)",
    ),
    Case(
        "landing_step",
        "needs_user",
        "second_step",
        cookie=False,
        posts=1,
        reported="review 2026-12-26 (a method chooser of buttons: never a session)",
    ),
    Case(
        "landing_error_page",
        "needs_user",
        "not_confirmed",
        cookie=False,
        wrong=True,
        posts=1,
        says=("Invalid email or password",),
    ),
    Case(
        "landing_captcha",
        "needs_user",
        "not_confirmed",
        cookie=False,
        posts=1,
        says=("human",),
    ),
    Case(
        "code_spa",
        "needs_totp",
        "code_needed",
        cookie=False,
        posts=1,
        reported="walmart seller 2026-12-26 (2-step verification, a code sent by e-mail)",
    ),
    Case(
        "code_nav",
        "needs_totp",
        "code_needed",
        cookie=False,
        posts=1,
        reported="walmart seller 2026-12-26 (the same page as a new document)",
    ),
    Case(
        "security_text",
        "needs_user",
        "second_step",
        cookie=False,
        never=("/answer",),
        reported="jobbank 2026-12-26 (not_confirmed on /login/loginsecurityanswers)",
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
    wrong.extend(
        f"{name!r} was sent in a POST"
        for name in case.unsent
        if any(name in post for post in bed.posts)
    )
    detail = str(result.get("detail"))
    wrong.extend(
        f"the detail lacks {text!r}" for text in case.says if text not in detail
    )
    for post in bed.posts:
        sent = post.get("password", "") + post.get("pw", "") + post.get("answer", "")
        if sent and not post["path"].endswith(
            ("/login", "/pass", "/api", "/signin", "/password")
        ):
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


# ------------------------------------------------ a provider login that stores no password
#
# "Continue with <provider>" for a profile that is ALREADY signed in at the provider by
# hand (owner, 2026-12-24): the entry holds the site, the provider and the account to
# pick, and nothing secret. The provider is a fake one on the bed's other listener
# (``login_bed_provider``), registered for the length of one test through the provider
# table's data (``login_providers.PROVIDERS``); production lists only real ones.


@dataclasses.dataclass(frozen=True)
class ProviderCase:
    id: str
    outcome: str
    cause: str
    cookie: bool  #: is the SITE's session cookie in the profile afterwards
    picked: tuple[str, ...] = ()  #: the accounts the provider was told were chosen
    posts: tuple[str, ...] = ()  #: exactly the paths POSTed to, on either listener
    never: tuple[str, ...] = ()  #: paths that must never be requested
    account: str = fakegle.OWNER  #: what the entry names
    accounts: tuple[str, ...] = (
        fakegle.OWNER,
        fakegle.OTHER,
    )  #: signed in at the provider
    provider_session: bool = True  #: the profile is signed in at the provider
    consent: bool = False
    allow_consent: bool = False
    reauth: bool = False
    signed_out: tuple[str, ...] = ()  #: listed by the chooser as "Signed out"
    auto: bool = False  #: with one account signed in the provider shows no chooser
    interstitial: bool = False  #: a page of the provider that is not recognised
    untraced: tuple[str, ...] = ()  #: words the login's trace must not hold
    deny: bool = False  #: the provider sends the visitor back with an OAuth error
    confirmed: bool | None = None  #: ``account_confirmed``; None: True if logged_in
    says: tuple[str, ...] = ()  #: what the detail must hold
    shape: str = "provider_site"  #: the site; "single" has a password form only
    grant: bool = False  #: the profile is signed in at the SITE before the login
    start: str = "login"
    red: str = ""


PROVIDER_CASES = [
    ProviderCase(
        "signed_in_and_listed",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        confirmed=True,
    ),
    ProviderCase(
        "found_through_the_home_page",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        start="",
    ),
    ProviderCase(
        "the_second_account_is_picked_by_name",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OTHER,),
        account=fakegle.OTHER,
    ),
    ProviderCase(
        "the_account_is_matched_without_regard_to_case",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        account=fakegle.OWNER.upper(),
    ),
    ProviderCase(
        "provider_signed_out",
        "needs_user",
        "provider_signed_out",
        False,
        provider_session=False,
        never=("/chooser", "/pick"),
    ),
    ProviderCase(
        "the_site_has_no_button_for_the_provider",
        "needs_user",
        "provider_button_missing",
        False,
        shape="single",
        never=("/authorize",),
    ),
    ProviderCase(
        "the_account_is_listed_but_signed_out",
        "needs_user",
        "provider_signed_out",
        False,
        signed_out=(fakegle.OWNER,),
        never=("/pick",),
    ),
    ProviderCase(
        "account_not_among_those_signed_in",
        "needs_user",
        "provider_account_missing",
        False,
        accounts=(fakegle.OTHER, "third@example.test"),
        never=("/pick",),
    ),
    ProviderCase(
        "consent_shown_and_not_allowed",
        "needs_user",
        "provider_consent",
        False,
        picked=(),
        consent=True,
    ),
    ProviderCase(
        "consent_shown_and_allowed",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        posts=("/consent",),
        consent=True,
        allow_consent=True,
        confirmed=True,
    ),
    ProviderCase(
        "the_provider_asks_for_its_password",
        "needs_user",
        "provider_reauth",
        False,
        reauth=True,
        never=("/chooser", "/pick"),
    ),
    ProviderCase(
        "no_chooser_is_shown_and_the_tab_comes_back_signed_in",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        accounts=(fakegle.OWNER,),
        auto=True,
        never=("/chooser",),
        confirmed=False,
        says=("showed no chooser", "was not confirmed"),
    ),
    ProviderCase(
        "no_chooser_and_the_only_account_is_another_one_is_not_confirmed",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OTHER,),
        accounts=(fakegle.OTHER,),
        auto=True,
        never=("/chooser",),
        confirmed=False,
        says=("showed no chooser", "was not confirmed"),
    ),
    ProviderCase(
        "no_chooser_and_a_consent_screen_for_another_account_is_not_pressed",
        "needs_user",
        "provider_account_missing",
        False,
        accounts=(fakegle.OTHER,),
        auto=True,
        consent=True,
        allow_consent=True,
        never=("/chooser",),
        untraced=(fakegle.OTHER,),
        says=("none is the one this login names",),
    ),
    ProviderCase(
        "no_chooser_and_consent_straight_away_is_not_allowed",
        "needs_user",
        "provider_consent",
        False,
        accounts=(fakegle.OWNER,),
        auto=True,
        consent=True,
        never=("/chooser",),
    ),
    ProviderCase(
        "no_chooser_and_consent_straight_away_is_allowed",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        posts=("/consent",),
        accounts=(fakegle.OWNER,),
        auto=True,
        consent=True,
        allow_consent=True,
        never=("/chooser",),
        confirmed=True,
    ),
    ProviderCase(
        "a_continue_button_on_a_page_that_is_not_the_consent_screen_is_not_pressed",
        "needs_user",
        "provider_stuck",
        False,
        allow_consent=True,
        interstitial=True,
    ),
    ProviderCase(
        "the_provider_button_is_drawn_in_the_providers_own_frame",
        "needs_user",
        "provider_button_in_frame",
        False,
        shape="provider_frame",
        never=("/authorize",),
    ),
    ProviderCase(
        "the_button_is_drawn_after_the_pages_own_sign_in_link",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        shape="provider_site_late",
        never=("/signin-help",),
    ),
    ProviderCase(
        "the_sign_in_link_goes_straight_to_the_providers_chooser",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        shape="provider_site_direct",
        untraced=(fakegle.OTHER, "Use another account"),
    ),
    ProviderCase(
        "the_provider_sends_the_visitor_back_with_an_oauth_error",
        "needs_user",
        "provider_refused",
        False,
        deny=True,
    ),
    ProviderCase(
        "the_site_is_already_signed_in",
        "already_logged_in",
        "signed_in",
        True,
        grant=True,
        never=("/authorize", "/chooser", "/pick"),
    ),
]


def _provider_entry(bed, case):
    return {
        "kind": "provider",
        "site": "127.0.0.1",
        "provider": "fakegle",
        "account": case.account,
        "allow_consent": case.allow_consent,
        "login_url": bed.url(f"/{case.start}"),
    }


def _fakegle(bed):
    """The test provider's row in the provider table: Google's selectors, the fake's
    own origin (the bed's other listener) and the words of its button."""
    return login_providers.PROVIDERS["google"]._replace(
        name="Fakegle",
        origins=(bed.url("", other=True),),
        button=re.compile(r"\b(continue|sign in) with fakegle\b", re.IGNORECASE),
        consent_page=re.compile(r"^/consent$"),
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            case,
            id=case.id,
            marks=[pytest.mark.xfail(reason=case.red, strict=True)] if case.red else [],
        )
        for case in PROVIDER_CASES
    ],
)
async def test_provider_account(case, bed_for, monkeypatch):
    bed = bed_for(case.shape)
    bed.provider = fakegle.FakeProvider(
        case.accounts,
        consent=case.consent,
        reauth=case.reauth,
        signed_out=case.signed_out,
        auto=case.auto,
        interstitial=case.interstitial,
        deny=case.deny,
    )
    monkeypatch.setitem(login_providers.PROVIDERS, "fakegle", _fakegle(bed))
    unlocked_vault({bed.shape: _provider_entry(bed, case)})
    async with _browser() as (iid, _spawned):
        if case.provider_session:  # a person signed in at the provider by hand
            await get_fn("navigate")(
                instance_id=iid, url=bed.url("/signin", other=True)
            )
        if case.grant:
            await get_fn("navigate")(instance_id=iid, url=bed.url("/grant"))
            assert await _whoami(iid, bed) == "SIGNED-IN"
        bed.gets.clear()
        bed.posts.clear()
        result = await _login(iid, bed.shape)
        story = _story(result, bed)
        signed_in = await _whoami(iid, bed) == "SIGNED-IN"
    entry = vault_store.entry(bed.shape)
    wrong = []
    if result.get("outcome") != case.outcome:
        wrong.append(f"outcome {result.get('outcome')!r}, wanted {case.outcome!r}")
    if result.get("cause") != case.cause:
        wrong.append(f"cause {result.get('cause')!r}, wanted {case.cause!r}")
    if signed_in != case.cookie:
        wrong.append(f"site session cookie: {signed_in}, wanted {case.cookie}")
    if tuple(bed.provider.picked) != case.picked:
        wrong.append(f"accounts picked {bed.provider.picked}, wanted {case.picked}")
    confirmed = (
        case.confirmed
    )  # a login that signed in saw the account unless it says not
    if confirmed is None and case.outcome == "logged_in":
        confirmed = True
    if result.get("account_confirmed") is not confirmed:
        wrong.append(
            f"account_confirmed {result.get('account_confirmed')!r}, wanted {confirmed!r}"
        )
    wrong.extend(
        f"the detail lacks {text!r}"
        for text in case.says
        if text not in str(result.get("detail"))
    )
    posted = tuple(post["path"] for post in bed.posts)
    if posted != case.posts:
        wrong.append(f"POSTs {posted}, wanted {case.posts}")
    wrong.extend(
        f"{path} was requested, and must never be"
        for path in case.never
        if bed.fetched(path)
    )
    wrong.extend(
        f"the trace holds {text!r}"
        for text in case.untraced
        if text in json.dumps(result.get("trace"))
    )
    if entry.get("frozen"):
        wrong.append("the login was frozen: a provider login never is")
    if "password" in entry or "username" in entry:
        wrong.append("the entry holds a secret")
    assert not wrong, "; ".join(wrong) + story


# --------------------------------------------------- through an identity host (a seller portal)


@dataclasses.dataclass(frozen=True)
class IdentityCase:
    """A seller site whose "Sign In" goes to an identity host of another origin that holds
    the provider's button (``login_bed_identity``)."""

    id: str
    mode: str  #: what the button does: redirect, popup or blocked
    outcome: str
    cause: str
    cookie: bool
    picked: tuple[str, ...] = ()
    provider_session: bool = True
    never: tuple[str, ...] = ()
    popup: bool = False  #: a window of the provider is expected to have been opened
    late_s: float = (
        0.0  #: the identity page draws its controls this long after it loads
    )
    button: bool = True  #: the drawn identity page has the provider's button
    within_s: float = 0.0  #: the login must have ended within this long (0: no bound)
    says: tuple[str, ...] = ()  #: what the detail must hold
    never_says: tuple[str, ...] = ()  #: what the detail must not hold
    unload_s: float = 0.0  #: the identity page takes this long to unload when closed
    hung_frame: bool = False  #: the drawn page adds a frame of another site that hangs
    asked: tuple[str, ...] = ()  #: paths the page must have requested (its own frames)


#: How long after it loads the late identity page draws its controls (a real portal's was
#: about 0.5 s later than the walk's first read at 2.5 s; here the first read comes sooner
#: still, so the page is certainly caught undrawn).
LATE_DRAW_S = 1.5
#: How long a login whose identity page never shows the button may take: the walk's own
#: wait for one page (``login_discover.WAIT_S``) with the site's page before it and the
#: provider's home look after it, never the walk's whole budget.
NO_BUTTON_WITHIN_S = 25.0
#: How long the identity page of the slow-unload case holds the tab after it is closed.
SLOW_UNLOAD_S = 4.0
#: The pages a login must never ask for: the site's and the identity host's sign-up
#: links, and the reCAPTCHA frame's checkbox.
UNTOUCHED = ("/signup", "/signup2", "/recaptcha/clicked")
#: The paths of the PROVIDER's listener (the identity host has an ``/authorize`` of its
#: own, so these are asked of the provider's requests alone).
PROVIDER_PATHS = ("/authorize", "/chooser", "/pick")
IDENTITY_CASES = [
    IdentityCase(
        "the_button_is_on_an_identity_host_and_the_tab_is_redirected",
        "redirect",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        never=UNTOUCHED,
    ),
    IdentityCase(
        "the_provider_opens_in_a_popup_and_the_opener_continues",
        "popup",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        never=UNTOUCHED,
        popup=True,
    ),
    IdentityCase(
        "the_popup_never_opens",
        "blocked",
        "needs_user",
        "provider_window_missing",
        False,
        never=(*UNTOUCHED, "/chooser", "/pick"),
    ),
    IdentityCase(
        "a_popup_of_a_page_that_is_not_the_provider_is_closed_unread",
        "foreign",
        "needs_user",
        "provider_stuck",
        False,
        never=(*UNTOUCHED, "/authorize", "/chooser", "/pick"),
    ),
    IdentityCase(
        "a_blank_popup_sent_to_a_page_that_is_not_the_provider_is_closed_unread",
        "blank_foreign",
        "needs_user",
        "provider_stuck",
        False,
        never=(*UNTOUCHED, "/authorize", "/chooser", "/pick"),
    ),
    IdentityCase(
        "the_page_draws_its_buttons_after_it_was_first_read",
        "redirect",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        never=(*UNTOUCHED, *identity.FOOTER_PATHS),
        late_s=LATE_DRAW_S,
    ),
    IdentityCase(
        "the_popup_of_a_late_drawn_button_opens_and_the_opener_continues",
        "popup",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        never=(*UNTOUCHED, *identity.FOOTER_PATHS),
        popup=True,
        late_s=LATE_DRAW_S,
    ),
    IdentityCase(
        "the_button_never_appears_on_the_identity_host",
        "redirect",
        "needs_user",
        "provider_button_missing",
        False,
        never=(*UNTOUCHED, *identity.FOOTER_PATHS, *PROVIDER_PATHS),
        late_s=LATE_DRAW_S,
        button=False,
        within_s=NO_BUTTON_WITHIN_S,
        says=("sign-in page at 127.0.0.1", "shows no Fakegle button"),
        never_says=("--login-url",),
    ),
    IdentityCase(
        "the_page_adds_a_visible_frame_a_hidden_provider_frame_and_a_hidden_frame_that_never_loads",
        "redirect",
        "logged_in",
        "signed_in",
        True,
        picked=(fakegle.OWNER,),
        never=(*UNTOUCHED, *identity.FOOTER_PATHS),
        late_s=LATE_DRAW_S,
        hung_frame=True,
        asked=("/hang",),
    ),
    IdentityCase(
        "an_identity_page_that_is_slow_to_unload_still_has_its_tab_closed",
        "redirect",
        "needs_user",
        "provider_button_missing",
        False,
        never=(*UNTOUCHED, *identity.FOOTER_PATHS, *PROVIDER_PATHS),
        late_s=LATE_DRAW_S,
        button=False,
        unload_s=SLOW_UNLOAD_S,
    ),
    IdentityCase(
        "the_provider_is_signed_out_in_the_popup",
        "popup",
        "needs_user",
        "provider_signed_out",
        False,
        provider_session=False,
        never=(*UNTOUCHED, "/chooser", "/pick"),
        popup=True,
    ),
]


async def _pages(iid) -> list[str]:
    """The ids of the browser's page targets (a sealed popup is among them)."""
    data = await tool_runtime.browser_manager.get_instance(iid)
    browser = data["browser"]
    await browser.update_targets()
    return sorted(
        str(tab.target.target_id)
        for tab in browser.targets
        if getattr(getattr(tab, "target", None), "type_", "") == "page"
    )


async def _pages_back_to(iid, before: list[str]) -> list[str]:
    """The page targets once the ones a login opened are gone (up to a few seconds)."""
    for _ in range(20):
        now = await _pages(iid)
        if len(now) <= len(before):
            return now
        await asyncio.sleep(0.5)
    return await _pages(iid)


@pytest.mark.parametrize("case", [pytest.param(c, id=c.id) for c in IDENTITY_CASES])
async def test_provider_through_an_identity_host(case, bed_for, monkeypatch):
    bed = bed_for("identity_site")
    bed.provider = fakegle.FakeProvider()
    bed.idp = identity.IdentitySite(
        case.mode, case.late_s, case.button, case.unload_s, case.hung_frame
    )
    monkeypatch.setitem(login_providers.PROVIDERS, "fakegle", _fakegle(bed))
    entry = {
        "kind": "provider",
        "site": "127.0.0.1",
        "provider": "fakegle",
        "account": fakegle.OWNER,
        "allow_consent": False,
        "login_url": bed.url("/"),
    }
    unlocked_vault({bed.shape: entry})
    async with _browser() as (iid, _spawned):
        if case.provider_session:
            await get_fn("navigate")(
                instance_id=iid, url=bed.url("/signin", other=True)
            )
        before = await _pages(iid)
        bed.gets.clear()
        bed.posts.clear()
        started = time.monotonic()
        result = await _login(iid, bed.shape)
        took = time.monotonic() - started
        story = _story(result, bed) + f" (took {took:.1f} s)"
        after = await _pages_back_to(iid, before)
        signed_in = await _whoami(iid, bed) == "SIGNED-IN"
    wrong = []
    if result.get("outcome") != case.outcome:
        wrong.append(f"outcome {result.get('outcome')!r}, wanted {case.outcome!r}")
    if result.get("cause") != case.cause:
        wrong.append(f"cause {result.get('cause')!r}, wanted {case.cause!r}")
    if signed_in != case.cookie:
        wrong.append(f"site session cookie: {signed_in}, wanted {case.cookie}")
    if tuple(bed.provider.picked) != case.picked:
        wrong.append(f"accounts picked {bed.provider.picked}, wanted {case.picked}")
    if bed.posts:
        wrong.append(f"POSTs {[post['path'] for post in bed.posts]}, wanted none")
    if case.popup and not bed.provider_fetched("/authorize"):
        wrong.append("the provider was never asked: no window of it was opened")
    if len(after) > len(before):
        wrong.append(f"{len(after) - len(before)} page(s) the login opened are left")
    if case.within_s and took > case.within_s:
        wrong.append(f"took {took:.1f} s, wanted within {case.within_s:g} s")
    detail = str(result.get("detail"))
    wrong.extend(
        f"the detail lacks {text!r}" for text in case.says if text not in detail
    )
    wrong.extend(
        f"the detail holds {text!r}" for text in case.never_says if text in detail
    )
    wrong.extend(
        f"{path} was never requested" for path in case.asked if not bed.fetched(path)
    )
    if "could not be closed" in detail:
        wrong.append("the answer says the login's tab could not be closed")
    wrong.extend(
        f"{path} was requested, and must never be"
        for path in case.never
        if (bed.provider_fetched if path in PROVIDER_PATHS else bed.fetched)(path)
    )
    assert not wrong, "; ".join(wrong) + story
