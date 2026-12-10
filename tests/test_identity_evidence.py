"""A cell's identity record says what RAN, not what the workflow asked for.

Two of the gate's identity probes repeated their input instead of reading it
(Codex review of the release gate):

* ``runner_identity --python X`` wrote ``X`` as the cell's Python. ``uv python
  install X`` makes X available without selecting it for the project, so a cell
  could run pytest on another interpreter while its record said X.
* ``resolve_chrome`` took the Windows Chrome version from the newest-looking
  ``Application/<version>`` directory, sorted as TEXT, so ``140.0.9.0`` beat
  ``140.0.10.0``.
"""

from __future__ import annotations

import platform
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import resolve_chrome  # (imported after the sys.path line above; tests/** allows E402)
import runner_identity

_RUNNING = "{}.{}".format(*sys.version_info[:2])


def _identity(python: str, tmp_path: Path) -> int:
    return runner_identity.main(
        [
            "--runner-os", "Linux", "--runner-arch", "X64",
            "--expect-os", "Linux", "--expect-arch", "X64",
            "--python", python, "--out", str(tmp_path / "id.json"),
        ]
    )  # fmt: skip


def test_a_cell_on_the_python_it_names_qualifies(tmp_path):
    assert _identity(_RUNNING, tmp_path) == 0


def test_a_cell_whose_python_is_not_the_one_named_is_refused(tmp_path, capsys):
    other = "3.10" if _RUNNING != "3.10" else "3.11"
    assert _identity(other, tmp_path) == 1
    assert f"python {_RUNNING} != declared cell {other}" in capsys.readouterr().err


def test_the_record_names_the_running_interpreter(tmp_path):
    _identity(_RUNNING, tmp_path)
    text = (tmp_path / "id.json").read_text(encoding="utf-8")
    # major.minor: the form the ledger compares with the declared cell, exactly
    assert f'"python_version": "{_RUNNING}"' in text


def test_a_cell_that_declares_no_python_records_the_full_version(tmp_path):
    runner_identity.main(["--runner-os", "Linux", "--runner-arch", "X64",
                          "--out", str(tmp_path / "id.json")])  # fmt: skip
    text = (tmp_path / "id.json").read_text(encoding="utf-8")
    assert f'"python_version": "{platform.python_version()}"' in text


def test_the_windows_chrome_version_is_the_highest_numerically(tmp_path, monkeypatch):
    app = tmp_path / "Application"
    for name in ("140.0.9.0", "140.0.10.0", "SetupMetrics"):
        (app / name).mkdir(parents=True)
    exe = app / "chrome.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(resolve_chrome.platform, "system", lambda: "Windows")
    assert resolve_chrome._read_version(exe) == "140.0.10.0"


@pytest.mark.parametrize("names", [(), ("SetupMetrics",)])
def test_no_version_directory_reads_as_no_version(tmp_path, monkeypatch, names):
    app = tmp_path / "Application"
    app.mkdir()
    for name in names:
        (app / name).mkdir()
    monkeypatch.setattr(resolve_chrome.platform, "system", lambda: "Windows")
    assert resolve_chrome._read_version(app / "chrome.exe") == ""
