"""``take_screenshot`` may write to ``~/.stealth-mcp/shots/`` and to nothing else there.

``~/.stealth-mcp`` holds the vault and the backend token, so the secret-location
deny-list (F-1025) refuses all of it, and it refused the one folder that looks made for
screenshots. The smaller safe fix is to allow exactly that folder, for the one tool that
writes screenshots, and leave every other rule where it was:

* the folder is judged on the REAL path, so a symlink or junction in ``shots/`` that
  points out is judged by where it points, and a ``shots`` that is itself a link is no
  exemption for whatever it points at;
* a neighbour (``vault.json``, ``backend.token``, ``logs/``, a ``shots-evil`` sibling, a
  ``..`` out of the folder) is refused exactly as before;
* the other path tools (``upload_file``, ``export_debug_logs``, ``export_network_data``)
  still refuse the folder: a screenshot is the one thing this exempts.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from fakes import FakeBrowserManager, FakeTab, call_tool
from stealth_chrome_devtools_mcp.embedded import backend_registry, path_confinement
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError


@pytest.fixture()
def home(tmp_path, monkeypatch) -> Path:
    """A throwaway HOME with a state directory holding what the real one holds."""
    root = tmp_path / "home"
    root.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(root))
    monkeypatch.setattr(backend_registry, "STATE_DIR", root / ".stealth-mcp")
    state = root / ".stealth-mcp"
    (state / "logs").mkdir(parents=True)
    (state / "vault.json").write_text("{}", encoding="utf-8")
    (state / "backend.token").write_text("token", encoding="utf-8")
    return root


def _link_dir(link: Path, target: Path) -> None:
    """A symlink to a directory, or on Windows (no privilege) a junction."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        if sys.platform != "win32":
            pytest.skip("cannot create a symlink here")
        made = subprocess.run(  # noqa: S603  PERMANENT(test builds a junction with the OS tool)
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],  # noqa: S607  PERMANENT(cmd is the OS shell)
            capture_output=True,
            check=False,
        )
        if made.returncode != 0:
            pytest.skip("cannot create a symlink or junction here")


class _ScreenshotTab(FakeTab):
    async def save_screenshot(self, path, *args, **kwargs):
        Path(path).write_bytes(b"\x89PNG-new")
        return str(path)


def _server(patched_server):
    return patched_server(
        browser_manager=FakeBrowserManager(tabs={"i1": _ScreenshotTab()})
    )


async def _shot(srv, path: Path, **kwargs):
    return await call_tool(
        srv, "take_screenshot", instance_id="i1", file_path=str(path), **kwargs
    )


async def test_the_shots_folder_takes_a_screenshot(patched_server, home):
    target = home / ".stealth-mcp" / "shots" / "page.png"

    reply = await _shot(_server(patched_server), target)

    assert target.read_bytes() == b"\x89PNG-new"
    assert "Screenshot saved" in reply


async def test_a_subfolder_of_the_shots_folder_takes_one_too(patched_server, home):
    target = home / ".stealth-mcp" / "shots" / "2026" / "page.png"

    await _shot(_server(patched_server), target)

    assert target.read_bytes() == b"\x89PNG-new"


@pytest.mark.parametrize(
    "parts",
    [
        (".stealth-mcp", "vault.json"),
        (".stealth-mcp", "backend.token"),
        (".stealth-mcp", "logs", "backend.png"),
        (".stealth-mcp", "new-file.png"),
        (".stealth-mcp", "shots-evil", "page.png"),
        (".stealth-mcp", "shots", "..", "vault.json"),
        (".stealth-mcp", "shots", "..", "logs", "page.png"),
    ],
    ids=[
        "vault",
        "token",
        "logs",
        "state-root",
        "sibling-prefix",
        "dotdot-vault",
        "dotdot-logs",
    ],
)
async def test_every_neighbour_of_the_shots_folder_is_still_refused(
    patched_server, home, parts
):
    target = home.joinpath(*parts)
    before = target.read_bytes() if target.is_file() else None

    with pytest.raises(ToolError, match="stealth state directory"):
        await _shot(_server(patched_server), target, overwrite=True)

    assert (target.read_bytes() if target.is_file() else None) == before
    assert not (home / ".stealth-mcp" / "shots-evil").exists()


async def test_the_refusal_of_a_neighbour_names_the_folder_to_use(patched_server, home):
    with pytest.raises(ToolError, match=r"~/\.stealth-mcp/shots"):
        await _shot(_server(patched_server), home / ".stealth-mcp" / "vault.json")


async def test_a_link_in_the_shots_folder_is_judged_by_where_it_points(
    patched_server, home
):
    shots = home / ".stealth-mcp" / "shots"
    shots.mkdir()
    _link_dir(shots / "out", home / ".stealth-mcp" / "logs")

    with pytest.raises(ToolError, match="stealth state directory"):
        await _shot(_server(patched_server), shots / "out" / "page.png")

    assert not (home / ".stealth-mcp" / "logs" / "page.png").exists()


async def test_a_shots_folder_that_is_a_link_exempts_nothing_behind_it(
    patched_server, home
):
    state = home / ".stealth-mcp"
    _link_dir(state / "shots", state)

    with pytest.raises(ToolError, match="stealth state directory"):
        await _shot(
            _server(patched_server), state / "shots" / "vault.json", overwrite=True
        )

    assert (state / "vault.json").read_text(encoding="utf-8") == "{}"


async def test_a_link_in_the_shots_folder_to_an_ordinary_folder_is_allowed(
    patched_server, home, tmp_path
):
    shots = home / ".stealth-mcp" / "shots"
    shots.mkdir()
    outside = tmp_path / "pictures"
    outside.mkdir()
    _link_dir(shots / "out", outside)

    await _shot(_server(patched_server), shots / "out" / "page.png")

    assert (outside / "page.png").read_bytes() == b"\x89PNG-new"


@pytest.mark.parametrize(
    "tool, action",
    [
        ("upload_file", "attach"),
        ("export_debug_logs", "write to"),
        ("export_network_data", "write to"),
    ],
)
def test_the_other_path_tools_still_refuse_the_shots_folder(home, tool, action):
    target = home / ".stealth-mcp" / "shots" / "page.png"

    with pytest.raises(ToolError, match="stealth state directory"):
        path_confinement.refuse_secret_path(target, tool=tool, action=action)

    assert path_confinement.secret_location_rule(target) == (
        "the stealth state directory"
    )


def test_a_file_named_like_a_credential_is_refused_even_in_the_shots_folder(home):
    target = home / ".stealth-mcp" / "shots" / ".env"

    with pytest.raises(ToolError, match=r"\.env files"):
        path_confinement.refuse_secret_path(
            target,
            tool="take_screenshot",
            action="write to",
            allow_under=path_confinement.screenshot_dir(),
        )
