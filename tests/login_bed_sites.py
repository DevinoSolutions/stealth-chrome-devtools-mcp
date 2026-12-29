"""The login bed's sites: a local site per sign-in SHAPE, served at its own root.

``tests/test_e2e_login_bed.py`` signs a headed real Chrome in to each of these with
the ``login`` tool and a vault the test makes itself. A shape is a kind of sign-in page
that real sites use; the ones marked REPORTED reproduce a failure the owner reported,
with the markup facts taken from that report and nothing invented beyond them. A
``Bed`` serves ONE shape as a whole site (the login reads a site's home page too):

* ``/``        the home page: a "Sign in" link, or the account and a way out;
* ``/login``   the page a login starts on (a few start on ``/``);
* ``/home``    the signed-in page (redirects to the login when signed out);
* ``/whoami``  says ``SIGNED-IN`` or ``SIGNED-OUT`` and never redirects, so a test
  can ask whether the session cookie is in the profile;
* ``/grant``   signs the visitor in with no form (a test's own set-up).

The session is the cookie ``sid_<shape>``. ``Bed.gets`` and ``Bed.posts`` record what
reached the server, which is how a test knows a password went only where it should.
A second listener on another port serves the same pages: same site, another ORIGIN,
which is what a sign-in frame on a sister host is (Apple's is). Credentials are random
per run and never written down.
"""

from __future__ import annotations

import http.server
import secrets
import threading
import urllib.parse

import login_bed_forms as forms

USER = "bed-user@example.test"
RIGHT = secrets.token_urlsafe(18)
WRONG = secrets.token_urlsafe(18)


def _page(body: str, title: str = "Sign in") -> str:
    return (
        f"<!doctype html><html><head><title>{title}</title></head>"
        f"<body>{body}</body></html>"
    )


#: Username and password in one form: the plainest sign-in page.
ONE_FORM = """<form method=post action="/__S__/login">
<p><label>Email <input name=username type=text autocomplete=username></label></p>
<p><label>Password <input name=password type=password
 autocomplete=current-password></label></p>
<p><button type=submit id=go>Sign in</button></p></form>"""

#: Identifier first, and the field SAYS it is one (Google, Microsoft, Job Bank).
USER_STEP_HINTED = """<form method=post action="/__S__/user">
<p><label>Email <input name=username type=email autocomplete=username></label></p>
<p><button type=submit>Next</button></p></form>"""

#: REPORTED (bestbuy, 2026-12-23). Best Buy Marketplace's sign-in (Mirakl): one plain
#: text field with no autocomplete and no type=email, a "Next" button, and three
#: about:blank frames. The password page comes after it.
USER_STEP_PLAIN = """<form method=post action="/__S__/user">
<p><label for=username>Your login</label>
<input type=text name=username id=username placeholder="Your login"></p>
<p><button type=submit>Next</button></p></form>
<iframe src="about:blank" style="display:none"></iframe>
<iframe src="about:blank" style="display:none"></iframe>
<iframe src="about:blank" style="display:none"></iframe>"""

PASSWORD_STEP = """<form method=post action="/__S__/pass">
<input type=hidden name=username value="__U__">
<p><label>Password <input name=password type=password
 autocomplete=current-password></label></p>
<p><button type=submit>Sign in</button></p></form>"""

#: Identifier first in ONE document: Next swaps the field for the password field
#: 400 ms later and the sign-in is a fetch (Microsoft's shape).
USER_STEP_SPA = """<form id=f>
<input type=email name=loginfmt placeholder="Email, phone, or Skype">
<button type=submit>Next</button></form><div id=out></div><script>
let user = '';
f.onsubmit = (e) => {
  e.preventDefault();
  if (!user) {
    user = f.loginfmt.value; f.innerHTML = '';
    setTimeout(() => {
      f.innerHTML = '<div id=who></div><input type=password name=passwd'
        + ' placeholder="Password"><button type=submit>Sign in</button>';
      who.textContent = user;
    }, 400);
    return;
  }
  fetch('/__S__/api', {method: 'POST',
    body: new URLSearchParams({username: user, password: f.passwd.value})})
    .then((r) => {
      if (r.ok) { location.href = '/__S__/home'; return; }
      const d = document.createElement('div');
      d.setAttribute('role', 'alert'); d.textContent = 'Your password is incorrect';
      out.appendChild(d);
    });
};
</script>"""

