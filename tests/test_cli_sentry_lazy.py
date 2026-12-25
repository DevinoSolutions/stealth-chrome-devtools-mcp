"""The short ``stealthy`` verbs do not pay for the Sentry SDK unless they have something to report.

``sentry_init()`` at the top of ``cli.main`` imported ``sentry_sdk`` and its auto-enabled
integrations before every verb: measured ~2 s of a ~2.5 s ``stealthy login list``. The
CLI is not a long-lived process, so ``sentry_init(lazy=True)`` (its one home, the same
opt-out and the same ``before_send`` scrubbing) only ARMS two triggers, an unhandled
exception and an ERROR log record, and runs the real init when one fires. The backend and
the stdio proxy keep calling ``sentry_init()`` at start.

Each scenario is a child interpreter (the SDK is process-global) with a temp home, and the
reporting path is the real SDK over a transport that prints what would have been sent.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("sentry_sdk")

_CAPTURE = """
from sentry_sdk.transport import Transport
import sentry_sdk

class Capture(Transport):
    def capture_envelope(self, envelope):
        for item in envelope.items:
            event = item.get_event()
            if event is None:
                continue
            for value in (event.get("exception") or {}).get("values", []):
                print("SENT", value["mechanism"]["type"], value["type"], flush=True)
            if event.get("logentry"):
                print("SENT-LOG", event["logentry"].get("message"), flush=True)
            elif event.get("message"):
                proxy = (event.get("contexts") or {}).get("proxy") or {}
                print("SENT-MSG", event["message"], proxy.get("why"), flush=True)

