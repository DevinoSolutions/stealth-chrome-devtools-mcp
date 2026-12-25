"""An identifier-first page: a lone username field is the form (2026-12-23, Best Buy).

Real Chrome on local pages, as ``test_login_form.py``. ``https://marketplace.bestbuy.ca/login``
(Mirakl) is ONE plain text field, ``<input type=text name=username id=username
required placeholder="Your login">``, in a ``<form action="/authenticate" method=POST
autocomplete=off>`` with a "Next" submit button, and no ``autocomplete`` hint on the
input: the probe read ``username: false`` (a text field counted only beside a password
field, or when it said ``autocomplete=username`` or was ``type=email``), so the login
never typed the username and never reached the password step.

The other half is just as pinned: a lone text field is NOT the form when it is a search
box (Newegg's partner home page has two, outside any form), outside a form, or says
nothing about being an identifier (a postcode, a first name).
"""

from __future__ import annotations

import contextlib
import http.server
import threading

import pytest

from e2e_helpers import (
    get_fn,
    integration_pytestmark,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import login_form
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime

pytestmark = integration_pytestmark()

#: What the real page serves (field attributes, wrapping form, hidden CSRF token and the
#: submit button), measured 2026-12-23; no secret and no script.
BESTBUY = """<form action="/authenticate" method="POST" id="loginForm"
  class="cssform form-horizontal" autocomplete="off">
  <input type="hidden" name="_csrf" value="not-a-real-token">
  <input type="text" id="username" name="username" required="true"
    class="form-control" placeholder="Your login" value="">
  <button type="submit" id="submitButton" class="btn btn-lg btn-primary">Next</button>
</form>"""

PAGES = {
    "/bestbuy": BESTBUY,
    # the same page with the field's hints moved to other places
    "/by-id": """<form action="/a" method=post><input type=text id=login_id>
      <button type=submit>Next</button></form>""",
    "/by-aria-label": """<form action="/a" method=post><input type=text
      aria-label="Email or user ID"><button type=submit>Continue</button></form>""",
    "/by-placeholder": """<form action="/a" method=post><input type=text
      placeholder="Your login"><button type=submit>Next</button></form>""",
    "/by-name-in-french": """<form action="/a" method=post><input type=text
      name=identifiant><button type=submit>Suivant</button></form>""",
    "/with-checkbox": """<form action="/a" method=post><input type=text name=username>
      <label><input type=checkbox name=remember> Remember me</label>
      <button type=submit>Next</button></form>""",
    # Newegg's partner home page (measured): two text boxes outside any form, a
    # checkbox, and a link to register; none is a sign-in form
    "/newegg-home": """<input type=text placeholder="Search">
      <input type=checkbox autocomplete=off>
      <input type=text maxlength=100 placeholder="Find Service" id=partner-search-input>
      <button type=button>GO</button>
      <a href="/register">CREATE A NEWEGG ACCOUNT</a>""",
    "/not-in-a-form": """<input type=text name=username id=u><button>Next</button>""",
    "/search-form": """<form action="/s"><input type=text name=q placeholder="Search">
      <button type=submit>Go</button></form>""",
    "/search-type": """<form action="/s"><input type=search name=username>
      <button type=submit>Go</button></form>""",
    "/search-landmark": """<form action="/s" role=search><input type=text name=email>
      <button type=submit>Go</button></form>""",
    "/search-by-email": """<form action="/s"><input type=text
      placeholder="Search by email"><button type=submit>Go</button></form>""",
    "/postcode": """<form action="/a"><input type=text name=postcode
      placeholder="Postal code"><button type=submit>Find a store</button></form>""",
    "/first-name": """<form action="/a"><input type=text name=firstname
      placeholder="First name"><button type=submit>Subscribe</button></form>""",
    "/two-text-fields": """<form action="/a"><input type=text name=username>
      <input type=text name=lastname><button type=submit>Next</button></form>""",
    "/no-submit": """<form action="/a"><input type=text name=username></form>""",
    "/hidden-lone": """<form action="/a"><input type=text name=username
      style="display:none"><button type=submit>Next</button></form>""",
    "/decoy-beside": """<form action="/a"><input type=text name=username id=real>
      <button type=submit>Next</button></form>
      <div style="position:absolute;left:-9999px"><form action="/b">
      <input type=text name=user_name><button type=submit>x</button></form></div>""",
    # a lone field the page does hint: a hint is not "only an identifier-first guess"
    "/hinted": """<form action="/a"><input type=text name=whatever autocomplete=username>
      <button type=submit>Next</button></form>""",
    "/typed-email": """<form action="/a"><input type=email name=whatever>
      <button type=submit>Next</button></form>""",
    # a newsletter box, a sign-up box and a password-reset box (review finding M4): a lone text field
    # that says "email", in a form that says it is NOT a sign-in (submit words, the
    # form's action, the field's own words), in the languages login_join reads
    "/newsletter": """<form><input type=text name=email>
      <button>Subscribe</button></form>""",
    "/newsletter-action": """<form action="/newsletter/subscribe" method=post>
      <input type=text name=email><button type=submit>Go</button></form>""",
    "/newsletter-field": """<form action="/a"><input type=text name=email
      placeholder="Your email for our newsletter"><button type=submit>Go</button></form>""",
    "/signup-value": """<form action="/a"><input type=text name=email>
      <input type=submit value="Sign up"></form>""",
    "/register-aria": """<form action="/a"><input type=text name=email>
      <button type=submit aria-label="Register">&rarr;</button></form>""",
    "/register-es": """<form action="/a"><input type=text name=email>
      <button type=submit>Registrarse</button></form>""",
    "/join-path": """<form action="/join" method=post><input type=text name=email>
      <button type=submit>Next</button></form>""",
    "/forgot-action": """<form action="/account/forgot-password" method=post>
      <input type=text name=email><button type=submit>Next</button></form>""",
    "/reset-button": """<form action="/a"><input type=text name=email>
      <button type=submit>Reset my password</button></form>""",
    "/recover-button": """<form action="/a"><input type=text name=username>
      <button type=submit>Recover account</button></form>""",
    "/forgot-fr": """<form action="/a"><input type=text name=identifiant>
      <button type=submit>Mot de passe oubli&eacute;</button></form>""",
    "/forgot-es": """<form action="/a"><input type=text name=correo>
      <button type=submit>Olvid&eacute; mi contrase&ntilde;a</button></form>""",
    # a ``type=email`` box is a username only when the page can send it: an email box
    # outside any form, or in a form that is a newsletter or sign-up, is neither (2026-12-24)
    "/stray-email": """<h1>Home</h1><input type=email name=email
      placeholder="Enter your email"><a href="/register">CREATE A NEWEGG ACCOUNT</a>""",
    # a stray email box with a button that is not a sign-in step (no step word), or
    # whose nearest button is past another text field, is not a form
    "/stray-email-button": """<input type=email placeholder="Your email">
      <button type=button>Go</button>""",
    "/stray-email-far-button": """<div><input type=email placeholder="Your email"></div>
      <div><input type=text name=q><button type=button>Continue</button></div>""",
    "/stray-email-subscribe": """<div><input type=email placeholder="Your email">
      <button type=button>Subscribe</button></div>""",
    "/stray-email-signup-only": """<div><input type=email placeholder="Your email">
      <button type=button>Sign up</button></div>""",
    "/stray-email-reset": """<div><input type=email placeholder="Your email">
      <button type=button>Reset password</button></div>""",
    "/stray-email-continue-subscribe": """<div><input type=email placeholder="Your email">
      <button type=button>Subscribe</button><button type=button>Continue</button></div>""",
    # a lost-the-way word is not rescued by a sign-in word around it
    "/reset-with-login-word": """<form action="/a"><input type=email name=email
      placeholder="Email or login"><button type=submit>Reset my password</button></form>""",
    "/stray-email-hidden-twins": """<input type=email name=email>
      <input type=text name=h1 style="display:none">
      <input type=text name=h2 style="visibility:hidden">""",
    "/newsletter-typed-email": """<form action="/a"><input type=email name=email>
      <button type=submit>Subscribe</button></form>""",
    "/newsletter-typed-action": """<form action="/newsletter" method=post>
      <input type=email name=email><button type=submit>Go</button></form>""",
    "/signup-typed-email-es": """<form action="/a"><input type=email name=email>
      <button type=submit>Registrarse</button></form>""",
    "/signup-typed-email-fr": """<form action="/a"><input type=email name=courriel>
      <button type=submit>S'inscrire</button></form>""",
    "/signup-typed-email-de": """<form action="/a"><input type=email name=email>
      <button type=submit>Jetzt registrieren</button></form>""",
    "/join-typed-path": """<form action="/join" method=post><input type=email
      name=email><button type=submit>Next</button></form>""",
    "/hinted-outside-form": """<input type=email name=email autocomplete=username>""",
    # an email-first sign-in page that also says it can make an account (2026-12-25)
    "/login-or-sign-up": """<form action="/a"><input type=email name=email>
      <button type=submit>Log in or sign up</button></form>""",
    "/sign-in-or-create": """<form action="/a"><input type=email name=email>
      <button type=submit>Sign in or create account</button></form>""",
    "/continue-beside-sign-up": """<form action="/a"><input type=email name=email>
      <button type=submit>Continue</button><button type=submit>Sign up</button></form>""",
    "/login-or-sign-up-fr": """<form action="/a"><input type=email name=courriel>
      <button type=submit>Se connecter ou s'inscrire</button></form>""",
    # the QUERY of the action names where to go back to, not what the form is for
    "/action-query-register": """<form action="/signin?return_to=/register" method=post>
      <input type=email name=email><button type=submit>Next</button></form>""",
    "/action-fragment-register": """<form action="/signin#register" method=post>
      <input type=email name=email><button type=submit>Next</button></form>""",
    # no <form> at all: a script sends it (single-page sign-in pages)
    "/formless-continue": """<div><input type=email name=email placeholder="Email">
      <button type=button>Continue</button></div>""",
    "/formless-sign-in": """<div><label>Email <input type=email name=email></label>
      <button type=button>Sign in</button></div>""",
    "/formless-next-username": """<div><input type=text autocomplete=email name=u>
      <button type=button>Next</button></div>""",
    "/formless-role-button": """<div><input type=email name=email>
      <div role=button tabindex=0>Log in</div></div>""",
    "/formless-suivant": """<div><input type=email name=courriel>
      <button type=button>Suivant</button></div>""",
    "/formless-weiter": """<div><input type=email name=email>
      <button type=button>Weiter</button></div>""",
    "/formless-continuar": """<div><input type=email name=email>
      <button type=button>Continuar</button></div>""",
    "/formless-log-in-or-sign-up": """<div><input type=email name=email>
      <button type=button>Log in or sign up</button></div>""",
    # a form that already has a password field: the old rule, unchanged
    "/with-password": """<form action="/a"><input type=text id=u name=whatever>
      <input type=password id=p><button type=submit>Sign in</button></form>""",
}


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture(scope="module")
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGES.get(self.path.split("?")[0])
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@contextlib.asynccontextmanager
async def _tab_on(site, path, tmp_path):
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    spawned = await spawn(
        headless=True,
        user_data_dir=str(tmp_path / "login-form"),
        **sandbox_kwargs(),
    )
    iid = spawned["instance_id"]
    try:
        await get_fn("navigate")(instance_id=iid, url=f"{site}{path}")
        tab = await runtime.browser_manager.get_tab(iid)
        assert tab is not None
        yield tab
    finally:
        await close(instance_id=iid)


@pytest.mark.parametrize(
    "path",
    [
        "/bestbuy",
        "/by-id",
        "/by-aria-label",
        "/by-placeholder",
        "/by-name-in-french",
        "/with-checkbox",
        "/decoy-beside",
    ],
)
async def test_a_lone_identifier_field_in_a_form_is_the_username(site, tmp_path, path):
    async with _tab_on(site, path, tmp_path) as tab:
        state = await login_form.probe(tab)
        found = await login_form.find_field(tab, "username")
    assert state["username"] is True
    assert state["password"] is False
    assert found is not None


async def test_bestbuys_field_is_the_one_found_and_it_is_not_called_hinted(
    site, tmp_path
):
    """The page does not say ``autocomplete=username``, so the walk still takes it only
    as a last resort (``login_discover._kind``: ``weak``), as a text field alone ever was."""
    async with _tab_on(site, "/bestbuy", tmp_path) as tab:
        state = await login_form.probe(tab)
        element, _frame = await login_form.find_field(tab, "username")
        assert await element.apply("(e) => e.id") == "username"
    assert state["username_hinted"] is False


@pytest.mark.parametrize(
    "path",
    [
        "/newsletter",
        "/newsletter-action",
        "/newsletter-field",
        "/signup-value",
        "/register-aria",
        "/register-es",
        "/join-path",
        "/forgot-action",
        "/reset-button",
        "/recover-button",
        "/forgot-fr",
        "/forgot-es",
        "/newegg-home",
        "/not-in-a-form",
        "/search-form",
        "/search-type",
        "/search-landmark",
        "/search-by-email",
        "/postcode",
        "/first-name",
        "/two-text-fields",
        "/no-submit",
        "/hidden-lone",
    ],
)
async def test_a_lone_text_field_that_is_not_an_identifier_form_is_not_the_form(
    site, tmp_path, path
):
    async with _tab_on(site, path, tmp_path) as tab:
        state = await login_form.probe(tab)
        found = await login_form.find_field(tab, "username")
    assert state["username"] is False
    assert found is None


@pytest.mark.parametrize(
    "path",
    [
        "/stray-email",
        "/stray-email-button",
        "/stray-email-far-button",
        "/stray-email-subscribe",
        "/stray-email-signup-only",
        "/stray-email-reset",
        "/stray-email-continue-subscribe",
        "/reset-with-login-word",
        "/stray-email-hidden-twins",
        "/newsletter-typed-email",
        "/newsletter-typed-action",
        "/signup-typed-email-es",
        "/signup-typed-email-fr",
        "/signup-typed-email-de",
        "/join-typed-path",
    ],
)
async def test_an_email_box_the_page_cannot_send_as_a_sign_in_is_not_the_form(
    site, tmp_path, path
):
    """``type=email`` names an email address, not a sign-in: with no password field on
    the page, it is the username only inside a form with a submit control that is not a
    newsletter, sign-up or reset (2026-12-24, the bed's ``newegg_*`` shapes)."""
    async with _tab_on(site, path, tmp_path) as tab:
        state = await login_form.probe(tab)
        found = await login_form.find_field(tab, "username")
    assert state["username"] is False
    assert state["username_strong"] is False
    assert found is None


@pytest.mark.parametrize(
    "path",
    [
        "/login-or-sign-up",
        "/sign-in-or-create",
        "/continue-beside-sign-up",
        "/login-or-sign-up-fr",
        "/action-query-register",
        "/action-fragment-register",
        "/formless-continue",
        "/formless-sign-in",
        "/formless-next-username",
        "/formless-role-button",
        "/formless-suivant",
        "/formless-weiter",
        "/formless-continuar",
        "/formless-log-in-or-sign-up",
    ],
)
async def test_an_email_first_sign_in_page_is_the_form_however_it_is_built(
    site, tmp_path, path
):
    """The three shapes a sign-in page has that an email box alone cannot tell from a
    newsletter box (2026-12-25): a button that says it signs in OR joins ("Log in or sign
    up"), an action whose QUERY names a register page, and no ``<form>`` at all (a script
    sends it) with a button that says sign in, log in, continue or next."""
    async with _tab_on(site, path, tmp_path) as tab:
        state = await login_form.probe(tab)
        found = await login_form.find_field(tab, "username")
    assert state["username"] is True
    assert state["username_strong"] is True
    assert found is not None


async def test_an_email_box_that_says_it_is_the_username_is_one_wherever_it_is(
    site, tmp_path
):
    async with _tab_on(site, "/hinted-outside-form", tmp_path) as tab:
        state = await login_form.probe(tab)
    assert state["username"] is True
    assert state["username_strong"] is True


async def test_the_decoy_beside_the_real_field_is_not_the_one_typed_into(
    site, tmp_path
):
    async with _tab_on(site, "/decoy-beside", tmp_path) as tab:
        element, _frame = await login_form.find_field(tab, "username")
        assert await element.apply("(e) => e.id") == "real"


async def test_a_form_with_a_password_field_is_read_as_it_always_was(site, tmp_path):
    async with _tab_on(site, "/with-password", tmp_path) as tab:
        state = await login_form.probe(tab)
        element, _frame = await login_form.find_field(tab, "username")
        assert await element.apply("(e) => e.id") == "u"
    assert state["username"] is True
    assert state["password"] is True


async def test_only_a_field_that_nothing_but_its_words_calls_a_username_is_weak(
    site, tmp_path
):
    """The page gives no hint (no ``autocomplete``, no ``type=email``, no password field
    after it): ``username_strong`` is false, so a caller that may still see the real
    form draw can wait for the page to settle before taking it."""
    async with _tab_on(site, "/bestbuy", tmp_path) as tab:
        state = await login_form.probe(tab)
    assert state["username"] is True
    assert state["username_strong"] is False


@pytest.mark.parametrize("path", ["/hinted", "/typed-email", "/with-password"])
async def test_a_hinted_username_or_one_before_a_password_is_strong(
    site, tmp_path, path
):
    async with _tab_on(site, path, tmp_path) as tab:
        state = await login_form.probe(tab)
    assert state["username"] is True
    assert state["username_strong"] is True
