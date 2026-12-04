"""A sign-in form inside an iframe (T-22231): where it is read, and where it may be
typed. No browser: the tab is a script of CDP answers.

The real-Chrome counterpart is ``test_login_frames.py``. These pin the decisions one
by one: a frame another process serves is listed from its target and reached through
its own session, a form that sits in a frame the login does not allow is reported (with
the one command that allows it) and never typed into, and the confirmation says what
it saw.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from nodriver import cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import login_cause, login_flow, login_form

TOP = "https://partner.example.com/sign-in"
FRAME = "https://secure.example.com/identity/signin"
HOSTS = ["partner.example.com"]


def _command(command):
    step = next(command)
    command.close()
    return step["method"], step.get("params", {})


def _target(kind, target_id, parent, url):
    return SimpleNamespace(
        type_=kind, target_id=target_id, parent_frame_id=parent, url=url
    )


class FakeTab:
    """Answers the commands the frame code sends; records ``(method, session)``."""

    def __init__(self, targets=(), tree_children=()):
        self.targets = list(targets)
        self.children = list(tree_children)
        self.sent: list[tuple[str, str | None]] = []
        self.attached = 0
        self.dead: set[str] = set()

    async def send(self, command, sessionId=None):  # noqa: N803  PERMANENT(nodriver's own keyword)
        method, params = _command(command)
        self.sent.append((method, sessionId))
        if sessionId in self.dead:
            raise ProtocolException(
                {"code": -32001, "message": "Session with given id not found."}
            )
        if method == "Page.getFrameTree":
            kids = [
                SimpleNamespace(
                    frame=SimpleNamespace(id_=name, url=url), child_frames=None
                )
                for name, url in self.children
            ]
            return SimpleNamespace(
                frame=SimpleNamespace(id_="MAIN", url=TOP), child_frames=kids or None
            )
        if method == "Target.getTargets":
            return self.targets
        if method == "Target.attachToTarget":
            self.attached += 1
            return f"S-{params['targetId']}"
        if method == "Target.detachFromTarget":
            return None
        raise AssertionError(method)


# ----------------------------------------------------- listing the frames


async def test_a_frame_of_another_process_is_listed_after_the_frames_of_the_tree():
    tab = FakeTab(
        targets=[_target("iframe", "T1", "MAIN", FRAME)],
        tree_children=[("IN", "https://partner.example.com/x")],
    )
    ids = await login_form._frame_ids(tab)
    assert [str(i) for i in ids] == ["MAIN", "IN", "T1"]
    assert login_form.session_of(tab, "T1") == "S-T1"
    assert login_form.session_of(tab, "IN") is None
    assert login_form.session_of(tab, "MAIN") is None


async def test_only_a_direct_child_iframe_of_this_page_is_listed():
    tab = FakeTab(
        targets=[
            _target("iframe", "NESTED", "ELSEWHERE", FRAME),  # another page's frame
            _target("page", "OTHER", "", TOP),
            _target("service_worker", "SW", "", "https://x.example/sw.js"),
            _target("iframe", "T1", "MAIN", FRAME),
        ]
    )
    ids = await login_form._frame_ids(tab)
    assert [str(i) for i in ids] == ["MAIN", "T1"]
    assert tab.attached == 1


async def test_a_frame_is_attached_to_once_however_often_it_is_listed():
    tab = FakeTab(targets=[_target("iframe", "T1", "MAIN", FRAME)])
    for _ in range(4):
        await login_form._frame_ids(tab)
    assert tab.attached == 1


async def test_a_frame_that_went_away_is_forgotten_and_a_new_one_attached_to():
    tab = FakeTab(targets=[_target("iframe", "T1", "MAIN", FRAME)])
    await login_form._frame_ids(tab)
    tab.targets = [_target("iframe", "T2", "MAIN", FRAME)]
    await login_form._frame_ids(tab)
    assert login_form.session_of(tab, "T1") is None
    assert login_form.session_of(tab, "T2") == "S-T2"
    assert tab.attached == 2


async def test_a_frame_that_cannot_be_attached_to_reads_as_absent():
    tab = FakeTab(targets=[_target("iframe", "T1", "MAIN", FRAME)])
    real = tab.send

    async def refuse_attach(command, sessionId=None):  # noqa: N803  PERMANENT(nodriver's own keyword)
        if command.gi_code.co_name == "attach_to_target":
            command.close()
            raise ProtocolException({"code": -32000, "message": "no"})
        return await real(command, sessionId)

    tab.send = refuse_attach
    ids = await login_form._frame_ids(tab)
    assert [str(i) for i in ids] == ["MAIN"]


async def test_the_url_of_a_frame_of_another_process_is_its_targets():
    tab = FakeTab(targets=[_target("iframe", "T1", "MAIN", FRAME)])
    assert await login_form.remote_frame_url(tab, "T1") == FRAME
    assert await login_form.remote_frame_url(tab, "GONE") == ""


async def test_the_frames_are_counted_without_the_top_document():
    tab = FakeTab(
        targets=[_target("iframe", "T1", "MAIN", FRAME)],
        tree_children=[("IN", "https://partner.example.com/x")],
    )
    assert await login_form.frame_count(tab) == 2
    assert await login_form.frame_count(FakeTab()) == 0


# ------------------------------------------- reaching it through its session


async def test_a_command_for_a_remote_frame_goes_in_that_frames_session(monkeypatch):
    tab = FakeTab(targets=[_target("iframe", "T1", "MAIN", FRAME)])
    await login_form._frame_ids(tab)
    worlds = []

    async def frame_world(_tab, frame, session=None):
        worlds.append((str(frame), session))
        return cdp.runtime.ExecutionContextId(7)

    monkeypatch.setattr(login_form.page_natives, "frame_world", frame_world)
    tab.sent.clear()

    async def send(command, sessionId=None):  # noqa: N803  PERMANENT(nodriver's own keyword)
        method, _params = _command(command)
        tab.sent.append((method, sessionId))
        return SimpleNamespace(value={"password": True}), None

    tab.send = send
    answer = await login_form._evaluate(tab, "T1", "1", by_value=True)
    assert answer.value == {"password": True}
    assert worlds == [("T1", "S-T1")]
    assert tab.sent == [("Runtime.evaluate", "S-T1")]
    tab.sent.clear()
    await login_form._evaluate(tab, "MAIN", "1", by_value=True)
    assert tab.sent == [("Runtime.evaluate", None)]  # the page's own frame: no session


async def test_a_session_that_died_reads_as_a_frame_that_is_absent(monkeypatch):
    tab = FakeTab(targets=[_target("iframe", "T1", "MAIN", FRAME)])
    await login_form._frame_ids(tab)
    tab.dead.add("S-T1")

    async def frame_world(_tab, _frame, _session=None):
        return cdp.runtime.ExecutionContextId(7)

    monkeypatch.setattr(login_form.page_natives, "frame_world", frame_world)
    assert await login_form._evaluate(tab, "T1", "1", by_value=True) is None


async def test_a_remote_field_focuses_and_compares_in_its_own_session():
    sent = []

    class Tab:
        async def send(self, command, sessionId=None):  # noqa: N803  PERMANENT(nodriver's own keyword)
            method, params = _command(command)
            sent.append((method, params["objectId"], params.get("functionDeclaration")))
            assert sessionId == "S-1"
            return SimpleNamespace(value=True), None

    field = login_form.RemoteField(Tab(), "S-1", cdp.runtime.RemoteObjectId("OBJ"))

    class FocusTab(Tab):
        async def send(self, command, sessionId=None):  # noqa: N803  PERMANENT(nodriver's own keyword)
            method, params = _command(command)
            sent.append((method, params["objectId"], None))
            assert sessionId == "S-1"

    await login_form.RemoteField(
        FocusTab(), "S-1", cdp.runtime.RemoteObjectId("OBJ")
    ).focus()
    assert await field.apply("(e) => e.value.length === 3") is True
    assert sent == [
        ("DOM.focus", "OBJ", None),  # not the page's own focus(): see RemoteField.focus
        (
            "Runtime.callFunctionOn",
            "OBJ",
            "function() { return ((e) => e.value.length === 3)(this); }",
        ),
    ]
    assert await login_form.holds(field, 3) is True


async def test_clearing_detaches_what_was_attached_to(monkeypatch):
    tab = FakeTab(targets=[_target("iframe", "T1", "MAIN", FRAME)])
    await login_form._frame_ids(tab)

    async def evaluate(*_args, **_kwargs):
        return None

    monkeypatch.setattr(login_form, "_evaluate", evaluate)
    await login_form.clear_passwords(tab)
    assert ("Target.detachFromTarget", None) in tab.sent
    assert login_form.session_of(tab, "T1") is None


# ------------------------------------- a form in a frame the login does not allow


def _page(monkeypatch, frame_url, *, kind="password", in_frame=True, remote=False):
    """A tab on TOP with a form in a frame at ``frame_url`` (or in the page)."""
    tree = SimpleNamespace(
        frame=SimpleNamespace(id_="MAIN", url=TOP),
        child_frames=(
            []
            if remote
            else [
                SimpleNamespace(
                    frame=SimpleNamespace(id_="CHILD", url=frame_url), child_frames=None
                )
            ]
        ),
    )

    class Tab:
        async def send(self, _command):
            return tree

    async def find_field(_tab, wanted):
        assert wanted == kind
        return object(), ("CHILD" if in_frame else "MAIN")

    async def remote_url(_tab, _frame):
        return frame_url

    monkeypatch.setattr(login_form, "find_field", find_field)
    monkeypatch.setattr(login_form, "remote_frame_url", remote_url)
    return Tab()


STATE = {"username": False, "password": True, "otp": False}
ENTRY = {"login_url": TOP, "hosts": HOSTS, "site": "example.com"}


async def test_a_form_in_a_frame_on_a_host_not_allowed_says_so_and_how_to_allow_it(
    monkeypatch,
):
    login_flow._LABEL.set("newegg")
    login_flow._SITE.set("")
    tab = _page(monkeypatch, FRAME)
    outcome, detail = await login_flow._framed_elsewhere(tab, HOSTS, STATE)
    assert outcome == "needs_user"
    assert "the sign-in form is in a frame on secure.example.com" in detail
    assert "which this login does not allow" in detail
    assert "nothing was typed" in detail
    assert (
        "`stealthy login edit newegg --host partner.example.com "
        "--host secure.example.com`"
    ) in detail
    assert HOSTS == ["partner.example.com"]  # nothing was widened


async def test_a_frame_of_another_process_is_judged_by_its_targets_url(monkeypatch):
    login_flow._LABEL.set("newegg")
    login_flow._SITE.set("")
    tab = _page(monkeypatch, FRAME, remote=True)
    outcome, detail = await login_flow._framed_elsewhere(tab, HOSTS, STATE)
    assert outcome == "needs_user"
    assert "a frame on secure.example.com" in detail


async def test_the_command_names_every_host_because_host_replaces_them(monkeypatch):
    login_flow._LABEL.set("work")
    login_flow._SITE.set("")
    two = ["a.example.com", "partner.example.com"]
    tab = _page(monkeypatch, FRAME)
    _outcome, detail = await login_flow._framed_elsewhere(tab, [*two], STATE)
    assert "stealthy login edit work --host a.example.com " in detail
    assert detail.endswith("--host secure.example.com`")
    assert "--host partner.example.com" in detail


async def test_a_site_only_login_is_told_the_host_to_record_not_a_sign_in_page(
    monkeypatch,
):
    """T-23723: the command is `edit --host`, whatever the login is. It no longer hands
    a site-only login the page it is on as a `--login-url`."""
    login_flow._LABEL.set("shop")
    login_flow._SITE.set("example.com")
    tab = _page(monkeypatch, FRAME)
    hosts = [*login_flow.vault_site.default_hosts("example.com"), "partner.example.com"]
    _outcome, detail = await login_flow._framed_elsewhere(tab, hosts, STATE)
    assert "--login-url" not in detail
    assert detail.endswith(
        "`stealthy login edit shop --host example.com --host www.example.com "
        "--host partner.example.com --host secure.example.com`"
    )


HOSTILE_HOSTS = [
    "a$b.example.com",
    "a`b.example.com",
    "a;b.example.com",
    "A B.example.com",
    "a'b.example.com",
    'a"b.example.com',
    "a b;rm -rf.example.com",
    "$(touch${IFS}pwned).example.com",
]


@pytest.mark.parametrize("host", HOSTILE_HOSTS)
def test_a_host_with_shell_characters_gets_the_bare_command(host):
    """Chrome's host parser keeps ``$`` and backticks: the host is checked too, and a
    command is never built from one it would let through."""
    command = login_flow.vault_site.allow_command("shop", ["partner.example.com"], host)
    assert command == "stealthy login edit shop"


def test_the_command_is_built_from_hosts_only_never_from_a_page_address():
    """The command a person is told to run names hosts, so a page's query, fragment or
    path (which a page chooses) cannot reach it."""
    command = login_flow.vault_site.allow_command(
        "shop", ["example.com", "www.example.com"], "secure.example.com"
    )
    assert command == (
        "stealthy login edit shop --host example.com --host www.example.com "
        "--host secure.example.com"
    )
    assert "?" not in command and "#" not in command and "/" not in command


async def test_the_label_is_a_placeholder_when_none_is_known(monkeypatch):
    login_flow._LABEL.set("")
    tab = _page(monkeypatch, FRAME)
    _outcome, detail = await login_flow._framed_elsewhere(tab, HOSTS, STATE)
    assert "stealthy login edit LABEL --host" in detail


@pytest.mark.parametrize(
    ("why", "frame_url", "in_frame", "hosts"),
    [
        ("the form is in the page itself", FRAME, False, HOSTS),
        ("the frame's host is allowed", "https://partner.example.com/f", True, HOSTS),
        ("the page itself is not allowed", FRAME, True, ["elsewhere.example.org"]),
        (
            "adding the host would not help: http",
            "http://secure.example.com/f",
            True,
            HOSTS,
        ),
        (
            "adding the host would not help: a port",
            "https://secure.example.com:8443/f",
            True,
            HOSTS,
        ),
        ("a frame with no host", "about:blank", True, HOSTS),
    ],
)
async def test_everything_else_is_left_to_the_type_time_gate(
    monkeypatch, why, frame_url, in_frame, hosts
):
    tab = _page(monkeypatch, frame_url, in_frame=in_frame)
    assert await login_flow._framed_elsewhere(tab, hosts, STATE) is None, why


async def test_nothing_is_looked_for_when_no_field_will_be_typed(monkeypatch):
    async def never(*_args):
        raise AssertionError("looked for a field")

    monkeypatch.setattr(login_form, "find_field", never)
    none = {"username": False, "password": False, "otp": True}
    assert await login_flow._framed_elsewhere(object(), HOSTS, none) is None


async def test_the_username_step_is_the_field_asked_for_first(monkeypatch):
    tab = _page(monkeypatch, FRAME, kind="username")
    state = {"username": True, "password": False, "otp": False}
    outcome, detail = await login_flow._framed_elsewhere(tab, HOSTS, state)
    assert outcome == "needs_user"
    assert "secure.example.com" in detail


async def test_the_login_stops_there_and_types_nothing(monkeypatch):
    typed = []

    async def found(_tab, _entry, _hosts):
        return login_flow.login_discover.Found(STATE, TOP, TOP)

    async def framed(_tab, _hosts, _state):
        return ("needs_user", "the sign-in form is in a frame on secure.example.com")

    async def type_into(*_args):
        typed.append(1)
        return True

    monkeypatch.setattr(login_flow, "_find_form", found)
    monkeypatch.setattr(login_flow, "_framed_elsewhere", framed)
    monkeypatch.setattr(login_flow, "_type_into", type_into)
    entry = {**ENTRY, "username": "u", "password": "p"}
    outcome, detail = await login_flow._sealed_login(None, entry)
    assert outcome == "needs_user"
    assert "secure.example.com" in detail
    assert typed == []


# ------------------------------------------------ the gate at typing time


async def test_a_frame_of_another_process_is_gated_by_its_targets_url(monkeypatch):
    """``_type_into`` reads a frame's URL from the tree and, for one the tree does not
    hold, from its target: a host that is not allowed is refused whichever it is."""
    from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

    tree = SimpleNamespace(
        frame=SimpleNamespace(id_="MAIN", url=TOP), child_frames=None
    )

    class Tab:
        browser = object()

        async def send(self, _command):
            return tree

    async def clean(_browser):
        return None

    async def find_field(_tab, _kind):
        return object(), "T1"

    async def remote_url(_tab, _frame):
        return "https://evil.example.org/x"

    monkeypatch.setattr(login_flow.debug_port_guard, "verify_clean", clean)
    monkeypatch.setattr(login_form, "find_field", find_field)
    monkeypatch.setattr(login_form, "remote_frame_url", remote_url)
    with pytest.raises(ToolError) as caught:
        await login_flow._type_into(Tab(), "password", "secret-not-typed", HOSTS)
    assert "not on a host" in str(caught.value)
    assert "secret-not-typed" not in str(caught.value)


# ------------------------------------------- "no form was found" says what was there


def _survey(url, *, top=False, world=True, answer=None):
    return login_form.FrameSurvey(url, top, world, answer)


async def _no_field(monkeypatch, frames):
    from stealth_chrome_devtools_mcp.embedded import login_frames

    async def survey(_tab):
        return frames

    monkeypatch.setattr(login_form, "survey", survey)
    return await login_frames.no_field(object(), HOSTS, login_flow.origin_allowed)


async def test_no_form_found_says_what_each_frame_held(monkeypatch):
    detail = await _no_field(
        monkeypatch,
        [
            _survey(TOP, top=True, answer={"total": 0, "usable": {}, "hidden": {}}),
            _survey(
                FRAME,
                answer={
                    "total": 3,
                    "usable": {"username": 1},
                    "hidden": {"offscreen": 2},
                },
            ),
            _survey("https://partner.example.com/b", world=False),
            _survey("about:blank", answer={"error": "TypeError"}),
        ],
    )
    assert detail == (
        "no username or password field was found on the page (looked at: "
        "the page at https://partner.example.com/sign-in: 0 input(s); "
        "a frame at https://secure.example.com/identity/signin "
        "(a host this login does not allow): "
        "3 input(s); usable: 1 username; not usable: 2 offscreen; "
        "a frame at https://partner.example.com/b: it could not be read; "
        "a frame at about:blank (a host this login does not allow): reading it failed "
        "(TypeError))"
    )


async def test_a_form_under_a_dialog_is_named_so_the_reader_closes_it(monkeypatch):
    """L3: not "no field was found" (which sends a person to the login URL) but the
    dialog that covers the form, and what to do about it."""
    detail = await _no_field(
        monkeypatch,
        [
            _survey(
                TOP,
                top=True,
                answer={"total": 2, "usable": {}, "hidden": {"under-dialog": 2}},
            )
        ],
    )
    assert detail.startswith("a dialog is open over the page and covers its login form")
    assert "close it" in detail
    assert "not usable: 2 under-dialog" in detail
    # a usable field anywhere keeps the ordinary sentence
    detail = await _no_field(
        monkeypatch,
        [
            _survey(
                TOP,
                top=True,
                answer={"total": 2, "usable": {"username": 1}, "hidden": {}},
            ),
            _survey(
                FRAME, answer={"total": 1, "usable": {}, "hidden": {"under-dialog": 1}}
            ),
        ],
    )
    assert detail.startswith("no username or password field was found")


async def test_no_form_found_names_each_documents_title_timing_and_readings(
    monkeypatch,
):
    """Inside a login the detail says, per document, its path, its title, how long
    after it loaded it was read and after how many readings (T-22231): enough to tell
    an error page from a form that has not drawn yet. A title is page text: scrubbed."""
    from stealth_chrome_devtools_mcp.embedded import login_trace

    token = login_trace.start()
    try:
        login_trace.know(
            username="alice-the-user", password="hunter2-pw", show_username=False
        )
        login_trace.page(TOP, "doc-1")
        for _ in range(3):
            login_trace.fields({})
        detail = await _no_field(
            monkeypatch,
            [
                _survey(
                    TOP,
                    top=True,
                    answer={
                        "total": 0,
                        "title": "Error - alice-the-user hunter2-pw",
                        "usable": {},
                        "hidden": {},
                    },
                )
            ],
        )
    finally:
        login_trace.end(token)
    assert "the page at https://partner.example.com/sign-in (titled 'Error - " in detail
    assert "s after it loaded, reading 3): 0 input(s)" in detail
    assert "alice-the-user" not in detail
    assert "hunter2-pw" not in detail


async def test_no_form_found_with_a_tab_that_cannot_say_is_the_plain_sentence(
    monkeypatch,
):
    from stealth_chrome_devtools_mcp.embedded import login_frames

    async def boom(_tab):
        raise RuntimeError("no")

    monkeypatch.setattr(login_form, "survey", boom)
    assert (
        await login_frames.no_field(object(), HOSTS, login_flow.origin_allowed)
        == "no username or password field was found on the page"
    )


async def test_the_survey_never_carries_a_value_a_name_or_an_id():
    """The page-side script is the whole of what leaves the page: counts by kind and
    reason. Pinned on its text."""
    script = login_form._SURVEY_JS
    for forbidden in ("el.value", "el.id", "el.name", "innerText", "outerHTML", "href"):
        assert forbidden not in script.split("const out", 1)[1], forbidden


# ------------------- T-23723 review: no command that admits another domain's host

SITE_HOSTS = ["example.com", "www.example.com", "partner.example.com"]


async def test_a_site_only_login_is_not_handed_a_command_that_admits_another_domain(
    monkeypatch,
):
    """A form framed from another domain's host: no ready-made command (an agent or a
    person pasting ``next`` would admit a stranger), the host named, and the generic
    form of the command, which is a person's decision."""
    login_flow._LABEL.set("shop")
    login_flow._SITE.set("example.com")
    tab = _page(monkeypatch, "https://login.other-domain.test/signin")
    token = login_flow.login_trace.start("shop")
    try:
        outcome, detail = await login_flow._framed_elsewhere(tab, SITE_HOSTS, STATE)
        fixed = login_cause.fix("host_not_allowed", "shop", detail)
    finally:
        login_flow.login_trace.end(token)
    assert outcome == "needs_user"
    assert detail == (
        "the sign-in form is in a frame on login.other-domain.test, which this login "
        "does not allow, so nothing was typed; it is not a host of example.com, so no "
        "ready-made command is offered: allowing another domain's host is a decision "
        "for a person, who can run `stealthy login edit shop --host example.com "
        "--host www.example.com --host partner.example.com --host HOST` naming it"
    )
    assert "--host login.other-domain.test" not in detail
    assert login_cause.of(outcome, detail) == "host_not_allowed"
    assert fixed == "`stealthy login why shop`"  # no command of its own to carry


