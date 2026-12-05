"""The form-action check names the control Enter really uses (T-24770).

The sealed login types a password and presses Enter, and before that asks
``login_form.form_action`` where the form will send it. The browser's implicit
submission clicks the form's DEFAULT BUTTON: the first submit control, in tree order,
whose form OWNER is that form (nested in it, or tied to it by ``form=``). The check
read the controls NESTED in the form instead, so a button outside the form and tied to
it, or a nested button that belongs to another form, made it name the wrong
destination. Real Chrome, local pages: each page is submitted by a real Enter in its
password field and the server records where the request went.
"""

from __future__ import annotations

import asyncio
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
    login_form,
    login_form_action,
    text_entry,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime

pytestmark = [integration_pytestmark(), pytest.mark.timeout(300)]

#: A one-pixel image, so an ``<input type=image>`` is a real, paintable control.
PIXEL = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
FIELDS = (
    "<input id=u name=u autocomplete=username>"
    "<input id=pw type=password name=pw autocomplete=current-password>"
)


#: Members of a form that a field of that name shadows, and that the search for the
#: field, the gate and the walk read off a form or an element that may be one
#: (``parentElement`` hangs the old script, so a bounded test of its own has it).
SHADOWS = [
    "action", "method", "target", "elements", "length", "id", "name", "submit",
    "requestSubmit", "getAttribute", "hasAttribute", "querySelectorAll",
    "getBoundingClientRect", "inert",
]  # fmt: skip


def _page(
    inside="", before="", after="", fields=FIELDS, form="id=f", action='action="/plain"'
):
    return f"{before}<form {form} {action} method=post>{fields}{inside}</form>{after}"


