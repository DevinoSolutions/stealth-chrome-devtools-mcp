"""A seller site whose "Sign in" goes to an IDENTITY host of another domain, which has the
"Sign in with Fakegle" button (the shape of a real seller portal), for the login bed.

Three listeners are involved: the SITE (the bed's main listener), the IDENTITY host (the
bed's third listener, another origin) and the provider (``login_bed_provider``, the
other listener). The chain, as a person sees it:

1. the site's ``/`` sends a signed-out visitor to ``/login/signIn.as``, whose only
   ways on are "Sign Up Now" (a link that must never be pressed) and
   ``<a href="javascript:void(0)">Sign In</a>``, which sends the SAME tab to the
   identity host's ``/iam/oauth2/authorize?client_id=..&redirect_uri=<site>/login/ssoLogin.as``;
2. that page has an email box and "Next", "Create account", "Sign in with QR code", a
   frame with a reCAPTCHA-like checkbox (which must never be pressed), a hidden frame of
   the provider's own origin (the old auth2 script's, which draws nothing) and the
   provider button: a ``<button>`` whose words sit in a child ``<p>`` with ``pointer-events:none``;
3. the button takes the visitor to the provider (``mode="redirect"``: the same tab), or
   opens it in a pop-up window and continues when the pop-up reports back through
   ``postMessage`` (``mode="popup"``), or does nothing at all (``mode="blocked"``: a
   pop-up the browser did not allow), or opens a window of a page that is NOT the
   provider's (``"foreign"``, and ``"blank_foreign"`` for a blank window sent there
   afterwards), which must be closed unread. The button acts only for a TRUSTED click;
4. the identity host turns the provider's one-time code into a ticket and sends the
   visitor back to the site's ``/login/ssoLogin.as?ticket=..``, which signs in only for a
   ticket it issued.
"""

from __future__ import annotations

import secrets
import threading
import urllib.parse

SIGN_IN = """<h1>Seller sign in</h1>
<p><a href="/signup">Sign Up Now</a></p>
<p><a id=signin href="javascript:void(0)"
 onclick="location.href='__IDP__/iam/oauth2/authorize?client_id=seller&amp;redirect_uri=__MAIN__/login/ssoLogin.as'">Sign In</a></p>"""

#: What the identity host's sign-in page does when the provider button is pressed.
REDIRECT = "location.href='__OTHER__/authorize?back=__IDP__/google/callback'"
POPUP = (
    "window.open('__OTHER__/authorize?back=__IDP__/popup/callback', 'gwin', "
    "'popup,width=480,height=640')"
)
BLOCKED = "document.getElementById('hint').textContent = 'the pop-up was blocked'"
#: A pop-up of a page that is NOT the provider's (the identity host's own third page).
FOREIGN = "window.open('__IDP__/popup/foreign', 'gwin', 'popup,width=480,height=640')"
#: A blank pop-up that is sent to a page that is not the provider's afterwards.
BLANK_FOREIGN = (
    "var w = window.open('about:blank', 'gwin', 'popup,width=480,height=640'); "
    "w.location.href = '__IDP__/popup/foreign'"
)
#: The provider button acts ONLY for a click a person could have made: a script's
#: ``el.click()`` is not trusted, and a pop-up needs the user activation a real click
#: gives.
TRUSTED = (
    "if (!event.isTrusted) { "
    "document.getElementById('hint').textContent = 'untrusted click'; return; } "
)

IDENTITY = """<h1>Sign in</h1>
<form onsubmit="return false">
<p><label>Email <input type=email name=email></label></p>
<p><button type=submit>Next</button>
<button type=button class="MuiButton-root">Sign in with QR code</button>
<button type=button class="MuiButton-root" id=g onclick="__TRUSTED____GO__"
 ><p style="pointer-events:none;margin:0">Sign in with Fakegle</p></button></p>
</form>
<p><a href="/signup2">Create account</a></p>
<p id=hint></p>
<iframe src="/recaptcha" width=300 height=80 title="reCAPTCHA"></iframe>
<iframe src="__OTHER__/o/oauth2/iframe#origin=__IDP__" style="display:none" width=0
 height=0 title="auth2"></iframe>
<script>
window.addEventListener('message', (e) => {
  if (e.origin === '__IDP__' && e.data && e.data.ticket) {
    location.href = '__MAIN__/login/ssoLogin.as?ticket=' + e.data.ticket;
  }
});
</script>"""