#: Identifier first with NO ``<form>`` at all (a single-page app: a div, a script that
#: sends it). The email box says nothing but ``type=email`` and its button says
#: "Continue"; Enter or the button moves on, and the password field replaces it 400 ms
#: later (2026-12-25, a review's finding on ``login_identifier``).
USER_STEP_FORMLESS = """<div id=box><input type=email id=who name=email
 placeholder="Email address"><button type=button id=go>Continue</button></div>
<div id=out></div><script>
let user = '';
const step = () => {
  const field = box.querySelector('input');
  if (!user) {
    user = field.value; box.innerHTML = '';
    setTimeout(() => {
      box.innerHTML = '<input type=password id=pw placeholder="Password">'
        + '<button type=button id=go>Sign in</button>';
      box.querySelector('input').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') step();
      });
      box.querySelector('button').addEventListener('click', step);
    }, 400);
    return;
  }
  fetch('/__S__/api', {method: 'POST',
    body: new URLSearchParams({username: user, password: field.value})})
    .then((r) => {
      if (r.ok) { location.href = '/__S__/home'; return; }
      failed();
    });
};
const failed = () => {
  const d = document.createElement('div');
  d.setAttribute('role', 'alert'); d.textContent = 'Your password is incorrect';
  out.appendChild(d);
  user = ''; box.innerHTML = '<input type=email id=who name=email>'
    + '<button type=button id=go>Continue</button>';
  box.querySelector('input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') step();
  });
  box.querySelector('button').addEventListener('click', step);
};
who.addEventListener('keydown', (e) => { if (e.key === 'Enter') step(); });
go.addEventListener('click', step);
</script>"""

#: The same page whose answer to a wrong password is a NEW document (a navigation back
#: to the login page) instead of the email step redrawn in place.
USER_STEP_FORMLESS_RELOAD = USER_STEP_FORMLESS.replace(
    "failed();\n    });", "location.href = '/__S__/login?err=1';\n    });"
)

#: The form inside a frame; it signs the TOP page in.
FRAMED_FORM = ONE_FORM.replace("<form method=post", "<form target=_top method=post")

#: REPORTED (jobbank, 2026-12-23). After the right password the site asks a security
#: question, and the answer field is type=password. No session yet.
SECURITY_QUESTION = """<h1>Security questions</h1>
<form method=post action="/__S__/answer">
<p><label>What was the name of your first pet?
<input type=password name=answer></label></p>
<p><button type=submit>Continue</button></p></form>"""

#: A one-time code page after the right password (Amazon's /ap/mfa). No session yet.
MFA = """<h1>Two-Step Verification</h1><form method=post action="/__S__/code">
<p><label>Enter OTP <input type=tel name=otpCode autocomplete=one-time-code
 maxlength=6></label></p><p><button type=submit>Sign in</button></p></form>"""

#: A cookie banner (OneTrust's markup) fixed over the lower page, sign-in button
#: included. The fields above it are in the clear.
BANNER = """<style>#go{margin-top:300px}</style>
<div id="onetrust-banner-sdk" role="region" aria-label="Cookie banner"
 style="position:fixed;left:0;right:0;bottom:0;top:200px;background:#fff;
 border-top:2px solid #000;z-index:2147483645"><p>We use cookies to improve your
 experience.</p><button id=accept>Accept all</button></div>"""

#: The username is there at once and the password field arrives 2.5 s later.
LATE_PASSWORD = """<form method=post action="/__S__/login" id=f>
<p><label>Email <input name=username type=text autocomplete=username></label></p>
<p><button type=submit>Sign in</button></p></form><script>
setTimeout(() => {
  const p = document.createElement('input');
  p.type = 'password'; p.name = 'password'; p.autocomplete = 'current-password';
  f.insertBefore(p, f.lastElementChild);
}, 2500);
</script>"""

