"""Login discovery never submits a form (T-24029).

A walk to a sign-in form follows links and presses buttons by their words. A page shaped
like github.com/login (a form of required fields and a "Sign in" submit button) showed
Chrome's "Please fill out this field" bubble after a walk: a bubble is what a submit of
empty required fields shows, so the question is whether the walk pressed the submit
control. Real Chrome, local pages: every page reports each ``submit``, ``invalid`` and
``click`` it sees to the server (a beacon survives the navigation a submit causes),
and the form's own action is a route the server records.
"""

from __future__ import annotations

import contextlib
import http.server
import threading
import urllib.parse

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
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import LOOPBACK_ENV

pytestmark = [integration_pytestmark(), pytest.mark.timeout(240)]

#: Every page tells the server what its document saw, in the capture phase (``invalid``
#: does not bubble): ``/event?<type>&<id of the target>``.
RECORD = """<script>
for (const type of ['submit', 'invalid', 'click']) {
  document.addEventListener(type, (e) => navigator.sendBeacon(
    '/event?' + type + '&' + encodeURIComponent(e.target.id || e.target.localName)
  ), true);
}
</script>"""

#: The form of github.com/login: required fields, a "Sign in" submit control.
GITHUB_FORM = """<form action="/submitted" method=post>
  <input id=login_field name=login required autocomplete="username webauthn">
  <input id=password name=password type=password required
         autocomplete=current-password>
  <input id=go type=submit value="Sign in">
</form>"""
#: The same form without a hint on the username box and no password field: a page the
#: walk reads as "maybe a form", which it takes only when nothing else is left to follow.
WEAK = '<form action="/submitted" method=post><input id=email type=email name=email required>'

PAGES = {
    "/github-shaped": GITHUB_FORM,
    "/signin": GITHUB_FORM,
    "/submit-button": WEAK + "<button id=go type=submit>Sign in</button></form>",
    # a field named like the form's ``elements`` shadows it (T-24770): the empty
    # required box was then not seen and the submit button was pressed
    "/submit-button-field-named-elements": WEAK
    + "<input name=elements><button id=go type=submit>Sign in</button></form>",
    "/untyped-button": WEAK + "<button id=go>Sign in</button></form>",
    "/submit-input": WEAK + '<input id=go type=submit value="Sign in"></form>',
    "/image-input": WEAK
    + '<input id=go type=image alt="Sign in" src="/none.png"></form>',
    # Pressed through a child or a label: the browser activates the button around the
    # child, or the control the label points at.
    "/child-of-button": WEAK
    + "<button id=go type=submit><span id=inner role=button>Sign in</span></button></form>",
    "/child-of-label": WEAK
    + "<label for=s><span id=inner role=link>Sign in</span></label>"
    + "<input id=s type=submit value=Go></form>",
    # A submit control of a form with nothing to fill is a way on, as on main: Rails'
    # button_to, and an ASP.NET page whose one form holds only an optional search box.
    "/button-to": '<form action="/signin" method=get>'
    + "<input type=hidden name=token value=t><button id=go>Sign in</button></form>",
    "/webforms": '<form action="/signin" method=get>'
    + "<input type=text name=q placeholder=Search>"
    + '<input id=go type=submit value="Sign In"></form>',
    "/page-wide-newsletter": '<form action="/signin" method=get>'
    + '<input id=go type=submit value="Sign In">'
    + "<input type=email name=newsletter></form>",
    # One page per clause of the rule (see the mutation table in the commit message).
    "/required-text": '<form action="/submitted" method=post>'
    + "<input type=text name=name required>"
    + "<button id=go type=submit>Sign in</button></form>",
    "/new-password": '<form action="/submitted" method=post>'
    + "<input type=password name=pw autocomplete=new-password>"
    + "<button id=go type=submit>Sign in</button></form>",
    "/submit-in-label": '<form action="/submitted" method=post><label>Email '
    + "<input id=email type=email name=email required>"
    + '<input id=go type=submit value="Sign in"></label></form>',
    "/bogus-type-button": WEAK + "<button id=go type=bogus>Sign in</button></form>",
    "/anchor-in-button": WEAK
    + '<button type=submit><a id=a href="/signin">Sign in</a></button></form>',
    "/anchor-in-label": WEAK
    + '<label for=s><a id=a href="/signin">Sign in</a></label>'
    + "<input id=s type=submit value=Go></form>",
    "/js-anchor-in-button": WEAK
    + '<button type=submit><a id=a href="javascript:void(0)">Sign in</a></button></form>',
    "/bogus-action": '<form action="/plain" method=post>'
    + "<input type=password name=pw><input type=text name=u autocomplete=username>"
    + '<button type=bogus formaction="/bogus">Sign in</button></form>',
    "/button-of-form": WEAK.replace("<form ", "<form id=f ")
    + "</form><button id=go form=f>Sign in</button>",
    "/button-in-form-with-a-link": WEAK
    + "<button id=go type=submit>Sign in</button></form>"
    + '<a href="/signin">Account</a>',
    "/anchor-in-form": WEAK + "<a id=go role=button>Sign in</a></form>",
    "/menu-button-in-form": WEAK
    + """<button id=go type=button onclick="location.href='/signin'">Sign in</button></form>""",
    "/menu-button-beside-form": WEAK
    + """</form><button id=go onclick="location.href='/signin'">Sign in</button>""",
}


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture(scope="module")
def site():
    events: list[str] = []
    submitted: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _reply(self, status, body=""):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in PAGES:
                self._reply(200, RECORD + PAGES[path])
            else:
                self._reply(404)

        def do_POST(self):
            parts = urllib.parse.urlsplit(self.path)
            if parts.path == "/event":
                events.append(urllib.parse.unquote(parts.query))
            else:
                submitted.append(parts.path)
            self._reply(204 if parts.path == "/event" else 200, "")

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.events, server.submitted = events, submitted  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def loopback(monkeypatch):
    monkeypatch.setenv(LOOPBACK_ENV, "1")
    get_settings.cache_clear()
    monkeypatch.setattr(login_discover, "WAIT_S", 1.0)
    yield
    get_settings.cache_clear()