#: The same page as a React app draws it (a real seller portal, measured): at load only the
#: footer's four links, the rest some time later. The provider button is the Material UI
#: shape: a ``<button>`` with NO text of its own, a ``title``, no role and no
#: ``aria-label``, whose words sit in child ``<div>``s with ``pointer-events:none``.
LATE_IDENTITY = """<ul>
<li><a href="/terms">Terms and Conditions</a></li>
<li><a href="/privacy">Privacy Notice</a></li>
<li><a href="/notice">Notice</a></li>
<li><a href="/contact">Contact us</a></li>
</ul>
<div id=app></div>
<template id=drawn>
<h1>Sign in</h1>
<form onsubmit="return false">
<p><label>Email <input type=email name=email></label></p>
<p><button type=submit>Next</button>
<a href="/find-id">Find ID</a> <a href="/signup2">Create account</a>
<button type=button class="MuiButton-root">Sign in with QR code</button>
__BUTTON__</p>
</form>
<p id=hint></p>
__FRAME__
</template>
<script>
setTimeout(() => {
  document.getElementById('app').appendChild(
    document.getElementById('drawn').content.cloneNode(true));
}, __LATE_MS__);
window.addEventListener('message', (e) => {
  if (e.origin === '__IDP__' && e.data && e.data.ticket) {
    location.href = '__MAIN__/login/ssoLogin.as?ticket=' + e.data.ticket;
  }
});
</script>"""

LATE_BUTTON = """<button type="button" class="MuiButtonBase-root MuiButton-root MuiButton-contained"
 title="New Window Opens" data-log-id="signin-with-google" id=g onclick="__TRUSTED____GO__">
<div style="pointer-events:none"><div style="pointer-events:none">
<svg width=16 height=16><circle cx=8 cy=8 r=6></circle></svg></div>
<div style="pointer-events:none">Sign in with Fakegle</div></div></button>"""

#: A page that is slow to leave, as a real portal's can be (an unload handler that reports
#: to an analytics endpoint, a ``beforeunload`` guard on a half-filled form): the tab it
#: is in takes this long to go after Chrome is told to close it.
SLOW_LEAVE = """<script>
window.addEventListener('beforeunload', (e) => { e.preventDefault(); e.returnValue = ''; });
window.addEventListener('unload', () => {
  const t = Date.now(); while (Date.now() - t < __UNLOAD_MS__) {}
});
</script>"""

#: The three frames a real identity page adds as it draws, in the order it draws them: a
#: visible frame of ANOTHER SITE (``localhost`` is not the bed's ``127.0.0.1``, so Chrome
#: serves it from its own process, as it does a reCAPTCHA anchor), a HIDDEN frame on the
#: provider's own origin (its session-check iframe), and a hidden frame of the page's own
#: site whose page never arrives. A read into any of them may never be answered.
FRAMES = (
    '<iframe src="http://localhost:__IDPPORT__/recaptcha" width=256 height=60></iframe>'
    '<iframe src="__OTHER__/o/oauth2/iframe" style="display:none"></iframe>'
    '<iframe src="/hang" style="display:none"></iframe>'
)

#: The pages the late identity page links to, which a login must never ask for.
FOOTER_PATHS = ("/terms", "/privacy", "/notice", "/contact", "/find-id")

RECAPTCHA = """<div role=checkbox tabindex=0 style="padding:12px;cursor:pointer"
 onclick="fetch('/recaptcha/clicked')">I'm not a robot</div>"""

POPUP_DONE = """<p>Signing in</p><script>
window.opener.postMessage({ticket: '__TICKET__'}, '__IDP__'); window.close();
</script>"""


MODES = ("redirect", "popup", "blocked", "foreign", "blank_foreign")


