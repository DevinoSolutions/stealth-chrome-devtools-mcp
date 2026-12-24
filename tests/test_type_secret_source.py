"""Where ``type_secret`` takes a secret from (no browser).

``source`` is a local file (its first line is the secret) or ``vault:LABEL``. What these
tests pin is everything that happens BEFORE a key is typed:

* a file is read through the path-confinement rules, so it is never the vault, the
  audit log, the backend token, a Chrome profile or any other secret location, wherever
  they were moved to, and what it holds is bounded and read as one line;
* a vault login needs an unlocked vault, a stored label that holds a password, and is
  not frozen;
* the secret is registered with :mod:`secret_registry` before anything uses it, so every
  log, debug and error-report sink masks it from then on;
* nothing a refusal says carries the secret.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    backend_registry,
    profile_seed,
    secret_registry,
    secret_typing,
    vault_crypto,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from vault_helpers import password_entry, provider_entry, reset, unlocked_vault

MARKER = "Mk7-secret-marker-9f3"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A throwaway HOME whose state directory holds a vault, an audit log and a token."""
    root = tmp_path / "home"
    state = root / ".stealth-mcp"
    state.mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(root))
    monkeypatch.setattr(backend_registry, "STATE_DIR", state)
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", state / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", state / "vault-audit.jsonl")
    (state / "backend.token").write_text("token-bytes", encoding="utf-8")
    reset()
    yield root
    reset()


def _file(tmp_path, content: bytes | str, name="pw.txt"):
    path = tmp_path / "secrets" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return path


# ------------------------------------------------------------------ a file


def test_the_first_line_of_a_file_is_the_secret(tmp_path):
    path = _file(tmp_path, f"{MARKER}\nsecond line\n")

    loaded = secret_typing.load(str(path))

    assert loaded.secret.reveal() == MARKER
    assert loaded.entry is None


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (f"{MARKER}\r\nnext\r\n".encode(), MARKER),
        (f"{MARKER}".encode(), MARKER),
        (f" {MARKER} \n".encode(), f" {MARKER} "),  # spaces are part of a password
        ("\ufeff".encode() + f"{MARKER}\n".encode(), MARKER),
    ],
    ids=["crlf", "no-newline", "spaces-kept", "bom"],
)
def test_only_the_line_end_is_removed(tmp_path, content, expected):
    assert secret_typing.load(str(_file(tmp_path, content))).secret.reveal() == expected


@pytest.mark.parametrize(
    "content",
    [b"", b"\n", b"\r\nfoo\n", b"x" * 5000, b"\xff\xfe\x00bad\n"],
    ids=["empty", "blank-first-line", "blank-then-text", "too-long", "not-utf8"],
)
def test_a_file_that_holds_no_usable_first_line_is_refused(tmp_path, content):
    path = _file(tmp_path, content)

    with pytest.raises(ToolError) as caught:
        secret_typing.load(str(path))

    assert "type_secret" in str(caught.value)


def test_a_missing_file_and_a_folder_are_refused_without_a_path_in_the_message(
    tmp_path,
):
    for target in (tmp_path / "nope.txt", tmp_path):
        with pytest.raises(ToolError) as caught:
            secret_typing.load(str(target))
        assert str(tmp_path) not in str(caught.value)


@pytest.mark.parametrize("source", ["", "   ", "vault:", "vault:   "])
def test_an_empty_source_is_refused(source):
    with pytest.raises(ToolError, match="source"):
        secret_typing.load(source)


# ---------------------------------------------- a file that is never a source


def test_the_vault_the_audit_log_and_the_token_are_never_read(home):
    state = home / ".stealth-mcp"
    (state / "vault.json").write_text(MARKER, encoding="utf-8")
    (state / "vault-audit.jsonl").write_text(MARKER, encoding="utf-8")
    for name in ("vault.json", "vault-audit.jsonl", "backend.token"):
        with pytest.raises(ToolError) as caught:
            secret_typing.load(str(state / name))
        assert MARKER not in str(caught.value)
        assert "refuses to read" in str(caught.value)