@contextlib.asynccontextmanager
async def _tab_on(url, tmp_path):
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    spawned = await spawn(
        headless=True,
        user_data_dir=str(tmp_path / "login-discover"),
        **sandbox_kwargs(),
    )
    iid = spawned["instance_id"]
    try:
        await get_fn("navigate")(instance_id=iid, url=url)
        tab = await runtime.browser_manager.get_tab(iid)
        assert tab is not None
        yield tab
    finally:
        await close(instance_id=iid)


async def _discover(server, path, tmp_path):
    base = f"http://127.0.0.1:{server.server_port}"
    server.events.clear()
    server.submitted.clear()
    hosts = vault_site.default_hosts("127.0.0.1")
    async with _tab_on(f"{base}/signin", tmp_path) as tab:
        server.events.clear()  # the page this tab started on is not the walk's
        found = await login_discover.discover(
            login_flow.ops(tab, hosts),
            f"{base}{path}",
            login_discover.trusted_hosts("127.0.0.1"),
            25.0,
        )
        pressed = [e for e in server.events if e.startswith("click&")]
        return base, found, list(server.events), list(server.submitted), pressed


def _nothing_was_submitted(events, submitted):
    """No ``submit`` and no ``invalid`` (what a bubble is) event, and no request to the
    form's own action."""
    assert [e for e in events if e.split("&")[0] in ("submit", "invalid")] == []
    assert submitted == []


async def test_a_page_shaped_like_github_login_is_the_form_and_nothing_is_pressed(
    site, tmp_path, loopback
):
    base, found, events, submitted, pressed = await _discover(
        site, "/github-shaped", tmp_path
    )
    assert isinstance(found, login_discover.Found), found
    assert found.url == f"{base}/github-shaped"
    _nothing_was_submitted(events, submitted)
    assert pressed == []


@pytest.mark.parametrize(
    "path",
    [
        "/submit-button",
        "/submit-button-field-named-elements",
        "/untyped-button",
        "/submit-input",
        "/button-of-form",
        "/child-of-button",
        "/child-of-label",
        "/submit-in-label",
        "/bogus-type-button",
    ],
)
async def test_a_submit_control_is_never_pressed_to_reach_a_sign_in_form(
    site, tmp_path, loopback, path
):
    """A ``<button>`` (typed or not), an ``<input type=submit>``, a button owned by a
    form through ``form=``, a child of a submit button and the child of a label whose
    control is a submit input all say "Sign in" and would submit a form of a required
    email box: discovery leaves them alone, whatever their words, and ends on the
    page it was on (the email box alone, taken only when nothing is left to follow). A
    submit input inside a label that wraps the email box is its own control, not the
    label's, and an unknown ``type`` is a submit button, as the browser reads it."""
    base, found, events, submitted, pressed = await _discover(site, path, tmp_path)
    _nothing_was_submitted(events, submitted)
    assert pressed == []
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{base}{path}"


@pytest.mark.parametrize("path", ["/required-text", "/new-password"])
async def test_each_clause_of_the_rule_refuses_a_page_the_other_does_not(
    site, tmp_path, loopback, path
):
    """``/required-text``: a required field that is no username and no password, so no
    page sign-in form; only "an empty required field" refuses the submit.
    ``/new-password``: an optional ``new-password`` field, read as a sign-up form (never
    THE form), and no required field; only "a password field" refuses it."""
    _base, found, events, submitted, pressed = await _discover(site, path, tmp_path)
    _nothing_was_submitted(events, submitted)
    assert pressed == []
    assert isinstance(found, str), found  # nothing was found, and nothing was sent


@pytest.mark.parametrize("path", ["/anchor-in-button", "/anchor-in-label"])
async def test_a_link_inside_a_submit_control_is_followed_not_pressed(
    site, tmp_path, loopback, path
):
    """The browser activates the link itself, not the button or label around it, so it
    is a way on: navigated to, as any link is."""
    base, found, events, submitted, pressed = await _discover(site, path, tmp_path)
    _nothing_was_submitted(events, submitted)
    assert pressed == []
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{base}/signin"


