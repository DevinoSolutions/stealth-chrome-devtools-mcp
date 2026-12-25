"""What a provider login does on the way to, and back from, the provider's pages.

No browser: the web is scripted (``login_provider_web``) and the walk, the gate, the
provider's pages and the way back are the real ones. Each test is a scenario a review
reproduced; the rule each pins is in the module doc of ``login_provider_account``.
"""

from __future__ import annotations

import login_provider_web as w
from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_providers,
    login_trace,
)
from stealth_chrome_devtools_mcp.embedded import (
    login_provider_account as account,
)

GOOGLE = login_providers.PROVIDERS["google"]
CHOOSER = (
    f"{w.GOOGLE}/o/oauth2/auth?client_id=1"
    f"&redirect_uri=https%3A%2F%2F{w.SITE}%2Fauth%2Fcallback"
)
IDENTIFIER = f"{w.GOOGLE}/v3/signin/identifier"
CALLBACK = f"https://{w.SITE}/auth/callback"


def _chooser_page(rows):
    """The provider's account chooser: a control per account, and "Use another account"
    (controls with no address: the chooser draws them as ``div role=link``)."""
    controls = [
        w.link(f"Account {row['account']}", goes=row["goes"], index=at)
        for at, row in enumerate(rows)
    ]
    controls.append(w.link("Use another account", goes=IDENTIFIER, index=len(rows)))
    return {"links": controls, "provider": {"rows": rows}}


def _row(who):
    return {"account": who, "text": f"Account {who}", "goes": f"{CALLBACK}?as={who}"}


def _site(rows, **extra):
    pages = {
        w.HOME: w.signed_home,
        f"{w.HOME}auth/google": {"links": []},
        CHOOSER: _chooser_page(rows),
        IDENTIFIER: {"provider": {"identifier": True}},
        **{f"{CALLBACK}?as={row['account']}": {"signs_in": True} for row in rows},
        **extra,
    }
    redirects = {f"{w.HOME}auth/google": CHOOSER}
    redirects.update({f"{CALLBACK}?as={row['account']}": w.HOME for row in rows})
    return pages, redirects


async def _go(who=w.OWNER, **entry):
    token = login_trace.start("shop")
    try:
        answer = await account._go(
            w.tab(), w.entry(who, **entry), GOOGLE, "I-1", "shop"
        )
        return answer, login_trace.snapshot()
    finally:
        login_trace.end(token)


async def test_a_sign_in_link_that_lands_on_the_providers_chooser_is_not_read_or_pressed(
    monkeypatch,
):
    """The site's "Sign in" link (``/auth/google``) sends the tab straight to the
    provider's chooser. The walk is the SITE's: it never reads the controls of, or presses
    anything on, the provider's page (the chooser's rows ranked as sign-in links, and the
    walk pressed another account's row, then "Use another account"). Landing there means
    the button was pressed, and the one code that answers the provider's pages picks the
    entry's own account."""
    pages, redirects = _site([_row(w.OTHER), _row(w.OWNER)])
    web = w.install(monkeypatch, pages, redirects)

    answer, trace = await _go()

    assert web.clicks == [], "the walk pressed a control on a page of the provider"
    assert not [url for url in web.reads if url.startswith(w.GOOGLE)], (
        "the walk read the controls of a page of the provider"
    )
    assert web.pressed == [("an account row", w.OWNER)]
    assert answer[0] == "logged_in", answer
    assert w.OTHER not in str(trace), "another account's words reached the trace"
    assert "Use another account" not in str(trace)


async def test_a_chooser_that_lists_only_other_accounts_is_never_pressed_on(
    monkeypatch,
):
    pages, redirects = _site([_row(w.OTHER)])
    web = w.install(monkeypatch, pages, redirects)

    answer, trace = await _go()

    assert web.clicks == [] and web.pressed == []
    assert answer[0] == "needs_user"
    assert "none is the one this login names" in answer[1]
    assert w.OTHER not in str(trace) and w.OTHER not in answer[1]


def test_the_gate_of_a_provider_walk_never_admits_a_page_of_the_provider():
    from stealth_chrome_devtools_mcp.embedded import login_identity, vault_site

    scope = vault_site.DiscoveryHosts(w.SITE)
    base = lambda url: vault_site.host_in_site(  # noqa: E731  PERMANENT(a one-line stand-in for the walk's host gate)
        vault_site.https_host(url) or "", w.SITE
    )
    gate = login_identity.Gate(base, scope, GOOGLE)
    assert not gate(CHOOSER)
    assert gate.host is None
    assert gate(f"https://{w.SITE}/login")


# ------------------------------------------------ the way back: what counts as signed in

API = "https://api.shop.example"


def _button_home(web):
    """The site's home page: a "Continue with Google" button while signed out."""
    if web.signed:
        return w.signed_home(web)
    return {"links": [w.link("Continue with Google", goes=web.lands, index=0)]}


def _landing(monkeypatch, lands, **pages):
    """A site whose only sign-in is the button, and the press lands on ``lands`` (a page
    on a sub-domain of the site, where the provider never showed anything to answer)."""
    web_pages = {
        w.HOME: _button_home,
        lands: {"links": []},
        f"{API}/": {"links": [w.link("Docs", f"{API}/docs", index=0)]},
        **pages,
    }
    site = w.install(monkeypatch, web_pages)
    site.lands = lands
    monkeypatch.setattr(account, "THROUGH_S", 1.0)
    return site


