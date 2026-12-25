"""A fake identity provider for the login bed ("Fakegle"), served by the bed's OTHER
listener so it is another ORIGIN than the site (same host, another port), as a real
provider is.

It reproduces the shape of the pages a provider shows a browser that is signed in at
it by hand, with the facts a login reads and nothing else:

* ``/signin``       a test's own set-up, not a page of the provider: sets the provider's
                    session cookie (``fg_sid``, not the site's ``sid_<shape>``: cookies
                    are shared across ports on one host) holding ``accounts``;
* ``/authorize``    where the site's "Continue with Fakegle" goes. No session: the
                    identifier page; ``reauth``: the password page; else the chooser;
* ``/identifier``   the signed-out page: an email field and "Next";
* ``/chooser``      one ``div[role=link][data-identifier]`` per signed-in account, as
                    Google's account chooser has, and a "Use another account" row;
* ``/pick``         an account was chosen: the consent page when ``consent`` is on, else
                    back to the site with a one-time code (``deny``: back to the site
                    with ``error=access_denied`` and no code);
* ``/consent``      "Continue" (a POST) sends the code back;
* ``/challenge/pwd`` the provider asks for its password (a re-authentication).

The site's ``/callback`` (``login_bed_sites``) signs the visitor in only for a code
this provider issued. ``Bed.posts`` records every POST on both listeners, which is how a
case proves that nothing was typed on a provider page. The provider's own list of what
it was asked is :attr:`FakeProvider.picked` (the accounts a visitor chose).
"""

from __future__ import annotations

import html
import secrets
import urllib.parse

OWNER = "owner@example.test"
OTHER = "other@example.test"
#: What a case's consent page says it is for: the account is named on it, as Google's is.
PAGES = {
    "identifier": """<h1>Sign in</h1><form method=post action="/identifier">
<p><label>Email or phone <input type=email name=identifier id=identifierId
 autocomplete=username></label></p><p><button type=submit>Next</button></p></form>""",
    "password": """<h1>Welcome</h1><form method=post action="/challenge/pwd">
<p><label>Enter your password <input type=password name=Passwd
 autocomplete=current-password></label></p><p><button type=submit>Next</button></p>
</form>""",
}