async def test_a_site_only_login_keeps_its_command_for_a_frame_host_of_the_site(
    monkeypatch,
):
    login_flow._LABEL.set("shop")
    login_flow._SITE.set("example.com")
    tab = _page(monkeypatch, FRAME)  # secure.example.com
    outcome, detail = await login_flow._framed_elsewhere(tab, SITE_HOSTS, STATE)
    assert outcome == "needs_user"
    assert "if that is this site's own host, a person can allow it with " in detail
    assert detail.endswith(
        "`stealthy login edit shop --host example.com --host www.example.com "
        "--host partner.example.com --host secure.example.com`"
    )


async def test_a_login_with_exact_hosts_is_told_what_it_always_was(monkeypatch):
    """No site (a login with a sign-in page): the frame host gets the command, with no
    caveat added to the sentence."""
    login_flow._LABEL.set("newegg")
    login_flow._SITE.set("")
    tab = _page(monkeypatch, "https://login.other-domain.test/signin")
    _outcome, detail = await login_flow._framed_elsewhere(tab, HOSTS, STATE)
    assert "a person can allow it with `stealthy login edit newegg --host " in detail
    assert "if that is this site's own host" not in detail


def test_the_action_of_a_form_on_another_domain_gets_no_ready_made_command():
    gate = login_flow.login_frames.Gate(
        SITE_HOSTS,
        "shop",
        login_flow.url_in,
        login_flow.origin_allowed,
        login_flow.land,
        "example.com",
    )
    clause = login_flow.login_frames._refused(
        gate, "the form's action", "https://pay.other-domain.test/post"
    )
    assert "not a host of example.com" in clause
    assert "--host pay.other-domain.test" not in clause
    own = login_flow.login_frames._refused(
        gate, "the form's action", "https://pay.example.com/post"
    )
    assert own.endswith("--host partner.example.com --host pay.example.com`")