#: REPORTED (newegg, 2026-12-23). A seller home page: one usable field, two hidden
#: ones, and a "CREATE A NEWEGG ACCOUNT" link that was followed as if it said sign in.
NEWEGG_HOME = """<h1>Home - Partner Service</h1>
<input type=email name=email placeholder="Enter your email">
<input type=text name=h1 style="display:none">
<input type=text name=h2 style="visibility:hidden">
<p><a href="/__S__/register">CREATE A NEWEGG ACCOUNT</a></p>__LINK__
<p><a href="/__S__/about">About</a></p>"""

REGISTER = """<h1>Create account</h1><form method=post action="/__S__/register">
<input type=email name=email autocomplete=username>
<input type=password name=password autocomplete=new-password>
<input type=password name=confirm autocomplete=new-password>
<button type=submit>Create account</button></form>"""

#: Newegg's seller sign-in, the shape the repo's own notes record (``test_login_frames``,
#: ``frame_reach``, ``login_flow``): the TOP page holds NO input, and a script adds an
#: iframe on ANOTHER host (``secure.newegg.com``) a moment later, with a one-time token
#: in the query. A "CREATE A NEWEGG ACCOUNT" link sits beside it (a guess: the notes only
#: say the partner home page has one).
NEWEGG_FRAME_TOP = """<h1>Seller Portal</h1>
<p><a href="/__S__/register">CREATE A NEWEGG ACCOUNT</a></p><script>
setTimeout(() => {
  const f = document.createElement('iframe');
  f.src = '__OTHER__/signin?tk=one-time&lang=en-us'; f.width = 420; f.height = 320;
  document.body.appendChild(f);
}, 800);
</script>"""

#: The frame's document: it loads EMPTY and draws an email-first form 1200 ms later, and
#: beside it the inputs a fraud vendor plants for a bot to fill (named, with the email
#: field and its button, as ``test_login_frames.NEWEGG`` measured them). Enter on the
#: email swaps it for the password step (a guess: the notes do not record that step's
#: markup), which signs the TOP page in.
NEWEGG_SIGN_IN = """<div id=slot></div><script>
const traps = `<div style="position:absolute;left:-9999px;top:-9999px">
<input id=_bcn_username type=text name=username autocomplete=off>
<input id=_bcn_password type=password name=password autocomplete=off>
<input id=_bcn_email type=email name=email autocomplete=off></div>`;
setTimeout(() => {
  slot.innerHTML = traps + `<form id=f><input id=e type=email name=signEmail
    autocomplete="username webauthn"><button id=signInSubmit>SIGN IN</button></form>`;
  f.onsubmit = (ev) => {
    ev.preventDefault();
    const user = e.value;
    setTimeout(() => {
      slot.innerHTML = traps + `<form id=g method=post action="/pass" target=_top>
        <input type=hidden name=username id=who><input id=p type=password
        name=password autocomplete=current-password>
        <button type=submit>SIGN IN</button></form>`;
      who.value = user;
    }, 150);
  };
}, 1200);
</script>"""

#: REPORTED (amazon, 2026-12-23), APPROXIMATE: the report gives the path (home,
#: account page, password re-entry page) and not the links' words. A signed-in
#: visitor is shown their name and a way out on every page, and the sign-in page
#: asks a signed-in visitor for the password again.
REAUTH_HOME_IN = """<a href="/__S__/account">Hello, Alice Account &amp; Lists</a>
<a href="/__S__/signout">Sign Out</a><p>Deals for you</p>"""
REAUTH_HOME_OUT = '<a href="/__S__/signin">Hello, sign in Account &amp; Lists</a>'
REAUTH_ACCOUNT = """<h1>Your Account</h1><a href="/__S__/orders">Your Orders</a>
<a href="/__S__/signin">Login &amp; security</a>
<a href="/__S__/signout">Sign Out</a>"""
REAUTH_PASSWORD = """<h1>Sign in</h1><p>Alice <a href="/__S__/switch">Change</a></p>
<form method=post action="/__S__/login">
<input type=hidden name=username value="__U__">
<p><label>Password <input name=password type=password
 autocomplete=current-password></label></p>
<p><button type=submit>Sign in</button></p></form>"""

