"""Login form detection in a real Chrome, on local pages (T-19366)."""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import json
import threading

import pytest

from e2e_helpers import (
    get_fn,
    integration_pytestmark,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import (
    login_discover,
    login_flow,
    login_form,
    login_form_action,
    login_pin,
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import LOOPBACK_ENV

pytestmark = integration_pytestmark()

#: The real, email-first form, and the inputs of the traps (ids as the vendor names them).
TRAP_REAL = """<form><input id=real type=email name=signEmail
  autocomplete="username webauthn"><button id=signInSubmit>SIGN IN</button></form>"""
TRAPS = """<input id=_bcn_username type=text name=username autocomplete=off>
<input id=_bcn_password type=password name=password autocomplete=off>
<input id=_bcn_email type=email name=email autocomplete=off>"""

PAGES = {
    "/one-step": """<form>
      <input id=u type=text autocomplete=username>
      <input id=p type=password autocomplete=current-password>
    </form>""",
    "/username-only": """<form><input id=u type=email></form>""",
    "/plain-text-then-password": """<form>
      <input id=other type=text><input id=u type=text><input id=p type=password>
    </form>""",
    "/decoy": """<form>
      <input id=u type=text autocomplete=username>
      <input id=hidden1 type=password style="display:none">
      <input id=hidden2 type=password style="visibility:hidden">
      <input id=hidden3 type=password style="width:0;height:0;padding:0;border:0">
      <input id=hidden4 type=password disabled>
      <div style="display:none"><input id=hidden5 type=password></div>
    </form>""",
    "/decoy-then-real": """<form>
      <input id=hidden type=password style="display:none">
      <input id=u type=text autocomplete=username>
      <input id=real type=password>
    </form>""",
    "/action-other": """<form action="https://evil.example/collect" method=post>
      <input id=u type=text autocomplete=username>
      <input id=p type=password></form>""",
    "/action-relative": """<form action="/sub/login" method=post>
      <input id=u type=text autocomplete=username><input id=p type=password></form>""",
    "/action-button": """<form action="/sub/login" method=post>
      <input id=u type=text autocomplete=username><input id=p type=password>
      <button formaction="https://evil.example/steal">go</button></form>""",
    "/action-none": """<input id=u type=text autocomplete=username>
      <input id=p type=password>""",
    "/frame": """<h1>host</h1><iframe src="/one-step" width=400 height=200></iframe>""",
    # react-modal: the app root is aria-hidden while a consent dialog is open over it
    "/under-dialog": """<div id=app aria-hidden=true><form>
      <input id=u type=email autocomplete=username>
      <input id=p type=password autocomplete=current-password></form></div>
      <div role=dialog aria-modal=true style="position:fixed;inset:0;background:#fff">
      <button>Accept all</button></div>""",
    # the same form, aria-hidden by a page with NO dialog open: stays what it was
    "/aria-hidden-no-dialog": """<div aria-hidden=true><form>
      <input id=u type=email><input id=p type=password></form></div>""",
    "/frame-elsewhere": """<h1>host</h1>
      <iframe src="@@OTHER@@/one-step" width=400 height=200></iframe>""",
    "/otp": """<form><input id=code type=text autocomplete=one-time-code></form>""",
    "/otp-numeric": """<form><input id=code type=text inputmode=numeric maxlength=6></form>""",
    "/numeric-long": """<form><input id=n type=text inputmode=numeric maxlength=20></form>""",
    "/empty": """<p>nothing here</p>""",
    "/filled": """<form>
      <input id=u type=text autocomplete=username>
      <input id=p type=password value="not-a-real-secret-0000">
    </form>
    <iframe src="/filled-inner" width=300 height=100></iframe>""",
    "/filled-inner": """<input id=q type=password value="not-a-real-secret-1111">""",
    "/home": """<a href="/cart">Cart</a> <a href="/signin?next=/">Hello,
      sign in</a> <button>Sign up</button> <button id=b>Log in</button>
      <span style="display:none"><a href="/hidden-login">Sign in</a></span>
      <a id=acct href="/x" aria-label="My account"
         style="display:inline-block;width:10px;height:10px"></a>
      <a href="javascript:void(0)">Sign out</a>""",
    "/start-anchor": """<a href="/signin">Sign in</a>""",
    "/start-button": """<button onclick="location.href='/signin'">Log in</button>""",
    "/start-evil": """<a href="https://evil.example/login">Sign in</a>""",
    "/signin": """<form><input type=text autocomplete=username>
      <input type=password></form>""",
    "/newsletter": """<form><input id=n type=email name=email></form>
      <a href="/signin">Sign in</a>""",
    "/signup": """<form>
      <input type=email autocomplete=username>
      <input id=a type=password autocomplete=new-password>
      <input id=b type=password autocomplete=new-password></form>
      <a href="/signin">Sign in</a>""",
    "/signup-confirm": """<form><input type=text>
      <input type=password><input type=password></form>""",
    "/postcode": """<form><input id=z type=text inputmode=numeric maxlength=5></form>
      <a href="/signin">Log in</a>""",
    "/svg-links": """<svg width=300 height=60>
      <a href="https://evil.example/login" aria-label="Sign in"><rect id=e
         x=0 y=0 width=100 height=40></rect></a>
      <a href="/signin" aria-label="Log in"><rect id=g
         x=120 y=0 width=100 height=40></rect></a></svg>""",
    "/hostile-links": """<script>
      Element.prototype.getAttribute = () => 'Sign out';
      Object.defineProperty(HTMLElement.prototype, 'innerText',
          {get() { return 'Sign out'; }});
    </script><a href="/signin">Sign in</a>""",
    # Bot-trap inputs a fraud vendor plants (T-22231, the seller-portal sign-in): the
    # REAL form is email-first, and the traps sit beside it where a person never sees
    # them. None may be read as a field, whatever hides it.
    "/trap-offscreen": TRAP_REAL
    + """<div style="position:absolute;left:-9999px;top:-9999px">"""
    + TRAPS
    + "</div>",
    "/trap-opacity": TRAP_REAL
    + """<div style="opacity:0;position:absolute;left:10px;top:200px">"""
    + TRAPS
    + "</div>",
    "/trap-clip": TRAP_REAL
    + """<div style="position:absolute;clip:rect(0,0,0,0);width:1px;height:1px;
      overflow:hidden">"""
    + TRAPS
    + "</div>",
    "/trap-one-pixel": TRAP_REAL
    + """<div style="position:absolute;left:10px;top:200px">"""
    + TRAPS.replace(
        "<input ", "<input style='width:1px;height:1px;padding:0;border:0' "
    )
    + "</div>",
    "/trap-zero-wrapper": TRAP_REAL
    + """<div style="position:absolute;left:10px;top:200px;width:0;height:0;
      overflow:hidden">"""
    + TRAPS
    + "</div>",
    "/trap-aria-hidden": TRAP_REAL
    + """<div aria-hidden="true" style="position:absolute;left:10px;top:200px">"""
    + TRAPS
    + "</div>",
    "/trap-tabindex": TRAP_REAL
    + """<div style="position:absolute;left:10px;top:200px">"""
    + TRAPS.replace("<input ", "<input tabindex=-1 ")
    + "</div>",
    "/trap-covered": TRAP_REAL
    + """<div style="position:absolute;left:10px;top:200px">"""
    + TRAPS
    + """</div>
      <div style="position:fixed;left:0;top:150px;width:100%;height:300px;
      background:white"></div>""",
    # a trap that comes BEFORE the real password in the document
    "/trap-before-real-password": """<div style="position:absolute;left:-9999px">
      <input id=_bcn_username type=text name=username autocomplete=off>
      <input id=_bcn_password type=password name=password autocomplete=off></div>
      <form><input id=real_user type=email autocomplete="username webauthn">
      <input id=real_pw type=password autocomplete=current-password>
      <button type=submit>SIGN IN</button></form>""",
    # both usable: the one the page calls the current password, with a visible submit
    "/two-passwords-real-has-the-form-button": """<form>
      <input id=other_pw type=password name=password autocomplete=off></form>
      <form><input id=real_user type=email autocomplete=username>
      <input id=real_pw type=password autocomplete=current-password>
      <button type=submit>SIGN IN</button></form>""",
    # a decoy FAR to the right under a root that clips: nothing there can be scrolled to
    "/trap-far-right": """<style>body{overflow-x:hidden}</style>"""
    + TRAP_REAL
    + """<div style="position:absolute;left:5000px;top:10px">"""
    + TRAPS
    + "</div>",
    "/trap-far-below": TRAP_REAL
    + """<div style="position:absolute;left:10px;top:90000px">"""
    + TRAPS
    + "</div>",
    # N10: html scrolls, so body{overflow:hidden} clips only body (which grows with its
    # content): a field below the fold is one a person scrolls to, not a decoy.
    "/below-the-fold-html-scrolls": """<style>html{overflow:auto}
      body{overflow:hidden}</style><div style="height:2500px"></div>
      <form><input id=u type=email autocomplete=username>
      <input id=pw type=password autocomplete=current-password></form>""",
    # a decoy password in the document BEFORE the real one, far right under a clipping root
    "/trap-far-right-before-real-password": """<style>body{overflow-x:hidden}</style>
      <div style="position:absolute;left:5000px"><input id=_bcn_password type=password
      autocomplete=current-password></div>
      <form><input id=real_user type=email autocomplete=username>
      <input id=real_pw type=password autocomplete=current-password>
      <button type=submit>SIGN IN</button></form>""",
    # a field named like the members of its form that the search for a usable input
    # reads off every ancestor: ``form.parentElement`` was that field, and the walk up
    # from a field of the form never reached the top (T-24770)
    "/form-parent-element-shadowed": """<form><input name=parentElement>
      <input id=u type=email autocomplete=username>
      <input id=pw type=password autocomplete=current-password></form>""",
    "/form-members-shadowed": """<form>
      <input name=parentElement><input name=getAttribute><input name=inert>
      <input name=getBoundingClientRect>
      <input id=u type=email autocomplete=username>
      <input id=pw type=password autocomplete=current-password></form>""",
    # an alert that is a FORM, with fields named like the members the script reads off
    # it (T-24770): the read threw and the whole probe said "nothing here"
    "/alert-form-members-shadowed": """<form role=alert>Wrong password<input
      name=getClientRects><input name=getAttribute><input name=getBoundingClientRect>
      <input name=innerText><input name=contains></form>
      <form><input id=u type=email autocomplete=username>
      <input id=pw type=password autocomplete=current-password></form>""",
    "/opacity-link": """<a id=ghost href="/signin" style="opacity:0">Sign in</a>
      <a id=seen href="/other">Cart</a>""",
    "/hostile": """<script>
      HTMLInputElement.prototype.getClientRects = () => [];
      window.getComputedStyle = () => ({display: 'none', visibility: 'hidden'});
    </script>
    <form><input id=p type=password></form>""",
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
            if body is not None:  # a second host: this server again, by another name
                other = f"http://localhost:{self.server.server_port}"
                body = body.replace("@@OTHER@@", other)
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


async def _read(element, expression):
    return await element.apply(expression)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/one-step", {"username": True, "password": True, "otp": False}),
        ("/username-only", {"username": True, "password": False, "otp": False}),
        (
            "/plain-text-then-password",
            {"username": True, "password": True, "otp": False},
        ),
        ("/decoy", {"username": True, "password": False, "otp": False}),
        ("/frame", {"username": True, "password": True, "otp": False}),
        ("/otp", {"username": False, "password": False, "otp": True}),
        ("/otp-numeric", {"username": False, "password": False, "otp": True}),
        ("/numeric-long", {"username": False, "password": False, "otp": False}),
        ("/empty", {"username": False, "password": False, "otp": False}),
        ("/hostile", {"username": False, "password": True, "otp": False}),
    ],
)
async def test_probe_reads_the_form(site, tmp_path, path, expected):
    async with _tab_on(site, path, tmp_path) as tab:
        answer = await login_form.probe(tab)
    assert {k: answer[k] for k in expected} == expected
    assert answer["password_has_value"] is False


async def test_a_form_in_a_frame_on_another_host_is_not_counted_when_asked_to(
    site, tmp_path
):
    """L2: "the login form came back" must not come from a third party's frame."""
    async with _tab_on(site, "/frame-elsewhere", tmp_path) as tab:
        everything = await login_form.probe(tab)
        mine = await login_form.probe(tab, allowed=lambda url: "127.0.0.1" in url)
        anyone = await login_form.probe(tab, allowed=lambda _url: True)
    assert everything["password"] is True
    assert mine["password"] is False
    assert anyone["password"] is True


async def test_a_form_under_an_open_dialog_is_reported_as_such_and_still_not_typed(
    site, tmp_path
):
    """L3, measured on live EU pages (booking.com's search box is aria-hidden under
    its open dialog; zalando's inactive panels are aria-hidden with none): an input
    hidden by a dialog reads ``under-dialog`` in the survey, and is still unusable."""
    async with _tab_on(site, "/under-dialog", tmp_path) as tab:
        (frame,) = [one for one in await login_form.survey(tab) if one.top]
        state = await login_form.probe(tab)
    assert frame.answer["hidden"] == {"under-dialog": 2}, frame.answer
    assert frame.answer["usable"] == {}
    assert state["username"] is False
    assert state["password"] is False
    async with _tab_on(site, "/aria-hidden-no-dialog", tmp_path) as tab:
        (frame,) = [one for one in await login_form.survey(tab) if one.top]
    assert frame.answer["hidden"] == {"aria-hidden": 2}, frame.answer


async def test_a_hidden_decoy_password_field_is_ignored(site, tmp_path):
    async with _tab_on(site, "/decoy-then-real", tmp_path) as tab:
        found = await login_form.find_field(tab, "password")
        assert found is not None
        element, _frame = found
        assert await _read(element, "(e) => e.id") == "real"


async def test_find_field_returns_username_and_password_of_a_one_step_form(
    site, tmp_path
):
    async with _tab_on(site, "/one-step", tmp_path) as tab:
        user, _ = await login_form.find_field(tab, "username")
        password, _ = await login_form.find_field(tab, "password")
        assert await _read(user, "(e) => e.id") == "u"
        assert await _read(password, "(e) => e.id") == "p"


async def test_the_text_input_before_the_password_field_is_the_username(site, tmp_path):
    async with _tab_on(site, "/plain-text-then-password", tmp_path) as tab:
        user, _ = await login_form.find_field(tab, "username")
        assert await _read(user, "(e) => e.id") == "u"


async def test_find_field_looks_in_a_child_frame(site, tmp_path):
    async with _tab_on(site, "/frame", tmp_path) as tab:
        found = await login_form.find_field(tab, "password")
        assert found is not None
        element, frame_id = found
        assert await _read(element, "(e) => e.id") == "p"
        top = (await tab.send(login_form.cdp.page.get_frame_tree())).frame.id_
        assert frame_id != str(top)


async def test_find_field_is_none_when_the_form_is_absent(site, tmp_path):
    async with _tab_on(site, "/username-only", tmp_path) as tab:
        assert await login_form.find_field(tab, "password") is None
    async with _tab_on(site, "/empty", tmp_path) as tab:
        assert await login_form.find_field(tab, "username") is None


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/action-other", "https://evil.example/collect"),
        ("/action-relative", "/sub/login"),
        ("/action-button", "https://evil.example/steal"),
        ("/one-step", "/one-step"),
        ("/action-none", None),
    ],
)
async def test_form_action_is_where_the_form_submits_resolved(
    site, tmp_path, path, expected
):
    async with _tab_on(site, path, tmp_path) as tab:
        for kind in ("username", "password"):
            found = await login_form.find_field(tab, kind)
            assert found is not None
            action = await login_form_action.form_action(found[0])
            assert action == (None if expected is None else _resolve(site, expected))