async def test_a_landing_page_that_carries_an_oauth_error_is_the_provider_refusing(
    monkeypatch,
):
    """The press lands on ``https://api.shop.example/auth/google?error=access_denied``,
    whose root has one docs link and no "sign in": the answer was ``logged_in``. An OAuth
    error in the address is the provider refusing, and says so."""
    _landing(monkeypatch, lands=f"{API}/auth/google?error=access_denied")
    answer, _trace = await _go()
    assert answer[0] == "needs_user", answer
    assert login_cause.of(*answer) == "provider_refused"
    assert "access_denied" in answer[1]


async def test_a_landing_page_whose_root_shows_no_sign_in_is_no_session(monkeypatch):
    """Where the press landed is no judge: the home page the walk found signed out is
    asked again, and it still has a "Continue with Google" button and no sign-out."""
    site = _landing(monkeypatch, lands=f"{API}/welcome")
    answer, _trace = await _go()
    assert answer[0] == "needs_user", answer
    assert f"{API}/" not in site.visits, "the landing page's own root was judged"
    assert site.visits.count(w.HOME) >= 2, "the home page was not asked again"


# --------------------------------- the account: seen on a provider page, or not confirmed

CONSENT = f"{w.GOOGLE}/signin/oauth/consent?authuser=0"


def _consent_site(named, **entry_more):
    """A site whose button goes to the provider's consent screen (the provider showed no
    chooser: one account is signed in), naming the accounts in ``named``."""
    consent = {
        "links": [w.link("Continue", goes=f"{CALLBACK}?as=consent", index=0)],
        "provider": {"named": named},
    }
    return {
        w.HOME: _button_home,
        CONSENT: consent,
        f"{CALLBACK}?as=consent": {"signs_in": True},
    }, {f"{CALLBACK}?as=consent": w.HOME}


def _consenting(monkeypatch, named):
    pages, redirects = _consent_site(named)
    site = w.install(monkeypatch, pages, redirects)
    site.lands = CONSENT
    return site


async def test_consent_is_not_pressed_on_a_screen_that_shows_another_account(
    monkeypatch,
):
    """The profile is signed in only as ``other@``; the entry names ``owner@`` and allows
    consent. The consent screen names ``other@``: the button was pressed for it."""
    site = _consenting(monkeypatch, [w.OTHER])
    answer, _trace = await _go(allow_consent=True)
    assert site.presses() == [], "a consent button was pressed for another account"
    assert answer[0] == "needs_user", answer
    assert login_cause.of(*answer[:2]) == "provider_account_missing"
    assert w.OTHER not in answer[1], "another account's address was said"


async def test_consent_is_not_pressed_on_a_screen_that_names_no_account(monkeypatch):
    site = _consenting(monkeypatch, [])
    answer, _trace = await _go(allow_consent=True)
    assert site.presses() == [], (
        "a consent button was pressed on a screen with no account"
    )
    assert answer[0] == "needs_user", answer
    assert login_cause.of(*answer[:2]) == "provider_account_missing"


async def test_consent_is_pressed_on_the_screen_that_shows_the_entrys_account(
    monkeypatch,
):
    site = _consenting(monkeypatch, [w.OWNER.upper(), w.OTHER])
    answer, _trace = await _go(allow_consent=True)
    assert site.presses() == [("a consent button", "Continue")]
    assert answer[0] == "logged_in", answer
    assert answer[2] is True, "the account was seen on the consent screen"


async def test_a_login_that_saw_no_account_page_says_the_account_was_not_confirmed(
    monkeypatch,
):
    """The provider went straight through (one account, no chooser, no consent): the
    site now reads signed in, so the login is ``logged_in``, but no page ever named the
    account, and the answer says so instead of claiming the entry's account."""
    pages = {
        w.HOME: _button_home,
        f"{CALLBACK}?as=auto": {"signs_in": True},
    }
    site = w.install(monkeypatch, pages, {f"{CALLBACK}?as=auto": w.HOME})
    site.lands = f"{CALLBACK}?as=auto"
    answer, _trace = await _go()
    assert answer[0] == "logged_in", answer
    assert answer[2] is False
    assert "not confirmed" in answer[1]


async def test_a_picked_chooser_row_confirms_the_account(monkeypatch):
    pages, redirects = _site([_row(w.OTHER), _row(w.OWNER)])
    w.install(monkeypatch, pages, redirects)
    answer, _trace = await _go()
    assert answer[0] == "logged_in", answer
    assert answer[2] is True
    assert "not confirmed" not in answer[1]


async def test_a_page_that_names_only_other_accounts_ends_the_login(monkeypatch):
    other = f"{w.GOOGLE}/signin/v2/welcome"
    pages = {
        w.HOME: _button_home,
        other: {"provider": {"named": [w.OTHER, "third@example.test"]}},
    }
    site = w.install(monkeypatch, pages)
    site.lands = other
    answer, _trace = await _go()
    assert answer[0] == "needs_user", answer
    assert login_cause.of(*answer[:2]) == "provider_account_missing"
    assert "2 account" in answer[1]
    assert site.presses() == []