ALERT = '<div role="alert">Your password is incorrect</div>'

#: A site whose only sign-in is "Continue with Fakegle", a provider on the bed's OTHER
#: listener (``login_bed_provider``). Its ``/callback`` signs in only for a code the
#: provider issued.
FAKEGLE_LOGIN = """<h1>Sign in to Shop</h1>
<p><a id=fg href="__OTHER__/authorize?back=__MAIN__/callback">Continue with Fakegle</a></p>
<p><a href="/about">About</a></p>"""

#: A site whose "Sign in" link (``/auth/google``) sends the tab straight to the
#: provider's account chooser, with no button of the site's own in between.
FAKEGLE_DIRECT = """<h1>Sign in to Shop</h1>
<p><a href="/auth/google">Sign in</a></p>"""

#: The same page as a single-page app draws it: a "Sign in" link of its own (the page's
#: help for signing in) at once, and the provider's button 1.5 s later. A walk that leaves
#: by the link at the first read never sees the button.
FAKEGLE_LATE = """<h1>Sign in to Shop</h1>
<p><a href="/signin-help">Sign in help</a></p>
<div id=late></div>
<script>
setTimeout(() => {
  document.getElementById('late').innerHTML =
    '<p><a id=fg href="__OTHER__/authorize?back=__MAIN__/callback">Continue with Fakegle</a></p>';
}, 1500);
</script>"""

#: shape -> the body of its ``/<shape>/login`` page (signed out).
LOGIN_PAGES = {
    "single": ONE_FORM,
    "default_session": ONE_FORM,
    "already": ONE_FORM,
    "wrong_error": ONE_FORM,
    "wrong_silent": ONE_FORM,
    "mfa": ONE_FORM,
    "mfa_passthrough": ONE_FORM,
    "banner": ONE_FORM + BANNER,
    "late_password": LATE_PASSWORD,
    "user_first_hinted": USER_STEP_HINTED,
    "user_first_plain": USER_STEP_PLAIN,
    "user_first_spa": USER_STEP_SPA,
    "user_first_formless": USER_STEP_FORMLESS,
    "user_first_formless_wrong": USER_STEP_FORMLESS,
    "user_first_formless_wrong_reload": USER_STEP_FORMLESS_RELOAD,
    "security_question": USER_STEP_HINTED,
    "frame_same_origin": '<iframe src="/__S__/form" width=500 height=300></iframe>',
    "frame_cross_origin": '<iframe src="__OTHER__/form" width=500 height=300></iframe>',
    "newegg_both": ONE_FORM,
    "newegg_register_only": ONE_FORM,
    "newegg_frame": NEWEGG_FRAME_TOP,
    "provider_site": FAKEGLE_LOGIN,
    "provider_site_late": FAKEGLE_LATE,
    "provider_site_direct": FAKEGLE_DIRECT,
    "provider_frame": '<iframe src="__OTHER__/gsi/button" width=300 height=60></iframe>',
    "identity_site": ONE_FORM,  # never shown: ``login_bed_identity`` serves its pages
}
SHAPES = (*LOGIN_PAGES, "reauth", "reauth_page", *forms.SHAPES)