def _resolve(site, expected):
    return expected if "://" in expected else f"{site}{expected}"


async def test_find_field_refuses_an_unknown_kind(site, tmp_path):
    async with _tab_on(site, "/one-step", tmp_path) as tab:
        with pytest.raises(ValueError):
            await login_form.find_field(tab, "pin")


async def test_probe_sees_a_typed_value_and_clear_passwords_empties_it(site, tmp_path):
    async with _tab_on(site, "/filled", tmp_path) as tab:
        assert (await login_form.probe(tab))["password_has_value"] is True
        await login_form.clear_passwords(tab)
        assert (await login_form.probe(tab))["password_has_value"] is False
        # the one in the child frame is empty too
        for frame in await login_form._frame_ids(tab, everything=True):
            result = await login_form._evaluate(
                tab,
                frame,
                "Array.from(document.querySelectorAll('input[type=password]'))"
                ".every((e) => e.value === '')",
                by_value=True,
            )
            assert result.value is True


async def test_the_page_cannot_hide_a_field_by_overriding_its_natives(site, tmp_path):
    """``/hostile`` redefines ``getClientRects`` and ``getComputedStyle`` in the
    page's world; the probe runs in an isolated world and still sees the field."""
    async with _tab_on(site, "/hostile", tmp_path) as tab:
        answer = await login_form.probe(tab)
    assert answer["password"] is True