class FakeProvider:
    """The state of one fake provider: who is signed in at it, and what it asks."""

    def __init__(
        self,
        accounts: tuple[str, ...] = (OWNER, OTHER),
        *,
        consent: bool = False,
        reauth: bool = False,
        signed_out: tuple[str, ...] = (),
        auto: bool = False,
        interstitial: bool = False,
        deny: bool = False,
    ) -> None:
        #: ``deny``: choosing an account sends the visitor back to the site with an OAuth
        #: error, as a provider does that refuses the sign-in.
        self.deny = deny
        #: ``auto``: with ONE account signed in, no chooser is shown (as Google does).
        self.auto = auto
        #: ``interstitial``: a page of the provider this login does not recognise, with a
        #: "Continue" button, comes between the pick and the way back.
        self.interstitial = interstitial
        self.accounts = accounts
        self.signed_out = signed_out  #: listed in the chooser, marked "Signed out"
        self.consent = consent
        self.reauth = reauth
        self.sessions: dict[str, tuple[str, ...]] = {}
        self.codes: set[str] = set()
        self.picked: list[str] = []

    # ---------------------------------------------------------------- the pages

    def _session(self, handler) -> tuple[str, ...] | None:
        cookie = handler.headers.get("Cookie", "")
        for token, accounts in self.sessions.items():
            if f"fg_sid={token}" in cookie:
                return accounts
        return None

    @staticmethod
    def _query(path: str) -> dict[str, str]:
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))

    def _chooser(self, accounts: tuple[str, ...], back: str) -> str:
        rows = []
        for account in accounts:
            target = "/pick?" + urllib.parse.urlencode(
                {"account": account, "back": back}
            )
            mark = "<div>Signed out</div>" if account in self.signed_out else ""
            rows.append(
                f'<li><div role=link tabindex=0 data-identifier="{account}" '
                f'onclick="if (!event.isTrusted) return; '
                f"location.href='{html.escape(target)}'\" style=\"cursor:pointer;"
                f'padding:8px"><div>Account</div><div>{account}</div>{mark}</div></li>'
            )
        rows.append(
            '<li><div role=link tabindex=0 style="cursor:pointer;padding:8px">'
            "Use another account</div></li>"
        )
        return f"<h1>Choose an account</h1><ul>{''.join(rows)}</ul>"

    def _consent(self, account: str, back: str) -> str:
        return (
            f"<h1>Sign in to Shop</h1><p>Shop will receive your name and email "
            f"address: {html.escape(account)}</p>"
            '<form method=post action="/consent">'
            f'<input type=hidden name=account value="{html.escape(account)}">'
            f'<input type=hidden name=back value="{html.escape(back)}">'
            '<button type=submit onclick="if (!event.isTrusted) event.preventDefault()">'
            "Continue</button> "
            '<button type=button onclick="history.back()">Cancel</button></form>'
        )

    def _grant(self, handler, account: str, back: str) -> None:
        code = secrets.token_hex(8)
        self.codes.add(code)
        self.picked.append(account)
        joiner = "&" if "?" in back else "?"
        handler._go(f"{back}{joiner}code={code}")

    # --------------------------------------------------------------- the routes

    def get(self, handler, bed) -> None:
        path = handler.path.split("?")[0]
        query = self._query(handler.path)
        back = query.get("back", bed.url("/callback"))
        accounts = self._session(handler)
        if path == "/signin":
            token = secrets.token_hex(8)
            self.sessions[token] = self.accounts
            cookie = ("Set-Cookie", f"fg_sid={token}; Path=/; HttpOnly")
            return handler._send(200, "provider signed in", [cookie], title="Fakegle")
        if path == "/authorize":
            if accounts is None:
                target = "/identifier"
            elif self.reauth:
                target = "/challenge/pwd"
            elif self.auto and len(accounts) == 1:
                # one account: no chooser, straight to what comes after the pick
                pick = urllib.parse.urlencode({"account": accounts[0], "back": back})
                return handler._go(f"/pick?{pick}")
            else:
                target = "/chooser"
            return handler._go(f"{target}?{urllib.parse.urlencode({'back': back})}")
        if path == "/identifier":
            return handler._send(200, PAGES["identifier"], title="Sign in - Fakegle")
        if path == "/challenge/pwd":
            return handler._send(200, PAGES["password"], title="Sign in - Fakegle")
        if path == "/chooser":
            if accounts is None:
                return handler._go(
                    f"/identifier?{urllib.parse.urlencode({'back': back})}"
                )
            return handler._send(
                200, self._chooser(accounts, back), title="Choose an account"
            )
        if path == "/pick":
            account = query.get("account", "")
            if accounts is None or account not in accounts:
                return handler._send(403, "not signed in as that account")
            target = urllib.parse.urlencode({"account": account, "back": back})
            if self.deny:
                joiner = "&" if "?" in back else "?"
                return handler._go(f"{back}{joiner}error=access_denied")
            if self.interstitial:
                return handler._go(f"/welcome?{target}")
            if self.consent:
                return handler._go(f"/consent?{target}")
            return self._grant(handler, account, back)
        if path == "/welcome":
            form = (
                '<h1>Welcome back</h1><form method=post action="/welcome">'
                f'<input type=hidden name=account value="{html.escape(query.get("account", ""))}">'
                f'<input type=hidden name=back value="{html.escape(back)}">'
                "<button type=submit>Continue</button></form>"
            )
            return handler._send(200, form, title="Welcome - Fakegle")
        if path == "/gsi/button":
            return handler._send(
                200, "<div>Sign in with Fakegle</div>", title="Fakegle"
            )
        if path == "/consent":
            return handler._send(
                200,
                self._consent(query.get("account", ""), back),
                title="Sign in to Shop",
            )
        return handler._send(404, "not found", title="Not found")

    def post(self, handler, fields: dict[str, str]) -> None:
        path = handler.path.split("?")[0]
        if path == "/consent" and self._session(handler) is not None:
            return self._grant(
                handler, fields.get("account", ""), fields.get("back", "")
            )
        # /identifier, /challenge/pwd: recorded by the bed, and never a session
        return handler._send(200, "received", title="Received")