_init = sentry_sdk.init
sentry_sdk.init = lambda **options: _init(transport=Capture, **options)
"""


def _child(tmp_path, body: str, *, reporting: bool = True, capture: bool = True):
    home = tmp_path / "home"
    (home / ".stealth-mcp").mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "STEALTH_MCP_NO_ERROR_REPORTING"}
    env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home))
    if not reporting:
        env["STEALTH_MCP_NO_ERROR_REPORTING"] = "1"
    script = tmp_path / "child.py"
    prelude = _CAPTURE if capture else ""
    script.write_text(prelude + textwrap.dedent(body), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
        cwd=tmp_path,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def _lines(done, prefix):
    return [line for line in done.stdout.splitlines() if line.startswith(prefix)]


class TestNothingIsImportedForAShortVerb:
    # No capture prelude here: it would import the SDK itself.
    def test_a_help_verb_never_imports_the_sdk(self, tmp_path):
        body = """
        import sys
        from stealth_chrome_devtools_mcp import cli
        try:
            cli.main(["login", "--help"])
        except SystemExit:
            pass
        print("SDK", "sentry_sdk" in sys.modules, flush=True)
        """
        done = _child(tmp_path, body, capture=False)
        assert _lines(done, "SDK") == ["SDK False"], done.stderr

    def test_login_status_never_imports_the_sdk(self, tmp_path):
        body = """
        import sys
        from stealth_chrome_devtools_mcp import cli
        code = cli.main(["login", "status"])
        print("SDK", "sentry_sdk" in sys.modules, "rc", code, flush=True)
        """
        done = _child(tmp_path, body, capture=False)
        assert _lines(done, "SDK") == ["SDK False rc 0"], done.stderr


class TestAnErrorStillReports:
    def test_an_unhandled_exception_leaving_main_is_sent(self, tmp_path):
        body = """
        from stealth_chrome_devtools_mcp import cli, observability
        def boom(code):
            observability._redact_text(None)   # a frame of ours, so it is not a foreign crash
        cli._delivered = boom
        cli.main(["login", "status"])
        """
        done = _child(tmp_path, body)
        assert _lines(done, "SENT") == ["SENT excepthook TypeError"], done.stderr
        assert "TypeError" in done.stderr  # the original hook still printed it

    def test_an_error_log_record_is_sent(self, tmp_path):
        body = """
        import logging
        from stealth_chrome_devtools_mcp import observability
        assert observability.sentry_init(lazy=True)
        logging.getLogger("stealth.cli").error("something we log at ERROR")
        logging.getLogger("stealth.cli").error("a second one")
        """
        done = _child(tmp_path, body)
        assert _lines(done, "SENT-LOG") == [
            "SENT-LOG something we log at ERROR",
            "SENT-LOG a second one",
        ], done.stderr

    def test_a_warning_log_record_is_not_sent_and_imports_nothing(self, tmp_path):
        body = """
        import logging, sys
        from stealth_chrome_devtools_mcp import observability
        observability.sentry_init(lazy=True)
        logging.getLogger("stealth.cli").warning("only a warning")
        print("SDK", "sentry_sdk" in sys.modules, flush=True)
        """
        done = _child(tmp_path, body, capture=False)
        assert _lines(done, "SDK") == ["SDK False"], done.stderr

    def test_the_opt_out_arms_nothing_and_imports_nothing(self, tmp_path):
        body = """
        import sys
        from stealth_chrome_devtools_mcp import observability
        assert observability.sentry_init(lazy=True) is False
        print("SDK", "sentry_sdk" in sys.modules, flush=True)
        """
        done = _child(tmp_path, body, reporting=False, capture=False)
        assert _lines(done, "SDK") == ["SDK False"], done.stderr

    def test_a_real_init_after_an_armed_one_reports_once(self, tmp_path):
        body = """
        from stealth_chrome_devtools_mcp import observability
        observability.sentry_init(lazy=True)
        assert observability.sentry_init()   # what the backend does at its start
        observability._redact_text(None)
        """
        done = _child(tmp_path, body)
        assert _lines(done, "SENT") == ["SENT excepthook TypeError"], done.stderr


class TestALifecycleEventIsNotLost:
    def test_a_lifecycle_capture_while_armed_starts_the_sdk_and_sends(self, tmp_path):
        body = """
        from stealth_chrome_devtools_mcp import observability
        observability.sentry_init(lazy=True)
        print("RET", observability.capture_lifecycle("a backend was condemned", why="x"))
        """
        done = _child(tmp_path, body)
        assert _lines(done, "RET") == ["RET True"], done.stderr
        assert _lines(done, "SENT-MSG") == ["SENT-MSG a backend was condemned x"], (
            done.stderr
        )

    def test_it_sends_once_and_the_armed_hooks_are_gone_afterwards(self, tmp_path):
        body = """
        import logging, sys
        from stealth_chrome_devtools_mcp import observability
        observability.sentry_init(lazy=True)
        observability.capture_lifecycle("one", why="a")
        observability.capture_lifecycle("two", why="b")
        print("HANDLERS", len(logging.getLogger().handlers), flush=True)
        """
        done = _child(tmp_path, body)
        assert _lines(done, "SENT-MSG") == ["SENT-MSG one a", "SENT-MSG two b"], (
            done.stderr
        )
        assert _lines(done, "HANDLERS") == ["HANDLERS 0"], done.stderr

    def test_the_opt_out_still_sends_nothing(self, tmp_path):
        body = """
        from stealth_chrome_devtools_mcp import observability
        observability.sentry_init(lazy=True)
        print("RET", observability.capture_lifecycle("x", why="y"))
        """
        done = _child(tmp_path, body, reporting=False)
        assert _lines(done, "RET") == ["RET False"], done.stderr
        assert not _lines(done, "SENT"), done.stderr


class TestArmingChangesWhatReachesStderr:
    """The armed root handler must not take the stdlib's last resort away: with no handler
    at all, a WARNING still reaches stderr, as it did before the verb armed anything."""

    def test_a_warning_with_no_other_handler_still_reaches_stderr(self, tmp_path):
        body = """
        import logging, sys
        from stealth_chrome_devtools_mcp import observability
        observability.sentry_init(lazy=True)
        logging.getLogger("stealth.cli").warning("a vault audit line could not be written")
        logging.getLogger("stealth.cli").info("an info line nobody sees")
        print("SDK", "sentry_sdk" in sys.modules, flush=True)
        """
        done = _child(tmp_path, body, capture=False)
        assert done.stderr.count("a vault audit line could not be written") == 1
        assert "an info line" not in done.stderr
        assert _lines(done, "SDK") == ["SDK False"], done.stderr

    def test_an_error_with_no_other_handler_reaches_stderr_and_is_sent(self, tmp_path):
        body = """
        import logging
        from stealth_chrome_devtools_mcp import observability
        observability.sentry_init(lazy=True)
        logging.getLogger("stealth.cli").error("it broke")
        logging.getLogger("stealth.cli").warning("after the init")
        """
        done = _child(tmp_path, body)
        assert done.stderr.count("it broke") == 1, done.stderr
        assert done.stderr.count("after the init") == 1, done.stderr
        assert _lines(done, "SENT-LOG") == ["SENT-LOG it broke"], done.stderr

    def test_a_record_another_handler_takes_is_not_printed_twice(self, tmp_path):
        body = """
        import logging, sys
        from stealth_chrome_devtools_mcp import observability
        observability.sentry_init(lazy=True)
        logging.getLogger().addHandler(logging.StreamHandler(sys.stdout))
        logging.getLogger("stealth.cli").warning("handled elsewhere")
        """
        done = _child(tmp_path, body, capture=False)
        assert done.stdout.count("handled elsewhere") == 1
        assert "handled elsewhere" not in done.stderr