async def test_link_records_reads_the_visible_controls_with_resolved_targets(
    site, tmp_path
):
    async with _tab_on(site, "/home", tmp_path) as tab:
        records = await login_form.link_records(tab)
    assert [(r["text"], r["label"], r["href"]) for r in records] == [
        ("Cart", "", f"{site}/cart"),
        ("Hello, sign in", "", f"{site}/signin?next=/"),
        ("Sign up", "", None),
        ("Log in", "", None),
        ("", "My account", f"{site}/x"),
        ("Sign out", "", "javascript:void(0)"),
    ]  # the display:none link is not there


async def test_the_likeliest_sign_in_control_of_a_real_page_is_ranked_first(
    site, tmp_path
):
    async with _tab_on(site, "/home", tmp_path) as tab:
        ranked = login_form.rank_links(
            await login_form.link_records(tab), lambda href: href.startswith(site)
        )
    assert [r["text"] or r["label"] for r in ranked] == [
        "Hello, sign in",
        "Log in",
        "My account",
    ]  # not "Sign up", "Sign out" or "Cart"


async def test_link_element_returns_the_control_a_record_described(site, tmp_path):
    async with _tab_on(site, "/home", tmp_path) as tab:
        records = await login_form.link_records(tab)
        button = next(r for r in records if r["text"] == "Log in")
        element = await login_form.link_element(tab, button)
        assert element is not None
        assert await _read(element, "(e) => e.id") == "b"
        # the page changed under the record: the same index, other text
        assert await login_form.link_element(tab, {**button, "text": "Other"}) is None