# ---------- T-23723 review round 2: an unknown site fails closed, and `run` sets it


def _through_run(monkeypatch, entry, frame_url):
    """``login_flow.run`` with everything that touches Chrome replaced, and the sealed
    step reduced to the gate's own check of a frame at ``frame_url``: what is real is
    what ``_run`` hands the gate (its label and site) and how ``run`` words the answer.
    Nothing here sets ``_LABEL`` or ``_SITE``."""
    import contextlib

    from stealth_chrome_devtools_mcp.embedded import (
        debug_port_guard,
        login_launch,
        login_seal,
        vault_site,
        vault_store,
    )

    seen = {}

    async def nothing(*_args):
        return None

    async def closed(*_args):
        return True

    @contextlib.asynccontextmanager
    async def watch(_browser):
        yield

    async def sealed(_tab, stored):
        hosts = vault_site.hosts_of(stored)
        seen["site"] = login_flow._gate(hosts).site
        tab = _page(monkeypatch, frame_url)
        return await login_flow._framed_elsewhere(tab, hosts, STATE)

    monkeypatch.setattr(vault_store, "entry", lambda _label: entry)
    monkeypatch.setattr(vault_store, "audit", lambda *_a, **_k: None)
    monkeypatch.setattr(login_launch, "check", nothing)
    monkeypatch.setattr(login_flow, "_open_sealed_tab", nothing)
    monkeypatch.setattr(login_flow, "_sealed_login", sealed)
    monkeypatch.setattr(login_flow, "_finish", closed)
    monkeypatch.setattr(login_seal, "begin", lambda *_a: None)
    monkeypatch.setattr(debug_port_guard, "watch", watch)
    monkeypatch.setattr(debug_port_guard, "closed_windows", lambda _b: 0)

    class Manager:
        async def get_instance(self, _instance_id):
            return {
                "browser": type("B", (), {"config": type("C", (), {"port": 9})()})(),
                "options": None,
            }

    async def go():
        return await login_flow.run(Manager(), "inst-1", "shop", "agent"), seen

    return go()


