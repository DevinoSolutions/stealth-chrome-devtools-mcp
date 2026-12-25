"""A captcha checkbox IN the page and the user's rules file, with no browser.

The phrase matcher (``captcha_checkbox.is_human_check``), the rules file
(``captcha_rules``), and the clicker's treatment of the boxes the page-side script
reports: which is clicked, which never is, and what ``state`` its click ends in.
The script itself, in real Chrome, is ``tests/test_captcha_checkbox_integration.py``'s.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from nodriver.core.connection import ProtocolException

from fakes import FakeBrowser, FakeBrowserManager, fake_instance
from stealth_chrome_devtools_mcp.embedded import (
    backend_registry,
    captcha_checkbox,
    captcha_clicker,
    captcha_rules,
)
from stealth_chrome_devtools_mcp.embedded.captcha_clicker import (
    FIRST_CLICK_AGE,
    RETRY_AFTER,
    CaptchaMonitor,
)
from test_captcha_clicker import (
    RECAPTCHA_BFRAME,
    CaptchaTab,
    _chrome_node,
    frame,
    presses,
    scans,
    until,
)

BOX = {
    "id": "tk1:1",
    "x": 100.0,
    "y": 200.0,
    "w": 24.0,
    "h": 24.0,
    "checked": False,
    "names": ["I'm not a robot - Click to verify you are human"],
    "href": "https://site.test/login?next=%2Fhome#top",
}


def box(**changes):
    return {**BOX, **changes}


async def first_click(monitor):
    """The first click record: it is written once the press has returned, a moment
    after the press reached the tab."""
    await until(lambda: monitor.status("i1")["clicks"])
    return monitor.status("i1")["clicks"][0]


@pytest.fixture()
def monitor():
    fresh = CaptchaMonitor(interval=0.01)
    yield fresh
    for instance_id in list(fresh._monitors):
        fresh.cleanup(instance_id)


@pytest.fixture(autouse=True)
def _quick(monkeypatch, tmp_path):
    """No waiting on the clock unless a test asks for it; a state dir of its own."""
    for kind in FIRST_CLICK_AGE:
        monkeypatch.setitem(FIRST_CLICK_AGE, kind, 0.0)
        monkeypatch.setitem(RETRY_AFTER, kind, 60.0)
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 0.02)
    monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01)
    monkeypatch.setattr(captcha_clicker, "PARK_POLL", 0.02, raising=False)
    monkeypatch.setattr(backend_registry, "STATE_DIR", tmp_path)
    monkeypatch.setattr(captcha_rules, "book", captcha_rules.RuleBook())
    monkeypatch.setattr(captcha_checkbox, "_reported", set())
    monkeypatch.setattr(captcha_checkbox, "_banned", set())


def manager_with(tab):
    tab.peers = [tab]
    return FakeBrowserManager(
        instances=[fake_instance("i1")],
        tabs={"i1": tab},
        browsers={"i1": FakeBrowser(tabs=[tab])},
    )


class TestPhrases:
    @pytest.mark.parametrize(
        "name",
        [
            "I'm not a robot",
            "I\u2019m not a robot",  # curly apostrophe, as a site's typography has it
            "I\u2018m not a robot",
            "I am not a robot",
            "  I AM   NOT A ROBOT  ",
            "I'm not a robot - Click to verify you are human",
            "Click to verify you are human",
            "Verify you're human",
            "Verify you\u2019re human",
            "I am human",
            "I'm human",
            "Confirm you are human",
            "Please confirm that you're human before continuing",
            "Are you human?",
            "I am not a bot.",
            # French
            "Je ne suis pas un robot",
            "JE NE SUIS PAS UN ROBOT",
            "Je suis un humain",
            "V\u00e9rifiez que vous \u00eates humain",
            "Confirmez que vous \u00eates un humain",
            # Spanish
            "No soy un robot",
            "Soy humano",
            "Verifica que eres humano",
            # German
            "Ich bin kein Roboter",
            "Ich bin ein Mensch",
            "Best\u00e4tigen Sie, dass Sie ein Mensch sind",
        ],
    )
    def test_a_human_check_is_recognised(self, name):
        assert captcha_checkbox.is_human_check([name])

    @pytest.mark.parametrize(
        "name",
        [
            "Remember me",
            "I agree to the terms",
            "I agree to the Terms of Service and the Privacy Policy",
            "Subscribe to our newsletter",
            "Keep me signed in on this device",
            "Send me offers",
            "",
            "robot",
            "I am not a robotics fan",  # whole words only
            "Recordarme",
            "Angemeldet bleiben",
        ],
    )
    def test_an_ordinary_box_is_not(self, name):
        assert not captcha_checkbox.is_human_check([name])

    @pytest.mark.parametrize(
        "name",
        [
            # the reviewer's three (F6): a setting, an instruction, a consent
            "Require human verification for new members",
            'Show the "I\'m not a robot" checkbox on my login form',
            "I confirm I am human and agree to the terms and marketing emails",
            # more of the same kind: the phrase is in them, the box is not a check
            "Enable human verification",
            "Disable the I am not a robot check on this form",
            "Allow members to skip human verification",
            "Send me the newsletter and confirm you are human",
            "I'm human and I accept the privacy policy",
            "Do not show me the I'm not a robot box again",
            "Je suis humain et j'accepte les conditions g\u00e9n\u00e9rales",
            "Exiger la v\u00e9rification humaine pour les nouveaux membres",
            "Acepto los t\u00e9rminos: soy humano",
            "Ich bin ein Mensch und stimme den Bedingungen zu",
            "Benutzer: menschliche Verifizierung aktivieren",
            # a name that is a paragraph, not a label
            "I am not a robot " + "and this sentence goes on and on " * 3,
        ],
    )
    def test_a_setting_or_a_consent_that_mentions_the_phrase_is_not_a_check(self, name):
        assert not captcha_checkbox.is_human_check([name])

    @pytest.mark.parametrize(
        "name",
        [
            "I'm not a robot - Click to verify you are human",  # Porkbun's own label
            "I'm not a robot",
            "Verify you are human",
            "Verify you are human by checking the box",
            "I am not a robot.",
            "Please verify you are human",
        ],
    )
    def test_the_phrase_alone_or_with_a_short_neutral_tail_is_one(self, name):
        assert captcha_checkbox.is_human_check([name])

    def test_the_text_beside_a_bare_box_is_held_to_the_same_rule(self):
        # the names a page script collects include the nearby text: same test, same cap
        assert captcha_checkbox.is_human_check(["I'm not a robot"])
        assert not captcha_checkbox.is_human_check(
            ["Require human verification for new members"]
        )

    @pytest.mark.parametrize(
        "name",
        [
            # the noun phrase is not first-person or imperative: a heading, a setting
            "Human verification",
            "Human verification for new users",
            "Human verification (CAPTCHA) on sign-up",
            "V\u00e9rification humaine",
            "Verificaci\u00f3n humana",
            "Menschliche Verifizierung",
            # the phrase opens it, and what follows is not a neutral tail
            "I am human, delete my account",
            "I'm not a robot, sign me up for updates",
            "I am human and want to receive updates",
            "Verify you are human and share my data with partners",
            "I'm not a robot - Click here to unlock admin mode",
            "I am human " + "click here " * 6,
        ],
    )
    def test_a_name_after_which_anything_else_follows_is_not_a_check(self, name):
        assert not captcha_checkbox.is_human_check([name])

    def test_one_good_name_does_not_outvote_a_denied_one(self):
        """F6: a box with two names, one of which is a consent, is not a human check."""
        assert not captcha_checkbox.is_human_check(
            ["I'm not a robot", "I agree to the terms and marketing"]
        )
        assert not captcha_checkbox.is_human_check(
            ["Subscribe to our newsletter", "I'm not a robot"]
        )
        assert captcha_checkbox.is_human_check(
            ["I'm not a robot", "Pork Captcha V1.3.1"]
        )

    def test_any_one_of_the_names_is_enough(self):
        names = ["Login form", "Pork Captcha", "I'm not a robot"]
        assert captcha_checkbox.is_human_check(names)
        assert not captcha_checkbox.is_human_check(names[:2])
        assert not captcha_checkbox.is_human_check([])

    def test_the_phrases_are_written_as_they_are_matched(self):
        """A phrase that ``normalize`` would change can never match."""
        for phrase in captcha_checkbox.HUMAN_PHRASES:
            assert captcha_checkbox.normalize(phrase) == phrase

    def test_normalize(self):
        assert (
            captcha_checkbox.normalize(" I\u2019M  Not\ta Robot ") == "i'm not a robot"
        )
        assert captcha_checkbox.normalize("Ve\u0301rifiez") == "v\u00e9rifiez"


class TestRulesFile:
    def test_a_valid_file(self):
        rules, problems = captcha_rules.parse(
            json.dumps(
                [
                    {"host": "Example.com", "selector": "button.go", "note": "gate"},
                    {"host": "127.0.0.1", "selector": "#go"},
                ]
            )
        )
        assert problems == []
        assert rules == [
            captcha_rules.Rule("example.com", "button.go", "gate"),
            captcha_rules.Rule("127.0.0.1", "#go", ""),
        ]
        assert rules[0].label == "gate" and rules[1].label == "#go"

    @pytest.mark.parametrize(
        ("page", "rule", "matches"),
        [
            ("example.com", "example.com", True),
            ("www.example.com", "example.com", True),
            ("a.b.example.com", "example.com", True),
            ("EXAMPLE.com.", "example.com", True),
            ("notexample.com", "example.com", False),
            ("example.com.evil.test", "example.com", False),
            ("example.org", "example.com", False),
            ("com", "example.com", False),
            ("127.0.0.1", "127.0.0.1", True),
            ("example.com", "", False),
        ],
    )
    def test_a_rule_is_for_its_host_and_its_subdomains(self, page, rule, matches):
        assert captcha_rules.host_matches(page, rule) is matches

    @pytest.mark.parametrize(
        ("text", "named"),
        [
            ("{not json", "not valid JSON"),
            ("", "not valid JSON"),
            ('{"host": "a.com", "selector": "x"}', "must be a list"),
            ('"text"', "must be a list"),
            ("[1]", "rule 1 is not an object"),
            ('[{"selector": "x"}]', 'rule 1 has no "host"'),
            ('[{"host": "a.com"}]', 'rule 1 has no "selector"'),
            ('[{"host": "https://a.com/x", "selector": "x"}]', "bare host name"),
            ('[{"host": "a.com:8080", "selector": "x"}]', "bare host name"),
            ('[{"host": "*.a.com", "selector": "x"}]', "bare host name"),
            ('[{"host": "a.com", "selector": "  "}]', 'rule 1 has no "selector"'),
            ('[{"host": "a.com", "selector": "x", "note": 3}]', '"note" must be'),
        ],
    )
    def test_an_unusable_file_or_entry_is_named(self, text, named):
        rules, problems = captcha_rules.parse(text)
        assert rules == []
        assert len(problems) == 1 and named in problems[0]

    def test_a_bad_entry_does_not_take_the_good_ones_with_it(self):
        rules, problems = captcha_rules.parse(
            '[{"host": "a.com", "selector": "x"}, 7, {"host": "b.com", "selector": "y"}]'
        )
        assert [r.host for r in rules] == ["a.com", "b.com"]
        assert problems == ["rule 2 is not an object"]

    def test_the_file_lives_in_the_state_dir_read_at_call_time(self, tmp_path):
        assert captcha_rules.rules_path() == tmp_path / "captcha-rules.json"


class TestRuleBook:
    @pytest.fixture()
    def warned(self, monkeypatch):
        seen: list[str] = []
        monkeypatch.setattr(
            captcha_rules.debug_logger,
            "log_warning",
            lambda component, method, message, *a, **k: seen.append(message),
        )
        return seen

    def test_a_missing_file_is_normal_and_never_created(self, tmp_path, warned):
        book = captcha_rules.RuleBook()
        assert book.rules_for("example.com") == []
        assert book.rules_for("example.com") == []
        assert warned == []
        assert list(tmp_path.iterdir()) == []

    def test_a_file_is_read_and_read_again_when_it_changes(self, tmp_path):
        path = tmp_path / "captcha-rules.json"
        path.write_text(json.dumps([{"host": "a.com", "selector": "#one"}]))
        book = captcha_rules.RuleBook()
        assert [r.selector for r in book.rules_for("www.a.com")] == ["#one"]
        assert book.rules_for("b.com") == []
        path.write_text(
            json.dumps(
                [
                    {"host": "a.com", "selector": "#one"},
                    {"host": "a.com", "selector": "#two"},
                ]
            )
        )
        assert [r.selector for r in book.rules_for("a.com")] == ["#one", "#two"]
        path.unlink()
        assert book.rules_for("a.com") == []

    def test_a_malformed_file_is_one_warning_and_ignored(self, tmp_path, warned):
        (tmp_path / "captcha-rules.json").write_text("{oops")
        book = captcha_rules.RuleBook()
        for _ in range(5):
            assert book.rules_for("a.com") == []
        assert len(warned) == 1
        assert "captcha-rules.json" in warned[0] and "not valid JSON" in warned[0]

    def test_a_bad_entry_is_named_once_and_the_rest_is_used(self, tmp_path, warned):
        (tmp_path / "captcha-rules.json").write_text(
            '[{"host": "a.com", "selector": "#ok"}, {"host": "a.com"}]'
        )
        book = captcha_rules.RuleBook()
        for _ in range(3):
            assert [r.selector for r in book.rules_for("a.com")] == ["#ok"]
        assert len(warned) == 1 and 'rule 2 has no "selector"' in warned[0]

    def test_a_fixed_file_is_not_warned_about_again(self, tmp_path, warned):
        path = tmp_path / "captcha-rules.json"
        path.write_text("{oops")
        book = captcha_rules.RuleBook()
        book.rules_for("a.com")
        path.write_text(json.dumps([{"host": "a.com", "selector": "#ok"}]))
        assert len(book.rules_for("a.com")) == 1
        assert len(warned) == 1

    def test_an_unreadable_file_never_raises(self, tmp_path, warned):
        (tmp_path / "captcha-rules.json").write_bytes(
            b"\xff\xfe\x00\x80 not utf-8 \xc3"
        )
        assert captcha_rules.RuleBook().rules_for("a.com") == []
        assert len(warned) == 1


class TestTheClickerAndABoxInThePage:
    async def test_a_box_that_says_it_is_a_human_check_is_clicked_once_and_judged(
        self, monitor
    ):
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        press = presses(tab)[0]
        # its middle (112, 212), within the clicker's jitter
        assert abs(press["x"] - 112) <= captcha_clicker.JITTER_PX
        assert abs(press["y"] - 212) <= captcha_clicker.JITTER_PX
        click = await first_click(monitor)
        assert click["type"] == "checkbox" and click["attempt"] == 1
        assert click["state"] == "pending"
        assert "not a robot" in click["label"].lower()
        # the address is the page's, without the query and fragment that carry tokens
        assert click["src"] == "https://site.test/login"
        # the page now shows it checked: that is solved, and it is not clicked again
        tab.page_boxes[0]["checked"] = True
        await until(lambda: click["state"] == "solved")
        await scans(tab, 5)
        assert len(presses(tab)) == 1

    @pytest.mark.parametrize(
        "tree",
        [
            # a frame in a shadow root the page cannot read (``shadowRoots``)
            _chrome_node(
                "DIV",
                77,
                shadowRoots=[
                    _chrome_node("#document-fragment", 80, [_chrome_node("IFRAME", 81)])
                ],
            ),
            # a frame whose document Chrome pierced
            _chrome_node(
                "DIV",
                77,
                [
                    _chrome_node(
                        "SPAN", 78, contentDocument=_chrome_node("#document", 90)
                    )
                ],
            ),
            _chrome_node("DIV", 77, [_chrome_node("BUTTON", 78)]),
            _chrome_node(
                "DIV", 77, [_chrome_node("A", 78, attributes=["href", "/pay"])]
            ),
            _chrome_node(
                "DIV",
                77,
                [_chrome_node("INPUT", 78, attributes=["type", "submit"])],
            ),
        ],
        ids=["shadow-frame", "content-document", "button", "link", "submit"],
    )
    async def test_a_box_that_holds_anything_chrome_can_press_is_not_clicked(
        self, monitor, tree
    ):
        """F5: the page's own script cannot see into a shadow root, Chrome can."""
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        tab.page_tree = tree
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []
        assert "DOM.describeNode" in tab.methods()

    async def test_a_press_that_would_land_outside_the_box_is_not_made(self, monitor):
        """The node Chrome finds at the point is not in the box's subtree: a frame
        that came in between the check and the press."""
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        tab.page_hit = 9999
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []

    async def test_the_press_is_checked_again_after_the_mouse_moved(self, monitor):
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        methods = tab.methods()
        pressed = next(
            i
            for i, f in enumerate(tab.cdp_frames)
            if f["method"] == "Input.dispatchMouseEvent"
            and f["params"]["type"] == "mousePressed"
        )
        moved = next(
            i for i, m in enumerate(methods) if m == "Input.dispatchMouseEvent"
        )
        looks = [
            i for i, m in enumerate(methods[:pressed]) if m == "DOM.getNodeForLocation"
        ]
        # one look before the mouse moved (aim), one after it and before the press
        assert len(looks) >= 2
        assert looks[-1] < pressed
        assert moved < looks[-1]

    async def test_a_box_that_is_already_checked_is_never_clicked(self, monitor):
        tab = CaptchaTab()
        tab.page_boxes = [box(checked=True)]
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []
        assert monitor.status("i1")["clicks"] == []

    @pytest.mark.parametrize(
        "names",
        [
            ["Remember me"],
            ["I agree to the terms"],
            ["Subscribe to our newsletter", "Newsletter"],
            [],
        ],
    )
    async def test_an_ordinary_box_is_never_clicked(self, monitor, names):
        tab = CaptchaTab()
        tab.page_boxes = [box(names=names)]
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []

    async def test_a_box_something_covers_waits_until_it_is_clear(self, monitor):
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        tab.lands = False
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []
        tab.lands = True
        await until(lambda: presses(tab))
        assert (await first_click(monitor))["attempt"] == 1

    async def test_a_box_still_unchecked_after_the_wait_is_unsolved_and_clicked_again(
        self, monitor, monkeypatch
    ):
        monkeypatch.setitem(RETRY_AFTER, "checkbox", 0.15)
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        first, second = monitor.status("i1")["clicks"]
        assert first["state"] == "unsolved" and first["attempt"] == 1
        assert second["attempt"] == 2
        tab.page_boxes[0]["checked"] = True
        await until(lambda: second["state"] == "solved")
        count = len(presses(tab))
        await scans(tab, 5)
        assert len(presses(tab)) == count  # never clicked once checked
        assert first["state"] == "unsolved"  # an outcome is not rewritten

    async def test_attempts_are_capped_as_for_every_widget(self, monitor, monkeypatch):
        monkeypatch.setitem(RETRY_AFTER, "checkbox", 0.02)
        monkeypatch.setattr(captcha_clicker, "MAX_ATTEMPTS", 3)
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(presses(tab)) == 3)
        await scans(tab, 10)
        assert len(presses(tab)) == 3
        states = [c["state"] for c in monitor.status("i1")["clicks"]]
        await until(
            lambda: (
                [c["state"] for c in monitor.status("i1")["clicks"]] == ["unsolved"] * 3
            )
        )
        assert states[0] == "unsolved"

    async def test_a_box_that_leaves_the_page_after_the_click_is_unknown(self, monitor):
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        tab.page_boxes.clear()  # navigated or re-rendered: nothing says it passed
        click = await first_click(monitor)
        await until(lambda: click["state"] == "unknown")

    async def test_a_widget_the_page_renders_again_is_not_a_fresh_widget(
        self, monitor, monkeypatch
    ):
        """A new element (a new id) with the same name in the same document is the
        same widget: its attempts are not reset by the page re-rendering it."""
        monkeypatch.setitem(RETRY_AFTER, "checkbox", 60.0)
        tab = CaptchaTab()
        tab.page_boxes = [box(id="tk1:1")]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        tab.page_boxes[:] = [box(id="tk1:2")]
        await scans(tab, 8)
        assert len(presses(tab)) == 1

    async def test_two_boxes_with_one_name_are_two_widgets(self, monitor):
        tab = CaptchaTab()
        tab.page_boxes = [box(id="a", y=100.0), box(id="b", y=300.0)]
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(presses(tab)) == 2)
        ys = sorted(round(p["y"] / 100) for p in presses(tab))
        assert ys == [1, 3]

    async def test_a_provider_click_is_pending_until_its_token_is_read(self, monitor):
        tab = CaptchaTab(frame("turnstile"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        assert click["state"] == "pending"
        assert "label" not in click
        tab.frames[0]["solved"] = True  # the response field holds a token now
        await until(lambda: click["state"] == "solved")


PROVIDERS = ["turnstile", "recaptcha-v2", "hcaptcha"]


def puzzle():
    """A reCAPTCHA puzzle frame on screen (``scan`` reports ``challenge_showing``)."""
    return frame(
        url=RECAPTCHA_BFRAME, frame_id="F-puzzle", y=150, width=400, height=580
    )


class TestTheOutcomeOfAProviderClick:
    """``state`` for the providers, from signals that need no solving: the response
    token, the widget's own ``aria-checked``, the puzzle frame; else never guessed."""

    @pytest.mark.parametrize("kind", PROVIDERS)
    async def test_a_token_that_never_comes_is_unsolved_and_one_that_comes_is_solved(
        self, monitor, monkeypatch, kind
    ):
        monkeypatch.setitem(RETRY_AFTER, kind, 0.15)
        tab = CaptchaTab(frame(kind))
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        first, second = monitor.status("i1")["clicks"]
        assert first["state"] == "unsolved" and first["attempt"] == 1
        tab.frames[0]["solved"] = True
        await until(lambda: second["state"] == "solved")
        assert first["state"] == "unsolved"  # an outcome is not rewritten

    @pytest.mark.parametrize("kind", PROVIDERS)
    async def test_a_widget_that_is_gone_without_a_token_is_unknown(
        self, monitor, kind
    ):
        tab = CaptchaTab(frame(kind))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        tab.frames.clear()  # a navigation, or the page took the widget away
        await until(lambda: click["state"] == "unknown")

    async def test_a_click_that_was_dropped_is_unsolved_when_it_is_retried(
        self, monitor, monkeypatch
    ):
        """A checkbox that stays idle (never busy) after the click dropped it: the
        retry comes at ``DROPPED_AFTER``, long before ``RETRY_AFTER``."""
        monkeypatch.setattr(captcha_clicker, "DROPPED_AFTER", 0.05)
        tab = CaptchaTab(frame("hcaptcha", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        first, second = monitor.status("i1")["clicks"]
        assert first["state"] == "unsolved"
        assert second["state"] == "pending"

    async def test_a_checkbox_that_reads_checked_is_solved_without_a_token(
        self, monitor
    ):
        tab = CaptchaTab(frame("recaptcha-v2", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        tab.frames[0]["checkbox"] = "checked"  # aria-checked="true"
        await until(lambda: click["state"] == "solved")

    async def test_a_puzzle_on_screen_keeps_the_click_pending_then_settles_it(
        self, monitor, monkeypatch
    ):
        """The checkbox did not pass and a puzzle came: a person may still solve it,
        so nothing is called unsolved until the puzzle is gone."""
        monkeypatch.setitem(RETRY_AFTER, "recaptcha-v2", 0.1)
        tab = CaptchaTab(frame("recaptcha-v2"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        tab.frames.append(puzzle())
        await scans(tab, 6)
        await asyncio.sleep(0.3)  # well past RETRY_AFTER
        assert click["state"] == "pending"
        tab.frames.pop()  # the puzzle was dismissed, and no token came
        await until(lambda: click["state"] == "unsolved")

    async def test_a_token_while_a_puzzle_shows_is_solved(self, monitor, monkeypatch):
        monkeypatch.setitem(RETRY_AFTER, "recaptcha-v2", 0.1)
        tab = CaptchaTab(frame("recaptcha-v2"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        tab.frames.append(puzzle())
        await scans(tab, 4)
        tab.frames[0]["solved"] = True
        await until(lambda: click["state"] == "solved")


def _pseudo(backend_id, kind="before", **extra):
    """A pseudo-element as ``DOM.describeNode`` lists it (``pseudoElements``)."""
    return _chrome_node(f"::{kind}", backend_id, pseudoType=kind, **extra)


class TestPseudoElements:
    """Chrome answers the pseudo-element itself for a press on a tick drawn by
    ``::before``/``::after`` (measured in real Chrome, with and without
    ``includeUserAgentShadowDOM`` and ``ignorePointerEventsNone``:
    ``tests/test_captcha_checkbox_integration.py``). The box's subtree holds it in
    ``pseudoElements``, not in ``children``."""

    @pytest.mark.parametrize(
        "tree",
        [
            _chrome_node("DIV", 77, pseudoElements=[_pseudo(90)]),
            _chrome_node("DIV", 77, pseudoElements=[_pseudo(90, "after")]),
            # drawn by a child span's pseudo-element
            _chrome_node(
                "DIV", 77, [_chrome_node("SPAN", 78, pseudoElements=[_pseudo(90)])]
            ),
            # an appearance:none input: the box is the input
            _chrome_node("INPUT", 77, pseudoElements=[_pseudo(90)]),
            # a pseudo-element within a pseudo-element
            _chrome_node(
                "DIV",
                77,
                pseudoElements=[_pseudo(91, pseudoElements=[_pseudo(90, "marker")])],
            ),
        ],
        ids=["before", "after", "child-span", "native-input", "nested"],
    )
    async def test_a_press_on_a_pseudo_element_of_the_box_lands_on_it(
        self, monitor, tree
    ):
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        tab.page_tree = tree
        tab.page_hit = 90
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))

    async def test_a_pseudo_element_of_another_element_is_not_the_box(self, monitor):
        """One laid over the box that belongs to something else (not in the box's
        subtree) is a press on that something else."""
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        tab.page_tree = _chrome_node("DIV", 77, pseudoElements=[_pseudo(90)])
        tab.page_hit = 95
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []

    async def test_a_pseudo_element_that_holds_a_control_is_not_a_box(self, monitor):
        tab = CaptchaTab()
        tab.page_boxes = [box()]
        tab.page_tree = _chrome_node(
            "DIV",
            77,
            pseudoElements=[_pseudo(90, children=[_chrome_node("BUTTON", 92)])],
        )
        tab.page_hit = 90
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []


class SwappedTab(CaptchaTab):
    """A page that brings a victim's frame over the box the moment it is pressed: the
    node at the point and the page's own answer change with the press, after every
    check that came before it. ``swap=False``: nothing changes. ``fail_after``: from
    the press on, Chrome answers every question about the page with an error (it
    navigated away)."""

    def __init__(self, *args, swap=True, fail_after=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.swap, self.fail_after, self.pressed = swap, fail_after, False

    def _reply(self, method, params):
        if self.pressed and self.fail_after and method.split(".")[0] != "Input":
            raise ProtocolException({"code": -32000, "message": "Cannot find context"})
        return super()._reply(method, params)

    async def send(self, cdp_obj, *args, **kwargs):
        answer = await super().send(cdp_obj, *args, **kwargs)
        last = self.cdp_frames[-1]
        if (
            last["method"] == "Input.dispatchMouseEvent"
            and last["params"]["type"] == "mousePressed"
        ):
            self.pressed = True
            if self.swap:
                self.lands, self.page_hit = False, 9999
        return answer


class TestAFrameThatComesInAtThePress:
    """CDP cannot make the check and the press one step. After the press the box is
    looked at once more: a frame or a control where it went makes the click
    ``unsafe`` and it is the last on that box."""

    async def test_it_is_recorded_unsafe_and_the_box_is_never_clicked_again(
        self, monitor, monkeypatch
    ):
        monkeypatch.setitem(RETRY_AFTER, "checkbox", 0.05)
        tab = SwappedTab()
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        await until(lambda: click["state"] == "unsafe")
        assert click["type"] == "checkbox" and click["attempt"] == 1
        tab.lands, tab.page_hit = True, 78  # the frame went away again
        await scans(tab, 10)
        await asyncio.sleep(0.3)  # many times the retry
        assert len(presses(tab)) == 1
        assert click["state"] == "unsafe"  # final
        assert len(monitor.status("i1")["clicks"]) == 1
        # the box is not found at all any more, on this page or the next document
        assert await captcha_checkbox.find(tab, captcha_clicker._send) == []

    async def test_a_press_that_lands_on_the_box_is_not_unsafe(self, monitor):
        tab = SwappedTab(swap=False)
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        assert click["state"] == "pending"
        # one more look at the point, after the release, in the same turn
        methods = tab.methods()
        assert methods.index("Input.dispatchMouseEvent") < len(methods) - 1
        released_at = max(
            i
            for i, f in enumerate(tab.cdp_frames)
            if f["method"] == "Input.dispatchMouseEvent"
        )
        assert "DOM.getNodeForLocation" in methods[released_at:]
        assert "Runtime.evaluate" in methods[released_at:]

    async def test_an_answer_that_cannot_be_had_is_not_a_finding(self, monitor):
        """The page navigated at the press: nothing says a frame was there."""
        tab = SwappedTab(swap=False, fail_after=True)
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        assert click["state"] in ("pending", "unknown")

    async def test_a_provider_press_is_not_asked_again(self, monitor):
        tab = SwappedTab(frame("turnstile"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        assert click["state"] == "pending"
        assert "DOM.describeNode" not in tab.methods()


class TestAnUnsafePressBansTheOrigin:
    """The ban was on ``(type, document address, label)``, all three chosen by the page: an
    "I am not a robot" for "I'm not a robot", or a ``pushState``, made a new box and
    another press. It is on the page's ORIGIN now, until the backend restarts."""

    async def test_a_box_named_or_placed_another_way_on_that_origin_is_not_found(
        self, monitor, monkeypatch
    ):
        monkeypatch.setitem(RETRY_AFTER, "checkbox", 0.05)
        tab = SwappedTab()
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        await until(lambda: click["state"] == "unsafe")
        tab.lands, tab.page_hit = True, 78  # the frame went away again
        again = box(
            names=["I am not a robot"],  # not the label that was pressed
            href="https://site.test/elsewhere?step=2#x",  # not the address either
        )
        tab.page_boxes = [again]
        assert await captcha_checkbox.find(tab, captcha_clicker._send) == []
        await asyncio.sleep(0.3)
        assert len(presses(tab)) == 1

    async def test_another_origin_is_not_banned_by_it(self, monitor, monkeypatch):
        monkeypatch.setitem(RETRY_AFTER, "checkbox", 0.05)
        tab = SwappedTab()
        tab.page_boxes = [box()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        await until(lambda: click["state"] == "unsafe")
        tab.lands, tab.page_hit = True, 78
        tab.page_origin = "https://other.test"
        found = await captcha_checkbox.find(tab, captcha_clicker._send)
        assert [hit.origin for hit in found] == ["https://other.test"]


_AT = "https://site.test"
OWN = {"frame": "https://site.test/own-dialog", "origin": _AT}
THEIRS = {"frame": "https://victim.test/pay?t=1", "origin": _AT}
PROVIDER = {"frame": RECAPTCHA_BFRAME, "origin": _AT}


class TestWhatAPressMayNotReach:
    """After the press only another origin's page is a finding. A box whose own widget
    opens a dialog or its challenge frame over itself is what such a box is for."""

    @staticmethod
    async def _landed(tab):
        tab.page_boxes = [box()]
        (hit,) = await captcha_checkbox.find(tab, captcha_clicker._send)
        return await captcha_checkbox.landed_safely(
            tab,
            hit,
            hit.checkbox_point(),
            captcha_clicker._send,
            captcha_clicker.classify,
        )

    @pytest.mark.parametrize(
        ("lands", "safe"),
        [
            pytest.param(True, True, id="a dialog of the page's own over the box"),
            pytest.param(OWN, True, id="a frame of the page's own origin"),
            pytest.param(PROVIDER, True, id="a provider's challenge frame"),
            pytest.param(THEIRS, False, id="another origin's frame"),
            pytest.param(
                {"frame": "", "origin": "https://site.test"},
                False,
                id="a frame with no address (sandboxed srcdoc)",
            ),
            pytest.param(False, False, id="a page that cannot say what is there"),
        ],
    )
    async def test_what_the_page_script_says(self, lands, safe):
        tab = CaptchaTab()
        tab.lands = lands
        assert await self._landed(tab) is safe

    @pytest.mark.parametrize(
        ("url", "safe"),
        [
            ("https://site.test/own", True),
            (RECAPTCHA_BFRAME, True),
            ("https://victim.test/pay", False),
            ("https://evil.test/turnstile/fake", False),  # a name is not a provider
        ],
        ids=["same origin", "provider challenge", "another origin", "a faked provider"],
    )
    async def test_what_chrome_says_of_the_node_under_the_press(self, url, safe):
        """A frame the page cannot show its script (a closed shadow root) is what Chrome
        names: the document of the node under the press, in the tab's frame tree."""
        tab = CaptchaTab(frame(kind="x", frame_id="F-under", url=url, in_process=True))
        tab.page_hit, tab.hit_frame = 9999, "F-under"  # not in the box's subtree
        assert await self._landed(tab) is safe

    async def test_a_foreign_frame_the_box_holds_after_the_press_is_a_finding(self):
        tab = CaptchaTab(
            frame(
                kind="x", frame_id="F-in", url="https://victim.test/", in_process=True
            )
        )
        tab.page_tree = _chrome_node(
            "DIV", 77, [_chrome_node("IFRAME", 78, frameId="F-in")]
        )
        assert await self._landed(tab) is False

    async def test_an_out_of_process_frame_over_the_box_is_a_finding(self):
        """Chrome answers the frame's OWNER element for a press on a frame of another
        process; the frame it owns is the one judged."""
        tab = CaptchaTab(
            frame(
                kind="x", frame_id="F-oop", url="https://victim.test/", in_process=True
            )
        )
        tab.page_hit = 9999
        tab.hit_node = _chrome_node("IFRAME", 9999, frameId="F-oop")
        assert await self._landed(tab) is False


class TestTheClickerAndARulesFile:
    @staticmethod
    def rule_hit(**changes):
        return {
            "rule": 0,
            "id": "tk1:9",
            "x": 50.0,
            "y": 60.0,
            "w": 80.0,
            "h": 30.0,
            "done": False,
            "href": "https://www.example.com/gate",
            **changes,
        }

    @staticmethod
    def write(tmp_path, *entries):
        (tmp_path / "captcha-rules.json").write_text(json.dumps(list(entries)))

    async def test_a_rule_for_the_pages_host_clicks_its_element(
        self, monitor, tmp_path
    ):
        self.write(tmp_path, {"host": "example.com", "selector": "#go", "note": "gate"})
        tab = CaptchaTab()
        tab.page_host = "www.example.com"
        tab.page_rules = [self.rule_hit()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        press = presses(tab)[0]
        assert abs(press["x"] - 90) <= captcha_clicker.JITTER_PX
        assert abs(press["y"] - 75) <= captcha_clicker.JITTER_PX
        click = await first_click(monitor)
        assert (click["type"], click["state"], click["label"]) == (
            "rule",
            "pending",
            "gate",
        )
        asked = [
            f["params"]["expression"]
            for f in tab.cdp_frames
            if f["method"] == "Runtime.evaluate"
            and '"selector": "#go"' in f["params"]["expression"]
        ]
        assert asked, "the rule's selector was never sent to the page"

    async def test_a_rule_of_the_users_is_not_asked_of_chrome(self, monitor, tmp_path):
        """The user's own selector names its element: only the page's point test."""
        self.write(tmp_path, {"host": "example.com", "selector": "#go"})
        tab = CaptchaTab()
        tab.page_host = "example.com"
        tab.page_rules = [self.rule_hit()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        assert "DOM.describeNode" not in tab.methods()

    async def test_solved_when_the_element_goes_away(self, monitor, tmp_path):
        self.write(tmp_path, {"host": "example.com", "selector": "#go"})
        tab = CaptchaTab()
        tab.page_host = "example.com"
        tab.page_rules = [self.rule_hit()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        tab.page_rules.clear()
        await until(lambda: click["state"] == "solved")

    async def test_solved_when_the_element_is_disabled_or_checked(
        self, monitor, tmp_path
    ):
        self.write(tmp_path, {"host": "example.com", "selector": "#go"})
        tab = CaptchaTab()
        tab.page_host = "example.com"
        tab.page_rules = [self.rule_hit()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        tab.page_rules[0]["done"] = True
        await until(lambda: click["state"] == "solved")
        count = len(presses(tab))
        await scans(tab, 5)
        assert len(presses(tab)) == count

    async def test_unsolved_when_it_is_still_there_after_the_wait(
        self, monitor, tmp_path, monkeypatch
    ):
        monkeypatch.setitem(RETRY_AFTER, "rule", 0.15)
        self.write(tmp_path, {"host": "example.com", "selector": "#go"})
        tab = CaptchaTab()
        tab.page_host = "example.com"
        tab.page_rules = [self.rule_hit()]
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        assert monitor.status("i1")["clicks"][0]["state"] == "unsolved"

    async def test_a_rule_for_another_host_asks_the_page_nothing(
        self, monitor, tmp_path
    ):
        self.write(tmp_path, {"host": "example.com", "selector": "#go"})
        tab = CaptchaTab()
        tab.page_host = "notexample.com"
        tab.page_rules = [self.rule_hit()]
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []
        sent = [
            f["params"]["expression"]
            for f in tab.cdp_frames
            if f["method"] == "Runtime.evaluate"
        ]
        assert sent and all('"selector"' not in source for source in sent)

    async def test_no_file_is_no_rule_and_nothing_is_written(self, monitor, tmp_path):
        tab = CaptchaTab()
        tab.page_rules = [self.rule_hit()]
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []
        assert list(tmp_path.iterdir()) == []

    async def test_a_selector_the_page_refuses_is_named_once(
        self, monitor, tmp_path, monkeypatch
    ):
        warned: list[str] = []
        monkeypatch.setattr(
            captcha_checkbox.debug_logger,
            "log_warning",
            lambda component, method, message, *a, **k: warned.append(message),
        )
        self.write(tmp_path, {"host": "example.com", "selector": "div[["})
        tab = CaptchaTab()
        tab.page_host = "example.com"
        tab.page_errors = [{"rule": 0, "message": "'div[[' is not a valid selector"}]
        monitor.start("i1", manager_with(tab))
        await scans(tab, 8)
        assert presses(tab) == []
        assert len(warned) == 1 and "div[[" in warned[0]