async def test_a_page_cannot_change_what_a_link_says_by_overriding_its_natives(
    site, tmp_path
):
    async with _tab_on(site, "/hostile-links", tmp_path) as tab:
        records = await login_form.link_records(tab)
    assert [r["text"] for r in records] == ["Sign in"]


@pytest.fixture
def loopback(monkeypatch):
    """Let the walk treat the local server as a site: the vault's loopback test variable
    admits ``http://127.0.0.1`` to the host gate, and each page gets a second to show a
    form or a link."""
    monkeypatch.setenv(LOOPBACK_ENV, "1")
    get_settings.cache_clear()
    monkeypatch.setattr(login_discover, "WAIT_S", 1.0)
    yield
    get_settings.cache_clear()


async def _walk(tab, site, path):
    """The walk of ``login_discover`` from ``path`` of the local server, over the real
    tab, with the gate of a site-only login on ``127.0.0.1``."""
    hosts = vault_site.default_hosts("127.0.0.1")
    return await login_discover.discover(
        login_flow.ops(tab, hosts),
        f"{site}{path}",
        login_discover.trusted_hosts("127.0.0.1"),
        20.0,
    )


@pytest.mark.parametrize("start", ["/start-anchor", "/start-button"])
async def test_discovery_walks_from_the_home_page_to_the_form(
    site, tmp_path, loopback, start
):
    """A link is navigated to; a button is pressed. Both end on the sign-in form."""
    async with _tab_on(site, "/empty", tmp_path) as tab:
        found = await _walk(tab, site, start)
    assert isinstance(found, login_discover.Found), found
    assert found.url == found.form_url == f"{site}/signin"
    assert found.state["password"] is True
    assert found.state["username_hinted"] is True