class Bed:
    """The two listeners and what reached them."""

    def __init__(self, shape: str) -> None:
        assert shape in SHAPES, shape
        self.shape = shape
        self.gets: list[str] = []
        #: The requests the PROVIDER's listener got (a path of the site's or the identity
        #: host's that ends the same, as ``/authorize`` does, is not one of them).
        self.provider_gets: list[str] = []
        self.posts: list[dict[str, str]] = []
        self.sessions: set[str] = set()
        self.provider = None  #: a ``login_bed_provider.FakeProvider`` on ``other``
        #: a ``login_bed_identity.IdentitySite``: the site's own pages, and the
        #: identity host's on ``identity``
        self.idp = None
        #: a ``login_bed_forms.FormsSite`` for the shapes of the 2026-12-26 report
        self.forms = forms.FormsSite(shape) if shape in forms.SHAPES else None
        self.main: http.server.ThreadingHTTPServer | None = None
        self.other: http.server.ThreadingHTTPServer | None = None
        self.identity: http.server.ThreadingHTTPServer | None = None

    def url(self, path: str, *, other: bool = False, identity: bool = False) -> str:
        server = self.identity if identity else self.other if other else self.main
        assert server is not None
        return f"http://127.0.0.1:{server.server_port}{path}"

    def posted_to(self, suffix: str) -> list[dict[str, str]]:
        return [post for post in self.posts if post["path"].endswith(suffix)]

    def fetched(self, suffix: str) -> bool:
        """Whether a path ending so was requested; a ``?`` in ``suffix`` asks for that
        query too."""
        if "?" in suffix:
            return any(suffix in path for path in self.gets)
        return any(path.split("?")[0].endswith(suffix) for path in self.gets)

    def provider_fetched(self, suffix: str) -> bool:
        return any(path.split("?")[0].endswith(suffix) for path in self.provider_gets)

    def start(self) -> None:
        handler = _handler(self)
        self.main = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.identity = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        for server in (self.main, self.other, self.identity):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.idp is not None and hasattr(self.idp, "release"):
            self.idp.release.set()  # a request the page never got an answer to
        for server in (self.main, self.other, self.identity):
            if server is not None:
                server.shutdown()
                server.server_close()


