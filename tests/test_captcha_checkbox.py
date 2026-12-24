"""A captcha checkbox IN the page and the user's rules file, with no browser.

The phrase matcher (``captcha_checkbox.is_human_check``), the rules file
(``captcha_rules``), and the clicker's treatment of the boxes the page-side script
reports: which is clicked, which never is, and what ``state`` its click ends in.
The script itself, in real Chrome, is ``tests/test_captcha_checkbox_integration.py``'s.
"""

from __future__ import annotations

import json

import pytest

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
        last_look = max(
            i for i, m in enumerate(methods) if m == "DOM.getNodeForLocation"
        )
        press = next(
            i for i, m in enumerate(methods) if m == "Input.dispatchMouseEvent"
        )
        # one look before the mouse moved (aim), one after it and before the press
        assert methods.count("DOM.getNodeForLocation") >= 2
        pressed = next(
            i
            for i, f in enumerate(tab.cdp_frames)
            if f["method"] == "Input.dispatchMouseEvent"
            and f["params"]["type"] == "mousePressed"
        )
        assert last_look < pressed
        assert press < last_look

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

    async def test_a_provider_click_is_unknown_until_its_token_is_read(self, monitor):
        tab = CaptchaTab(frame("turnstile"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        click = await first_click(monitor)
        assert click["state"] == "unknown"
        assert "label" not in click
        tab.frames[0]["solved"] = True  # the response field holds a token now
        await until(lambda: click["state"] == "solved")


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