async def test_discovery_does_not_follow_a_link_to_another_site(
    site, tmp_path, loopback
):
    async with _tab_on(site, "/empty", tmp_path) as tab:
        found = await _walk(tab, site, "/start-evil")
        assert found == "no sign-in form, link or button was found"
        assert (await login_flow._main(tab))[0] == f"{site}/start-evil"


@pytest.mark.parametrize("start", ["/newsletter", "/signup", "/postcode"])
async def test_a_page_that_only_looks_like_a_form_is_walked_past(
    site, tmp_path, loopback, start
):
    """A newsletter box, a sign-up form and a postcode read as a one-time code each
    have a sign-in link: the link is followed, and the form is the real one."""
    async with _tab_on(site, "/empty", tmp_path) as tab:
        found = await _walk(tab, site, start)
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{site}/signin"


@pytest.mark.parametrize("start", ["/signup-confirm", "/postcode"])
async def test_a_sign_up_form_and_a_postcode_alone_are_never_the_form(
    site, tmp_path, loopback, start
):
    pages = {
        "/signup-confirm": PAGES["/signup-confirm"],
        "/postcode": PAGES["/postcode"],
    }
    assert pages[start]
    async with _tab_on(site, start, tmp_path) as tab:
        state = await login_form.probe(tab)
        assert login_discover._kind(state, 0) in ("no", "weak")
        if start == "/signup-confirm":
            assert login_discover._kind(state, 3) == "no"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/one-step", {"username_hinted": True, "password_new": False}),
        ("/newsletter", {"username": True, "username_hinted": False}),
        (
            "/signup",
            {"password_new": True, "password_multi": True, "username_hinted": True},
        ),
        ("/signup-confirm", {"password_new": False, "password_multi": True}),
        ("/postcode", {"otp": True, "username": False, "password": False}),
        ("/empty", dict.fromkeys(("password_new", "password_multi"), False)),
    ],
)
async def test_the_probe_tells_a_sign_in_form_from_a_look_alike(
    site, tmp_path, path, expected
):
    async with _tab_on(site, path, tmp_path) as tab:
        answer = await login_form.probe(tab)
    assert {k: answer[k] for k in expected} == expected