def _handler(bed: Bed):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, code, body="", headers=(), title="Sign in"):
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(_page(body, title).encode() if body else b"")

        def _go(self, location, headers=()):
            self._send(302, "", [("Location", location), *headers])

        def _signed_in(self, shape):
            cookie = self.headers.get("Cookie", "")
            return any(f"sid_{shape}={sid}" in cookie for sid in bed.sessions)

        def _session(self, shape):
            sid = secrets.token_hex(8)
            bed.sessions.add(sid)
            return ("Set-Cookie", f"sid_{shape}={sid}; Path=/; HttpOnly")

        def _fill(self, shape, body, user=""):
            return (
                body.replace("/__S__/", "/")
                .replace("__U__", user)
                .replace("__OTHER__", bed.url("", other=True))
                .replace("__MAIN__", bed.url(""))
            )

        def _provider_request(self):
            """Whether this request is for the provider (the ``other`` listener of a bed
            that has one): the provider's pages are served by it."""
            return bed.provider is not None and (
                self.server.server_port == bed.other.server_port
            )

        def _identity_request(self):
            """Whether this request is for the identity host (the third listener)."""
            return bed.idp is not None and (
                self.server.server_port == bed.identity.server_port
            )

        def do_GET(self):
            bed.gets.append(self.path)
            if self._provider_request():
                bed.provider_gets.append(self.path)
                return bed.provider.get(self, bed)
            if self._identity_request():
                return bed.idp.identity_get(self, bed)
            shape, sub = bed.shape, self.path.split("?")[0].strip("/")

            def fill(body):
                return self._fill(shape, body, USER)

            signed_in = self._signed_in(shape)
            if sub == "whoami":
                return self._send(200, "SIGNED-IN" if signed_in else "SIGNED-OUT")
            if sub == "grant":
                return self._send(200, "granted", [self._session(shape)])
            if bed.forms is not None and bed.forms.get(self, bed, sub, signed_in, USER):
                return None
            if bed.idp is not None and bed.idp.site_get(self, bed, sub, signed_in):
                return None
            if sub == "auth/google" and bed.provider is not None:
                return self._go(
                    bed.url("/authorize?back=" + bed.url("/callback"), other=True)
                )
            if sub == "callback" and bed.provider is not None:
                code = dict(urllib.parse.parse_qsl(self.path.partition("?")[2]))
                if code.get("code") in bed.provider.codes:
                    return self._go("/home", [self._session(shape)])
                return self._send(403, "no", title="Refused")
            if sub == "home":
                if not signed_in:
                    return self._go("/login")
                return self._send(
                    200,
                    'HOME-SIGNED-IN <a href="/signout">Sign out</a>',
                    title="Home",
                )
            if sub == "form":
                return self._send(200, fill(FRAMED_FORM))
            if sub == "mfa":
                if shape == "mfa_passthrough":  # a remembered device: straight on
                    return self._go("/home", [self._session(shape)])
                return self._send(200, fill(MFA), title="Two-Step Verification")
            if sub == "login/loginsecurityanswers":
                return self._send(200, fill(SECURITY_QUESTION), title="Security")
            if sub == "register":
                return self._send(200, fill(REGISTER), title="Create account")
            if shape == "newegg_frame" and sub == "signin":  # the frame's document
                return self._send(200, NEWEGG_SIGN_IN, title="Sign in")
            if shape.startswith("newegg") and sub == "" and shape != "newegg_frame":
                if (
                    signed_in
                ):  # sellerportal's home shows the session (partner's does not)
                    return self._send(
                        200,
                        '<a href="/home">Your account</a> <a href="/signout">Sign out</a>',
                        title="Home",
                    )
                link = (
                    '<p><a href="/login">Sign In</a></p>'
                    if shape == "newegg_both"
                    else ""
                )
                return self._send(
                    200, fill(NEWEGG_HOME.replace("__LINK__", link)), title="Home"
                )
            if shape.startswith("reauth"):
                if sub == "":
                    body = REAUTH_HOME_IN if signed_in else REAUTH_HOME_OUT
                    return self._send(200, fill(body), title="Shop")
                if sub == "account" and signed_in:
                    return self._send(200, fill(REAUTH_ACCOUNT), title="Your Account")
                if sub == "signin":
                    return self._send(
                        200, fill(REAUTH_PASSWORD if signed_in else ONE_FORM)
                    )
                return self._send(404, "not found", title="Not found")
            if sub == "":
                if signed_in:
                    return self._send(
                        200,
                        '<a href="/home">Your account</a> '
                        '<a href="/signout">Sign out</a>',
                        title="Shop",
                    )
                return self._send(
                    200,
                    '<a href="/login">Sign in</a> <a href="/cart">Cart</a>',
                    title="Shop",
                )
            if sub == "login":
                if signed_in:
                    return self._go("/home")
                return self._send(200, fill(LOGIN_PAGES[shape]))
            return self._send(404, "not found", title="Not found")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            fields = dict(
                urllib.parse.parse_qsl(
                    self.rfile.read(length).decode(), keep_blank_values=True
                )
            )
            path = self.path.split("?")[0]
            bed.posts.append({"path": path, **fields})
            if self._provider_request():
                return bed.provider.post(self, fields)
            shape, sub = bed.shape, path.strip("/")
            if bed.forms is not None and bed.forms.post(
                self, bed, sub, fields, USER, RIGHT
            ):
                return None
            if sub == "user":
                step = self._fill(shape, PASSWORD_STEP, fields.get("username", ""))
                return self._send(200, step)
            if sub not in ("login", "pass", "api"):
                # /answer, /code, /register: recorded, and never a session
                return self._send(200, "received", title="Received")
            right = fields.get("username") == USER and fields.get("password") == RIGHT
            if sub == "api":
                if right:
                    return self._send(200, "ok", [self._session(shape)])
                return self._send(401, "no")
            if not right:
                if shape == "wrong_silent" or "password" not in fields:
                    return self._go("/login")
                page = self._fill(shape, LOGIN_PAGES.get(shape, ONE_FORM) + ALERT)
                return self._send(200, page)
            if shape == "security_question":
                return self._go("/login/loginsecurityanswers")
            if shape in ("mfa", "mfa_passthrough"):
                return self._go("/mfa")
            if shape in (
                "frame_cross_origin",
                "newegg_frame",
            ):  # back to the top origin
                return self._go(bed.url("/home"), [self._session(shape)])
            return self._go("/home", [self._session(shape)])

        def log_message(self, *_args, **_kwargs):
            return

    return Handler