def _fresh(coro):
    """Run ``coro`` with every context variable at its default, as in a process where
    nothing has set them."""
    import asyncio
    import contextvars

    return asyncio.get_running_loop().create_task(coro, context=contextvars.Context())


async def test_run_gives_a_site_only_login_its_site_so_a_foreign_frame_gets_no_command(
    monkeypatch,
):
    entry = {"kind": "password", "site": "example.com", "frozen": None}
    entry["hosts"] = SITE_HOSTS
    other, seen = await _fresh(
        _through_run(monkeypatch, entry, "https://login.other-domain.test/signin")
    )
    assert seen["site"] == "example.com"
    assert other["outcome"] == "needs_user"
    assert "not a host of example.com, so no ready-made command" in other["detail"]
    assert "--host login.other-domain.test" not in other["detail"]
    assert other["next"] == "`stealthy login why shop`"


async def test_run_gives_a_site_only_login_the_command_for_a_frame_host_of_its_site(
    monkeypatch,
):
    """The other half of the pin above, and the one a deleted ``_SITE.set`` turns red:
    with the site unknown, not even a host of the site is handed a command."""
    entry = {"kind": "password", "site": "example.com", "frozen": None}
    entry["hosts"] = SITE_HOSTS
    own, _seen = await _fresh(_through_run(monkeypatch, entry, FRAME))
    assert (
        "if that is this site's own host, a person can allow it with" in own["detail"]
    )
    assert own["next"].endswith("--host partner.example.com --host secure.example.com`")