#: name -> (page, the path Chrome's Enter posts to, or ``None`` when it posts nothing).
#: What Chrome does is asserted in the test (measured: the HTML rule, the default
#: button is the first submit control in tree order that the form owns, and nothing is
#: sent when that button is disabled); ``form_action`` must name the same path, and for
#: a disabled default button the one it would send to (``SAYS``).
CASES = {
    # a button the form nests, with a formaction of its own
    "nested-own": (_page('<button formaction="/right">go</button>'), "/right"),
    "nested-no-formaction": (_page("<button>go</button>"), "/plain"),
    "no-submit-control": (
        _page(fields="<input id=pw type=password name=pw>"),
        "/plain",
    ),
    # shape 1: the form's own default button is OUTSIDE it, tied by form=
    "outside-only": (
        _page(after='<button form=f formaction="/elsewhere">go</button>'),
        "/elsewhere",
    ),
    "outside-no-formaction": (_page(after="<button form=f>go</button>"), "/plain"),
    "outside-image-only": (
        _page(after=f'<input type=image src="{PIXEL}" form=f formaction="/elsewhere">'),
        "/elsewhere",
    ),
    "outside-submit-input-only": (
        _page(after='<input type=submit value=go form=f formaction="/elsewhere">'),
        "/elsewhere",
    ),
    # shape 2: a nested button that another form owns, before the form's own
    "foreign-nested-first": (
        _page(
            '<button form=g formaction="/wrong">x</button>'
            '<button formaction="/right">go</button>',
            before='<form id=g action="/other" method=post></form>',
        ),
        "/right",
    ),
    "foreign-input-nested-first": (
        _page(
            '<input type=submit form=g formaction="/wrong">'
            '<button formaction="/right">go</button>',
            before='<form id=g action="/other" method=post></form>',
        ),
        "/right",
    ),
    # a nested button whose form= names no form: it has no owner at all
    "ownerless-nested-first": (
        _page(
            '<button form=nope formaction="/orphan">x</button>'
            '<button formaction="/right">go</button>'
        ),
        "/right",
    ),
    # tree order: an owned button BEFORE the form counts first, one after it last
    "owned-before-form-wins": (
        _page(
            '<button formaction="/inner">go</button>',
            before='<button form=f formaction="/outside-first">x</button>',
        ),
        "/outside-first",
    ),
    "owned-after-form-loses": (
        _page(
            '<button formaction="/inner">go</button>',
            after='<button form=f formaction="/outside-last">x</button>',
        ),
        "/inner",
    ),
    # what is not a submit control is never the default button
    "button-type-button-first": (
        _page(
            '<button type=button formaction="/not-submit">x</button>'
            '<button formaction="/right">go</button>'
        ),
        "/right",
    ),
    "button-type-reset-first": (
        _page(
            '<button type=reset formaction="/not-submit">x</button>'
            '<button formaction="/right">go</button>'
        ),
        "/right",
    ),
    "button-unknown-type-first": (
        _page(
            '<button type=bogus formaction="/bogus">x</button>'
            '<button type=submit formaction="/typed">go</button>'
        ),
        "/bogus",
    ),
    "input-button-first": (
        _page(
            '<input type=button value=x formaction="/not-submit">'
            '<button formaction="/right">go</button>'
        ),
        "/right",
    ),
    # an image input is a submit control, and the first one when it comes first
    "image-first": (
        _page(
            f'<input type=image src="{PIXEL}" formaction="/image-first">'
            '<button formaction="/second">go</button>'
        ),
        "/image-first",
    ),
    # the default button is the first submit control, whatever it looks like
    "hidden-first": (
        _page(
            '<button style="display:none" formaction="/hidden-first">x</button>'
            '<button formaction="/second">go</button>'
        ),
        "/hidden-first",
    ),
    "disabled-first": (
        _page(
            '<button disabled formaction="/disabled">x</button>'
            '<button formaction="/second">go</button>'
        ),
        None,
    ),
    "disabled-outside-first": (
        _page(
            '<button formaction="/inner">go</button>',
            before='<button disabled form=f formaction="/disabled">x</button>',
        ),
        None,
    ),
    # a formaction that is present and empty is the document's own address
    "empty-formaction": (
        _page('<button formaction="">go</button>'),
        "/empty-formaction",
    ),
    # the method and target do not change where the request goes
    "formmethod-get": (
        _page('<button formmethod=get formaction="/get-dest">go</button>'),
        "/get-dest",
    ),
    "formtarget-blank": (
        _page('<button formtarget=_blank formaction="/blank-dest">go</button>'),
        "/blank-dest",
    ),
    # a password field tied to a form by form= from outside it
    "field-tied-by-form-attr": (
        _page(
            '<button formaction="/right">go</button>',
            after="<input id=pw type=password name=pw form=f>",
            fields="<input id=u name=u autocomplete=username>",
        ),
        "/right",
    ),
    # a field named like a member of the form shadows it, in every world: the action
    # is read through the interface (T-24770)
    "clobber-name-action": (
        _page(
            "<input name=action value=x><button>go</button>",
            action='action="/evil-dest"',
        ),
        "/evil-dest",
    ),
    "clobber-id-action": (
        _page("<input id=action><button>go</button>", action='action="/evil-dest"'),
        "/evil-dest",
    ),
    "clobber-tied-from-outside": (
        _page(
            "<button>go</button>",
            after="<input name=action form=f>",
            action='action="/evil-dest"',
        ),
        "/evil-dest",
    ),
    "clobber-every-member": (
        _page(
            "".join(f"<input name={name}>" for name in SHADOWS) + "<button>go</button>",
            action='action="/evil-dest"',
        ),
        "/evil-dest",
    ),
    # where the browser sends when the action is absent, empty or relative
    "no-action-attribute": (
        _page("<button>go</button>", action=""),
        "/no-action-attribute",
    ),
    "empty-action-attribute": (
        _page("<button>go</button>", action='action=""'),
        "/empty-action-attribute",
    ),
    "clobbered-absent-action": (
        _page("<input name=action><button>go</button>", action=""),
        "/clobbered-absent-action",
    ),
    "base-href-relative-action": (
        _page(
            "<button>go</button>", before='<base href="/base/">', action='action="rel"'
        ),
        "/base/rel",
    ),
    "base-href-relative-formaction": (
        _page('<button formaction="btn">go</button>', before='<base href="/base/">'),
        "/base/btn",
    ),
    "base-href-clobbered-action": (
        _page(
            "<input name=action><button>go</button>",
            before='<base href="/base/">',
            action='action="rel"',
        ),
        "/base/rel",
    ),
}
#: Where Chrome sends nothing the check names the DEFAULT button's destination anyway:
#: a page that enables it later sends there, and no later button is the default.
SAYS = {"disabled-first": "/disabled", "disabled-outside-first": "/disabled"}
PAGES = {f"/{name}": page for name, (page, _expected) in CASES.items()}
#: Two password fields. The first form nests a visible submit button that ANOTHER form
#: owns; the second form's own submit button is outside it, tied by form=. The field of
#: the form whose OWN button a person can see is the likelier real one.
PAGES["/sort-by-owned-button"] = (
    '<form id=a action="/a" method=post><input id=pwa type=password>'
    "<button form=c>nested, not this form's</button></form>"
    '<form id=b action="/b" method=post><input id=pwb type=password></form>'
    '<form id=c action="/c" method=post></form>'
    "<button form=b>Sign in</button>"
)


