"""A sealed login on an identifier-first page that gives the field no hint (Best Buy).

Real Chrome, loopback pages, fake credentials (``test_login_flow``'s harness). The first
page is the shape Best Buy Marketplace serves (Mirakl): ONE plain text field named
``username`` in a form with a "Next" button, no ``autocomplete`` and no password field.
Its answer is a second page with the password field. Before the fix the probe saw no
username there, so the login ended ``needs_user`` / ``no_form`` having typed nothing.
"""

from __future__ import annotations

import http.server
import secrets
import threading
import urllib.parse

import pytest

import test_login_flow as flow
from stealth_chrome_devtools_mcp.embedded import vault_store
from vault_helpers import unlocked_vault

pytestmark = flow.pytestmark
vault, _warmup = flow.vault, flow._warmup
RIGHT, USER, _entry, _run, _browser, _is_home = (
    flow.RIGHT,
    flow.USER,
    flow._entry,
    flow._run,
    flow._browser,
    flow._is_home,
)

IDENTIFIER_PAGE = """<html><head><title>Marketplace - Sign in</title></head><body>
<form action="/mirakl/authenticate" method="POST" id="loginForm" autocomplete="off">
<input type="hidden" name="_csrf" value="not-a-real-token">
<input type="text" id="username" name="username" required class="form-control"
  placeholder="Your login" value="">
<button type="submit" id="submitButton">Next</button></form></body></html>"""
PASSWORD_PAGE = """<html><body><form action="/mirakl/password" method="POST">
<input type="hidden" name="username" value="{user}">
<input type="password" name="password" autocomplete="current-password">
<button type="submit">Sign in</button></form></body></html>"""
#: The same first page, but the field is a postcode: a lone text field that says nothing
#: of an identifier is not a sign-in form, and nothing may be typed into it.
POSTCODE_PAGE = """<html><body><form action="/mirakl/authenticate" method="POST">
<input type="text" name="postcode" placeholder="Postal code">
<button type="submit">Find a store</button></form></body></html>"""
#: A footer box that draws before the sign-in form, which a script draws a moment later
#: (review finding M4). ``{box}`` is the box: the first says "Subscribe"; the second says nothing of
#: what it is for but an action and a "Go", so it is told apart only by the real form
#: arriving while the page is still settling.
EARLY_BOX_PAGE = """<html><body><form action="{action}" method="POST">
<input type="text" name="email" placeholder="Your email">
<button type="submit">{button}</button></form><div id="late"></div>
<script>setTimeout(function () {{ document.getElementById('late').innerHTML =
'<form action="/mirakl/password" method="POST">'
+ '<input type="text" name="username" autocomplete="username">'
+ '<input type="password" name="password" autocomplete="current-password">'
+ '<button type="submit">Sign in</button></form>'; }}, 1500);</script></body></html>"""


@pytest.fixture
def site():
    site = flow.Site()

    class Handler(flow._handler(site)):
        def do_GET(self):  # noqa: N802  stdlib override, PERMANENT(interface)
            path = self.path.split("?")[0]
            if path == "/mirakl/login":
                return self._send(200, IDENTIFIER_PAGE)
            if path == "/mirakl/postcode":
                return self._send(200, POSTCODE_PAGE)
            if path == "/mirakl/newsletter-first":
                return self._send(
                    200,
                    EARLY_BOX_PAGE.format(
                        action="/mirakl/newsletter", button="Subscribe"
                    ),
                )
            if path == "/mirakl/lead-first":
                return self._send(
                    200, EARLY_BOX_PAGE.format(action="/mirakl/lead", button="Go")
                )
            return super().do_GET()

        def do_POST(self):  # noqa: N802  stdlib override, PERMANENT(interface)
            if not self.path.startswith("/mirakl/"):
                return super().do_POST()
            length = int(self.headers.get("Content-Length", "0"))
            fields = dict(
                urllib.parse.parse_qsl(
                    self.rfile.read(length).decode(), keep_blank_values=True
                )
            )
            site.posts.append({"path": self.path, **fields})
            if self.path in ("/mirakl/newsletter", "/mirakl/lead"):
                return self._send(200, "<html><body>thanks</body></html>")
            if self.path == "/mirakl/authenticate":
                return self._send(
                    200, PASSWORD_PAGE.format(user=fields.get("username", ""))
                )
            if fields.get("username") == USER and fields.get("password") == RIGHT:
                sid = secrets.token_hex(8)
                site.sessions.add(sid)
                return self._send(
                    302,
                    "",
                    [("Set-Cookie", f"sid={sid}; Path=/"), ("Location", "/home")],
                )
            return self._send(200, IDENTIFIER_PAGE)

    site.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=site.server.serve_forever, daemon=True).start()
    yield site
    site.server.shutdown()
    site.server.server_close()


async def test_a_lone_username_field_with_no_hint_is_typed_and_the_password_follows(
    site, tmp_path
):
    unlocked_vault({"work": _entry(site, "/mirakl/login")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", (result, site.posts)
        assert await _is_home(iid, site)
    assert [p["path"] for p in site.posts] == [
        "/mirakl/authenticate",
        "/mirakl/password",
    ]
    assert site.posts[0]["username"] == USER
    assert site.posts[1]["password"] == RIGHT
    assert not vault_store.entry("work").get("frozen")


async def test_a_lone_field_that_is_not_an_identifier_gets_nothing_typed(
    site, tmp_path
):
    unlocked_vault({"work": _entry(site, "/mirakl/postcode")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "needs_user", result
        assert USER not in str(result) and RIGHT not in str(result)
    assert site.posts == []


async def test_a_page_with_an_input_but_no_readable_form_says_to_watch_not_to_move_the_url(
    site, tmp_path
):
    """The flow was already on the login URL and the page held an input a person could
    use: giving the login another URL (the old ``next``) is not what helps; watching
    what the page shows is."""
    unlocked_vault({"work": _entry(site, "/mirakl/postcode")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["cause"] == "no_form", result
    assert result["next"] == "`stealthy login try work --watch`", result
    assert "--login-url" not in result["detail"]
    assert result["detail"].count("next:") <= 1


async def test_an_empty_page_still_says_to_give_the_sign_in_address(site, tmp_path):
    unlocked_vault({"work": _entry(site, "/unknown")})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
    assert result["cause"] == "no_form", result
    assert result["next"] == "`stealthy login edit work --login-url https://...`"


@pytest.mark.parametrize("page", ["/mirakl/newsletter-first", "/mirakl/lead-first"])
async def test_a_box_that_draws_before_the_sign_in_form_never_gets_the_username(
    site, tmp_path, page
):
    """A footer newsletter, or any lone email box, that draws before a script-drawn
    sign-in form: the real form is used, and nothing is posted to the box."""
    unlocked_vault({"work": _entry(site, page)})
    async with _browser(tmp_path) as iid:
        result = await _run(iid)
        assert result["outcome"] == "logged_in", (result, site.posts)
        assert await _is_home(iid, site)
    assert [p["path"] for p in site.posts] == ["/mirakl/password"], site.posts
    assert site.posts[0]["username"] == USER