async def test_run_tells_a_login_with_a_sign_in_page_that_its_hosts_are_exact(
    monkeypatch,
):
    entry = {
        "kind": "password",
        "site": "example.com",
        "login_url": "https://partner.example.com/sign-in",
        "hosts": HOSTS,
        "frozen": None,
    }
    result, seen = await _fresh(
        _through_run(monkeypatch, entry, "https://login.other-domain.test/signin")
    )
    assert seen["site"] == ""
    assert "--host login.other-domain.test" in result["next"]


async def test_a_gate_whose_site_is_unknown_offers_no_command_for_any_host():
    """Nothing set ``_SITE`` (a path that does not go through ``_run``): the answer is
    the refusal without a command, for another domain's host and for a host of the
    site alike, and it says the site is not known."""

    async def unset():
        assert login_flow._SITE.get() is None
        gate = login_flow._gate(SITE_HOSTS)
        assert gate.site is None
        return [
            login_flow.login_frames.moved_to(gate, "https://accounts.example.com/x"),
            login_flow.login_frames.moved_to(gate, "https://pay.other-domain.test/x"),
            login_flow.login_frames._refused(
                gate, "the form's action", "https://pay.example.com/post"
            ),
        ]

    [own, other, action] = await _fresh(unset())
    for _outcome, detail in (own, other):
        assert "this login's site is not known, so no ready-made command" in detail
        assert "--host accounts.example.com" not in detail
        assert "--host pay.other-domain.test" not in detail
    assert "this login's site is not known" in action
    assert "--host pay.example.com" not in action
    # and the default of the answer itself, with no site given, is the same refusal
    _o, bare = login_flow.login_frames.not_allowed("shop", SITE_HOSTS, "evil.test")
    assert "--host evil.test" not in bare