async def test_an_svg_anchor_is_read_as_the_anchor_it_is_and_never_pressed(
    site, tmp_path
):
    """An SVG ``<a>`` has no string ``href``: it used to read as a button, and a button
    is pressed. Its resolved target is read, so the gate judges it like any anchor."""
    async with _tab_on(site, "/svg-links", tmp_path) as tab:
        records = await login_form.link_records(tab)
    assert [(r["label"], r["href"]) for r in records] == [
        ("Sign in", "https://evil.example/login"),
        ("Log in", f"{site}/signin"),
    ]
    ranked = login_form.rank_links(records, lambda href: href.startswith(site))
    assert [r["label"] for r in ranked] == ["Log in"]


TRAP_PAGES = [
    "/trap-offscreen",
    "/trap-opacity",
    "/trap-clip",
    "/trap-one-pixel",
    "/trap-zero-wrapper",
    "/trap-aria-hidden",
    "/trap-tabindex",
    "/trap-covered",
    "/trap-far-right",
    "/trap-far-below",
]


@pytest.mark.parametrize("path", TRAP_PAGES)
async def test_a_bot_trap_is_never_a_field_whatever_hides_it(site, tmp_path, path):
    """The real form is email-first. The probe sees the email step only: no password
    field, so no one-step form, and the username is the real email box."""
    async with _tab_on(site, path, tmp_path) as tab:
        answer = await login_form.probe(tab)
        assert answer["username"] is True
        assert answer["password"] is False
        assert answer["password_multi"] is False
        assert await login_form.find_field(tab, "password") is None
        user, _frame = await login_form.find_field(tab, "username")
        assert await _read(user, "(e) => e.id") == "real"