def test_the_vault_is_refused_wherever_it_was_moved_to(tmp_path, monkeypatch):
    moved = tmp_path / "elsewhere" / "my-vault.json"
    moved.parent.mkdir()
    moved.write_text(f"{MARKER}\n", encoding="utf-8")
    monkeypatch.setattr(vault_store, "VAULT_PATH", moved)
    monkeypatch.setattr(
        vault_store, "AUDIT_PATH", tmp_path / "elsewhere" / "audit.jsonl"
    )

    with pytest.raises(ToolError, match="vault"):
        secret_typing.load(str(moved))


def test_a_file_in_a_chrome_profile_is_refused(tmp_path):
    profile = tmp_path / "some" / "profile"
    profile.mkdir(parents=True)
    (profile / profile_seed.MARKER_NAME).write_text("{}", encoding="utf-8")
    inside = profile / "pw.txt"
    inside.write_text(f"{MARKER}\n", encoding="utf-8")

    with pytest.raises(ToolError, match="refuses to read"):
        secret_typing.load(str(inside))


@pytest.mark.parametrize("name", [".env", ".netrc"])
def test_a_file_named_like_a_credential_store_is_refused(tmp_path, name):
    path = _file(tmp_path, f"{MARKER}\n", name=name)

    with pytest.raises(ToolError, match="refuses to read"):
        secret_typing.load(str(path))


def test_ssh_keys_are_refused(home):
    key = home / ".ssh" / "id_ed25519"
    key.parent.mkdir()
    key.write_text(f"{MARKER}\n", encoding="utf-8")

    with pytest.raises(ToolError, match="refuses to read"):
        secret_typing.load(str(key))


# --------------------------------------------------------------- the vault


def test_a_vault_login_gives_its_password_and_its_entry():
    unlocked_vault({"work": password_entry(password=MARKER, hosts=["a.example"])})

    loaded = secret_typing.load("vault:work")

    assert loaded.secret.reveal() == MARKER
    assert loaded.entry is not None
    assert loaded.entry["hosts"] == ["a.example"]
    assert loaded.label == "work"


def test_a_locked_vault_gives_nothing():
    unlocked_vault({"work": password_entry(password=MARKER)})
    vault_store.lock()

    with pytest.raises(vault_store.VaultLocked):
        secret_typing.load("vault:work")


def test_an_unknown_label_is_refused_naming_the_way_to_list_them():
    unlocked_vault({"work": password_entry(password=MARKER)})

    with pytest.raises(ToolError, match="list_logins") as caught:
        secret_typing.load("vault:nope")

    assert MARKER not in str(caught.value)


def test_a_provider_login_has_no_password_of_its_own():
    unlocked_vault(
        {"work": password_entry(password=MARKER), "shop": provider_entry(via="work")}
    )

    with pytest.raises(ToolError, match="another login"):
        secret_typing.load("vault:shop")


def test_a_frozen_login_is_not_typed():
    unlocked_vault({"work": password_entry(password=MARKER, frozen="2026-01-01")})

    with pytest.raises(ToolError, match="frozen") as caught:
        secret_typing.load("vault:work")

    assert MARKER not in str(caught.value)


# ----------------------------------------------------------------- masking


def test_a_file_secret_is_registered_so_every_sink_masks_it(tmp_path):
    secret_registry.clear()
    assert secret_registry.redact(f"x {MARKER} y") == f"x {MARKER} y"

    secret_typing.load(str(_file(tmp_path, f"{MARKER}\n")))

    assert secret_registry.redact(f"x {MARKER} y") == f"x {secret_registry.MASK} y"


def test_the_secret_does_not_render_by_accident(tmp_path):
    loaded = secret_typing.load(str(_file(tmp_path, f"{MARKER}\n")))

    assert MARKER not in repr(loaded)
    assert MARKER not in str(loaded)
    assert MARKER not in f"{loaded.secret}"
