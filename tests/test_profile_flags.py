"""A disposable clone does not inherit the seed's chrome://flags experiments while a
login vault exists (``profile_flags``), and nothing else ever does.

The owner's shared profile had three DBSC experiments turned on, so every clone of
it carried them and ``browser_trust.profile_refusal`` refused every vault login in
every ``spawn_browser()`` clone. The gate is right to refuse; the clone is the one
that must not have them. No browser: a seed on disk, the real selection code, the
real gate reading the real file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    atomic_file,
    browser_trust,
    clone_storage,
    profile_flags,
    vault_store,
)

FLAGS = [
    "enable-standard-device-bound-session-credentials@3",
    "enable-standard-device-bound-session-federated-sessions@3",
    "enable-standard-device-bound-session-google@2",
]
OTHER = {"os_crypt": {"encrypted_key": "opaque"}, "profile": {"info_cache": {}}}


def write_state(profile, flags=FLAGS, *, origin_lists=None):
    browser = {"enabled_labs_experiments": list(flags), "window_placement": {"a": 1}}
    if origin_lists is not None:
        browser["enabled_labs_experiments_origin_lists"] = origin_lists
    (profile / "Local State").write_text(
        json.dumps({**OTHER, "browser": browser}), encoding="utf-8"
    )


def read_state(profile):
    return json.loads((profile / "Local State").read_text(encoding="utf-8"))


@pytest.fixture()
def vault(monkeypatch, tmp_path):
    """A vault file exists (only its existence is vault mode's question)."""
    path = tmp_path / "vault-dir" / "vault.json"
    path.parent.mkdir()
    path.write_bytes(b"{}")
    monkeypatch.setattr(vault_store, "VAULT_PATH", path)
    return path


@pytest.fixture()
def flagged(tmp_session_root):
    """The seed and the shared profile, both carrying the owner's experiments."""
    write_state(tmp_session_root["snapshot"])
    write_state(tmp_session_root["master"])
    return tmp_session_root


# ------------------------------------------------------- (a) the clone drops them


async def test_a_clone_made_while_a_vault_exists_has_no_experiments(vault, flagged):
    selection = await clone_storage.resolve_profile_selection(None)
    clone = Path(selection["user_data_dir"])
    assert selection["profile_role"] == "clone"
    assert selection["flags_dropped"] == FLAGS  # the answer names them
    state = read_state(clone)
    assert "enabled_labs_experiments" not in state["browser"]
    assert browser_trust.profile_refusal(str(clone)) is None  # really gone, so the gate
    # says so for the right reason; everything else in the file is as it was
    assert state["os_crypt"] == OTHER["os_crypt"]
    assert state["profile"] == OTHER["profile"]
    assert state["browser"]["window_placement"] == {"a": 1}


async def test_the_origin_lists_go_with_them(vault, flagged):
    write_state(flagged["snapshot"], origin_lists=["https://example.com"])
    selection = await clone_storage.resolve_profile_selection(None)
    browser = read_state(Path(selection["user_data_dir"]))["browser"]
    assert "enabled_labs_experiments_origin_lists" not in browser


async def test_the_gate_still_refuses_if_chrome_writes_them_back(vault, flagged):
    selection = await clone_storage.resolve_profile_selection(None)
    clone = Path(selection["user_data_dir"])
    write_state(clone, ["allow-insecure-localhost"])  # Chrome re-added one
    assert "chrome://flags" in browser_trust.profile_refusal(str(clone))


# ------------------------------------------------ (b) without a vault: unchanged


async def test_without_a_vault_the_clone_keeps_them(flagged):
    selection = await clone_storage.resolve_profile_selection(None)
    clone = Path(selection["user_data_dir"])
    assert "flags_dropped" not in selection
    assert read_state(clone)["browser"]["enabled_labs_experiments"] == FLAGS
    assert (clone / "Local State").read_bytes() == (
        flagged["snapshot"] / "Local State"
    ).read_bytes()


# ------------------------------------- (c) nothing but a clone is ever modified


async def test_the_seed_and_the_default_are_never_modified(vault, flagged):
    before = {
        name: (flagged[name] / "Local State").read_bytes()
        for name in ("snapshot", "master")
    }
    await clone_storage.resolve_profile_selection(None)
    for name, content in before.items():
        assert (flagged[name] / "Local State").read_bytes() == content, name


async def test_a_named_session_keeps_the_experiments_it_was_given(vault, flagged):
    selection = await clone_storage.resolve_profile_selection("work")
    named = Path(selection["user_data_dir"])
    assert selection["profile_role"] == "explicit"
    assert "flags_dropped" not in selection
    assert (named / "Local State").read_bytes() == (
        flagged["snapshot"] / "Local State"
    ).read_bytes()
    # an existing named session reopened is not touched either
    again = await clone_storage.resolve_profile_selection("work")
    assert again["user_data_dir"] == selection["user_data_dir"]
    assert read_state(named)["browser"]["enabled_labs_experiments"] == FLAGS


async def test_the_default_session_opened_by_name_is_not_modified(vault, flagged):
    before = (flagged["master"] / "Local State").read_bytes()
    selection = await clone_storage.resolve_profile_selection("default")
    assert selection["profile_role"] == "default"
    assert "flags_dropped" not in selection
    assert (flagged["master"] / "Local State").read_bytes() == before


# ------------------------------------------- (d) the gate still refuses them


async def test_a_flagged_named_session_is_still_refused_with_a_hint(vault, flagged):
    selection = await clone_storage.resolve_profile_selection("work")
    refusal = browser_trust.profile_refusal(selection["user_data_dir"])
    assert refusal is not None
    assert "chrome://flags" in refusal  # unchanged: it still refuses
    assert "spawn_browser() clone drops them while a vault exists" in refusal


# ------------------------------------------------------------ the helper itself


def test_a_clone_with_no_experiments_is_left_byte_for_byte(vault, tmp_path):
    (tmp_path / "Local State").write_text('{"browser": {}}', encoding="utf-8")
    assert profile_flags.drop_experiments(tmp_path) == []
    assert (tmp_path / "Local State").read_text(encoding="utf-8") == '{"browser": {}}'


@pytest.mark.parametrize("text", ["not json", "[]", '{"browser": 3}', ""])
def test_a_state_it_cannot_read_is_left_alone(vault, tmp_path, text):
    (tmp_path / "Local State").write_text(text, encoding="utf-8")
    assert profile_flags.drop_experiments(tmp_path) == []
    assert (tmp_path / "Local State").read_text(encoding="utf-8") == text


def test_no_local_state_is_no_error(vault, tmp_path):
    assert profile_flags.drop_experiments(tmp_path) == []


def test_a_rewrite_that_fails_reports_nothing_and_leaves_the_file(
    vault, tmp_path, monkeypatch
):
    write_state(tmp_path)
    before = (tmp_path / "Local State").read_bytes()

    def refuse(*_args, **_kwargs):
        raise PermissionError("held")

    monkeypatch.setattr(atomic_file, "write_text", refuse)
    assert profile_flags.drop_experiments(tmp_path) == []  # the gate will say why
    assert (tmp_path / "Local State").read_bytes() == before