class IdentitySite:
    """The site's own pages and the identity host's, with the tickets between them."""

    def __init__(
        self,
        mode: str = "redirect",
        late_s: float = 0.0,
        button: bool = True,
        unload_s: float = 0.0,
        hung_frame: bool = False,
    ) -> None:
        """``late_s`` > 0 serves the page as a React app draws it: the footer's links at
        load and the rest ``late_s`` seconds later, with the provider button among them
        only when ``button`` (else the drawn page has none, as a site's may not)."""
        assert mode in MODES, mode
        self.mode = mode
        self.late_s = late_s
        self.button = button
        self.unload_s = unload_s
        self.hung_frame = hung_frame
        #: set to let a request the page never gets an answer to go (the bed stops)
        self.release = threading.Event()
        self.tickets: set[str] = set()

    def _fill(self, body: str, bed) -> str:
        return (
            body.replace("__IDP__", bed.url("", identity=True))
            .replace("__OTHER__", bed.url("", other=True))
            .replace("__MAIN__", bed.url(""))
        )

    # ------------------------------------------------------------- the site

    def site_get(self, handler, bed, sub: str, signed_in: bool) -> bool:
        """Serve the site's page for ``sub``; ``False`` for one this site does not own
        (``whoami`` and ``grant`` are the bed's)."""
        if sub == "":
            if signed_in:
                handler._send(
                    200,
                    '<a href="/home">Seller home</a> <a href="/signout">Sign out</a>',
                    title="Seller",
                )
            else:
                handler._go("/login/signIn.as?returnURL=%2F")
        elif sub == "login/signIn.as":
            if signed_in:
                handler._go("/home")
            else:
                handler._send(200, self._fill(SIGN_IN, bed), title="Seller sign in")
        elif sub == "login/ssoLogin.as":
            ticket = dict(urllib.parse.parse_qsl(handler.path.partition("?")[2]))
            if ticket.get("ticket") in self.tickets:
                handler._go("/home", [handler._session(bed.shape)])
            else:
                handler._send(403, "no", title="Refused")
        elif sub == "home":
            if signed_in:
                handler._send(
                    200,
                    'HOME-SIGNED-IN <a href="/signout">Sign out</a>',
                    title="Home",
                )
            else:
                handler._go("/login/signIn.as")
        elif sub in ("signup", "login"):
            handler._send(200, "sign up", title="Sign up")
        else:
            return False
        return True

    # ------------------------------------------------------- the identity host

    def identity_get(self, handler, bed) -> None:
        path = handler.path.split("?")[0]
        query = dict(urllib.parse.parse_qsl(handler.path.partition("?")[2]))
        go = {
            "redirect": REDIRECT,
            "popup": POPUP,
            "blocked": BLOCKED,
            "foreign": FOREIGN,
            "blank_foreign": BLANK_FOREIGN,
        }[self.mode]
        if path == "/iam/oauth2/authorize":
            if self.late_s:
                page = LATE_IDENTITY.replace(
                    "__BUTTON__", LATE_BUTTON if self.button else ""
                ).replace("__LATE_MS__", str(int(self.late_s * 1000)))
                page = page.replace(
                    "__FRAME__",
                    FRAMES.replace(
                        "__IDPPORT__", str(bed.identity.server_port)
                    ).replace("__OTHER__", bed.url("", other=True))
                    if self.hung_frame
                    else "",
                )
            else:
                page = IDENTITY
            if self.unload_s:
                page += SLOW_LEAVE.replace(
                    "__UNLOAD_MS__", str(int(self.unload_s * 1000))
                )
            page = page.replace("__TRUSTED__", TRUSTED).replace("__GO__", go)
            page = self._fill(page, bed)
            return handler._send(200, page, title="Sign in")
        if path == "/hang":
            self.release.wait(120)  # the answer never comes (until the bed stops)
            return handler._send(200, "late", title="Late")
        if path == "/popup/foreign":
            return handler._send(
                200, "a page that is not the provider's", title="Other"
            )
        if path == "/recaptcha":
            return handler._send(200, RECAPTCHA, title="reCAPTCHA")
        if path in ("/google/callback", "/popup/callback"):
            if query.get("code") not in bed.provider.codes:
                return handler._send(403, "no", title="Refused")
            ticket = secrets.token_hex(8)
            self.tickets.add(ticket)
            if path == "/google/callback":
                target = f"{bed.url('/login/ssoLogin.as')}?ticket={ticket}"
                return handler._go(target)
            page = self._fill(POPUP_DONE.replace("__TICKET__", ticket), bed)
            return handler._send(200, page, title="Signed in")
        return handler._send(200, "ok", title="Identity")