async def test_a_page_wide_form_with_an_optional_email_box_is_pressed_as_on_main(
    site, tmp_path, loopback
):
    """T-24029 review: a header "Sign In" submit and a footer newsletter box (email, not
    required) in one form. The box does not make the form one a person fills (an empty
    submit shows no bubble), so the submit is a way on, as before: the walk must not give
    up on it and take the newsletter box for a sign-in form."""
    base, found, events, _submitted, pressed = await _discover(
        site, "/page-wide-newsletter", tmp_path
    )
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{base}/signin?newsletter="
    assert [e for e in events if e.startswith("invalid&")] == []
    assert pressed == ["click&go"]


async def test_the_form_action_counts_a_button_of_unknown_type_as_the_submit_button(
    site, tmp_path
):
    """The one definition of a submit control: ``type=bogus`` is a submit button to the
    browser, and its ``formaction`` is where Enter in a field sends the form."""
    base = f"http://127.0.0.1:{site.server_port}"
    async with _tab_on(f"{base}/bogus-action", tmp_path) as tab:
        found = await login_form.find_field(tab, "password")
        assert found is not None
        action = await login_form_action.form_action(tab, "password", found[1])
    assert action == f"{base}/bogus"


async def test_the_link_is_followed_when_the_submit_control_is_what_ranks_first(
    site, tmp_path, loopback
):
    base, found, events, submitted, pressed = await _discover(
        site, "/button-in-form-with-a-link", tmp_path
    )
    _nothing_was_submitted(events, submitted)
    assert pressed == []
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{base}/signin"


@pytest.mark.parametrize("path", ["/image-input", "/anchor-in-form"])
async def test_controls_discovery_never_offered_stay_unpressed(
    site, tmp_path, loopback, path
):
    """NOT a pin of the submit rule: an ``<input type=image>`` is not in the list of
    controls discovery reads, and an ``<a role=button>`` with no href reads as an
    anchor that cannot be followed, so neither was pressed before T-24029 either. This
    keeps it so."""
    _base, _found, events, submitted, pressed = await _discover(site, path, tmp_path)
    _nothing_was_submitted(events, submitted)
    assert pressed == []


@pytest.mark.parametrize("path", ["/menu-button-in-form", "/menu-button-beside-form"])
async def test_a_button_that_submits_nothing_is_still_pressed(
    site, tmp_path, loopback, path
):
    """A menu button is a way to the form even beside, or inside, a form it does not
    submit (``type=button``, or no form at all): it is pressed, and nothing is sent."""
    base, found, events, submitted, pressed = await _discover(site, path, tmp_path)
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{base}/signin"
    _nothing_was_submitted(events, submitted)
    assert pressed == ["click&go"]


@pytest.mark.parametrize(
    ("path", "lands_on"),
    [("/button-to", "/signin?token=t"), ("/webforms", "/signin?q=")],
)
async def test_a_submit_control_of_a_form_with_nothing_to_fill_is_still_pressed(
    site, tmp_path, loopback, path, lands_on
):
    """Rails' ``button_to`` (a form of a hidden token and one button) and an ASP.NET
    page (one form around the page, whose only field is an optional search box) use a
    submit control as a link. Pressing it sends nothing a person was to fill in and
    reaches the sign-in form, as it did before T-24029."""
    base, found, events, _submitted, pressed = await _discover(site, path, tmp_path)
    assert isinstance(found, login_discover.Found), found
    assert found.form_url == f"{base}{lands_on}"
    assert [e for e in events if e.startswith("invalid&")] == []
    assert pressed == ["click&go"]


async def test_the_records_name_the_controls_that_submit_a_form(site, tmp_path):
    base = f"http://127.0.0.1:{site.server_port}"
    for path, expected in (
        ("/untyped-button", True),
        ("/child-of-button", True),
        ("/child-of-label", True),
        ("/menu-button-in-form", False),
        ("/button-to", False),
        ("/webforms", False),
        ("/page-wide-newsletter", False),
        ("/submit-in-label", True),
        ("/bogus-type-button", True),
    ):
        async with _tab_on(f"{base}{path}", tmp_path) as tab:
            records = await login_form.link_records(tab)
        sign_in = [r for r in records if "sign in" in str(r["text"]).lower()]
        assert sign_in, (path, records)
        assert {r["submits"] for r in sign_in} == {expected}, (path, sign_in)


@pytest.mark.parametrize("path", ["/anchor-in-button", "/js-anchor-in-button"])
async def test_a_link_inside_a_submit_button_is_not_marked_but_the_button_is(
    site, tmp_path, path
):
    """The anchor (an http link, or a ``javascript:`` one) activates itself; the button
    around it is the submit control."""
    base = f"http://127.0.0.1:{site.server_port}"
    async with _tab_on(f"{base}{path}", tmp_path) as tab:
        records = await login_form.link_records(tab)
    marks = {r["href"] is None: r["submits"] for r in records}
    assert marks == {True: True, False: False}, records