@pytest.mark.parametrize("path", TRAP_PAGES)
async def test_the_survey_says_why_the_traps_were_not_used(site, tmp_path, path):
    async with _tab_on(site, path, tmp_path) as tab:
        (top,) = await login_form.survey(tab)
    assert top.top is True
    assert top.world is True
    assert top.answer["total"] == 4  # the real email box and the three traps
    assert top.answer["usable"] == {"username": 1}
    assert sum(top.answer["hidden"].values()) == 3


async def test_body_overflow_hidden_is_a_root_clip_only_when_html_does_not_scroll(
    site, tmp_path
):
    """N10: ``body{overflow:hidden}`` goes to the viewport only when html's overflow is
    visible. With ``html{overflow:auto}`` html scrolls, and a field below the fold is
    one a person scrolls to. The decoy far right under a clipping body (html visible)
    stays offscreen: see ``/trap-far-right``."""
    async with _tab_on(site, "/below-the-fold-html-scrolls", tmp_path) as tab:
        (top,) = await login_form.survey(tab)
        answer = await login_form.probe(tab)
    assert top.answer["hidden"] == {}
    assert top.answer["usable"] == {"password": 1, "username": 1}
    assert answer["password"] is True


async def test_a_trap_before_the_real_password_is_not_the_password(site, tmp_path):
    async with _tab_on(site, "/trap-before-real-password", tmp_path) as tab:
        answer = await login_form.probe(tab)
        assert answer["password"] is True
        assert answer["password_multi"] is False
        password, _ = await login_form.find_field(tab, "password")
        user, _ = await login_form.find_field(tab, "username")
        assert await _read(password, "(e) => e.id") == "real_pw"
        assert await _read(user, "(e) => e.id") == "real_user"


async def test_the_current_password_with_a_visible_submit_comes_first(site, tmp_path):
    async with _tab_on(
        site, "/two-passwords-real-has-the-form-button", tmp_path
    ) as tab:
        password, _ = await login_form.find_field(tab, "password")
        assert await _read(password, "(e) => e.id") == "real_pw"


async def test_a_decoy_far_right_under_a_clipping_root_is_not_the_password(
    site, tmp_path
):
    """M3: only a NEGATIVE offset used to count as off-screen, so a decoy at
    ``left:5000px`` under ``body{overflow-x:hidden}`` passed and, being first, won."""
    async with _tab_on(site, "/trap-far-right-before-real-password", tmp_path) as tab:
        password, _ = await login_form.find_field(tab, "password")
        assert await _read(password, "(e) => e.id") == "real_pw"


@pytest.mark.parametrize(
    "path", ["/form-parent-element-shadowed", "/form-members-shadowed"]
)
async def test_a_form_whose_members_a_field_shadows_is_still_read_and_never_hangs(
    site, tmp_path, path
):
    """T-24770: ``<input name=parentElement>`` makes ``form.parentElement`` that field,
    so the climb from an input to the top of the page (the check that it is not
    hidden by an ancestor) went field, form, field, form and never ended: the page's
    script froze. ``getAttribute`` and the others made the whole script throw, so the
    form read as absent. A form's members are asked of the interface."""
    async with _tab_on(site, path, tmp_path) as tab:
        async with asyncio.timeout(30):
            password, _ = await login_form.find_field(tab, "password")
            user, _ = await login_form.find_field(tab, "username")
        assert await _read(password, "(e) => e.id") == "pw"
        assert await _read(user, "(e) => e.id") == "u"