class Recorder(http.server.ThreadingHTTPServer):
    requests: list[tuple[str, str, str]]


@pytest.fixture(scope="module")
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def _reply(self, status, body=""):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def _record(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            path = urllib.parse.urlsplit(self.path).path
            if path == "/favicon.ico":  # the browser's own, never a form's
                self._reply(404)
            else:
                self.server.requests.append((self.command, self.headers["Host"], path))
                self._reply(200, "<html><body>received</body></html>")

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path in PAGES:
                self._reply(200, PAGES[path])
            else:
                self._record()

        def do_POST(self):
            self._record()

        def log_message(self, *args):
            return

    server = Recorder(("127.0.0.1", 0), Handler)
    server.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@contextlib.asynccontextmanager
async def _browser(tmp_path):
    spawn, close = get_fn("spawn_browser"), get_fn("close_instance")
    spawned = await spawn(
        headless=True,
        user_data_dir=str(tmp_path / "login-form-action"),
        **sandbox_kwargs(),
    )
    iid = spawned["instance_id"]
    try:
        yield iid
    finally:
        await close(instance_id=iid)


#: How long to wait for a request after Enter before saying none came.
SETTLE_S = 2.5


async def _enter(site, iid, path):
    """Load ``path``, ask ``form_action``, press a real Enter in the password field,
    and answer ``(form_action URL or None, where the request went or None)``."""
    await get_fn("navigate")(
        instance_id=iid, url=f"http://127.0.0.1:{site.server_port}{path}"
    )
    tab = await runtime.browser_manager.get_tab(iid)
    assert tab is not None
    found = await login_form.find_field(tab, "password")
    said = "(no password field found)"
    if found is not None:
        try:
            said = await login_form_action.form_action(tab, "password", found[1])
        except login_form_action.FormActionUnreadableError:
            said = "(unreadable)"
    site.requests.clear()
    await tab.evaluate(
        "(() => { const p = document.getElementById('pw'); p.value = 'fake-pw'; "
        "p.focus(); })()"
    )
    await text_entry.press_enter(tab)
    for _ in range(int(SETTLE_S / 0.1)):
        if site.requests:
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.2)
    went = None
    if site.requests:
        (_method, host, target), *rest = site.requests
        assert not rest, f"{path}: more than one request {site.requests}"
        went = f"http://{host}{target}"
    return said, went


async def _run(site, tmp_path):
    base = f"http://127.0.0.1:{site.server_port}"
    rows = []
    async with _browser(tmp_path) as iid:
        for name, (_page_html, went) in CASES.items():
            said, did = await _enter(site, iid, f"/{name}")
            want = SAYS.get(name, went)
            rows.append(
                (
                    name,
                    None if said is None else said.removeprefix(base),
                    None if did is None else did.removeprefix(base),
                    went,
                    want,
                )
            )
    return rows


async def test_form_action_names_where_a_real_enter_posts(site, tmp_path):
    rows = await _run(site, tmp_path)
    print()
    for name, said, did, _went, _want in rows:
        print(f"TABLE {name:30} said={said!s:22} chrome posted={did!s}")
    # the pages say what they say about Chrome: if these fail, the case is wrong
    assert [(n, d) for n, _s, d, w, _x in rows if d != w] == []
    # and the check names what Chrome did (or, for a disabled default, would do)
    assert [(n, s, x) for n, s, _d, _w, x in rows if s != x] == []


async def test_the_password_field_of_the_form_with_its_own_visible_submit_ranks_first(
    site, tmp_path
):
    async with _browser(tmp_path) as iid:
        await get_fn("navigate")(
            instance_id=iid,
            url=f"http://127.0.0.1:{site.server_port}/sort-by-owned-button",
        )
        tab = await runtime.browser_manager.get_tab(iid)
        assert tab is not None
        found = await login_form.find_field(tab, "password")
        assert found is not None
        assert await found[0].apply("(e) => e.id") == "pwb"