async def test_an_alert_that_is_a_form_with_shadowing_fields_does_not_blind_the_probe(
    site, tmp_path
):
    """T-24770: ``errors()`` read ``getClientRects``, ``getAttribute`` and ``innerText``
    off a ``[role=alert]`` element, which can be a form whose fields are named like
    them: the script threw and ``probe`` answered all-false, as if no sign-in form was
    there. They are read through the interface now, and the alert's text still counts."""
    async with _tab_on(site, "/alert-form-members-shadowed", tmp_path) as tab:
        answer = await login_form.probe(tab)
        text = await login_form.error_text(tab)
    assert answer["username"] is True
    assert answer["password"] is True
    assert answer["error"] is True
    assert text == "Wrong password"


async def test_a_link_the_page_hides_is_not_one_to_follow(site, tmp_path):
    """M4: the walker used its own, weaker visibility test: an ``opacity:0`` "Sign in"
    link was followed. There is one test of what a person could see."""
    async with _tab_on(site, "/opacity-link", tmp_path) as tab:
        records = await login_form.link_records(tab)
    assert [r["text"] for r in records] == ["Cart"]


def test_a_sign_in_control_is_an_offer_whatever_its_words_say():
    """M5: "ログイン" -> /login has words, so the href used to be ignored."""

    def offered(**fields):
        return login_form.offers_sign_in(
            [{"text": "", "label": "", "title": "", **fields}]
        )

    assert offered(text="ログイン", href="https://x.example/login") is True
    assert offered(text="Mon compte", href="https://x.example/connexion") is True
    assert offered(text="Sign out", href="https://x.example/logout") is False
    assert offered(text="ログアウト", href="https://x.example/signout") is False
    assert offered(text="Cart", href="https://x.example/cart") is False


# ----------------------------------------- T-23723: the hosts a person is shown (pin)


async def _pinned(tab, site, path):
    """What ``login_pin`` learns from ``path`` of the local server: the walk's own hosts
    (``scope.seen``) and the notes about the form, with nothing typed."""
    scope = vault_site.DiscoveryHosts("127.0.0.1")
    found = await login_discover.discover(
        login_flow.ops(tab, scope, site="127.0.0.1"),
        f"{site}{path}",
        login_discover.trusted_hosts("127.0.0.1"),
        20.0,
    )
    assert isinstance(found, login_discover.Found), found
    return await login_pin._form_hosts(tab, scope, found.state)


async def _typed(tab):
    """The value of every input of the top page, which is empty when nothing was typed."""
    raw = await tab.evaluate(
        "JSON.stringify([...document.querySelectorAll('input')].map(i => i.value))"
    )
    return json.loads(raw)


async def test_pin_reads_a_form_of_the_site_without_a_note_and_types_nothing(
    site, tmp_path, loopback
):
    async with _tab_on(site, "/one-step", tmp_path) as tab:
        notes = await _pinned(tab, site, "/one-step")
        assert notes == []
        assert not any(await _typed(tab))


async def test_pin_notes_a_form_that_submits_to_another_domain_and_does_not_record_it(
    site, tmp_path, loopback
):
    async with _tab_on(site, "/action-other", tmp_path) as tab:
        notes = await _pinned(tab, site, "/action-other")
        assert not any(await _typed(tab))
    assert len(notes) == 1
    assert "evil.example" in notes[0]
    assert "not a host of 127.0.0.1" in notes[0] or "it was not recorded" in notes[0]


async def test_pin_notes_a_form_shown_in_a_frame_of_another_host(
    site, tmp_path, loopback
):
    async with _tab_on(site, "/frame-elsewhere", tmp_path) as tab:
        notes = await _pinned(tab, site, "/frame-elsewhere")
        assert not any(await _typed(tab))
    assert any("localhost" in note and "not recorded" in note for note in notes), notes
