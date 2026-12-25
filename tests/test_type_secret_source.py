"""Where ``type_secret`` takes a secret from (no browser).

``source`` is a local file (its first line is the secret); ``vault:LABEL`` is refused.
What these tests pin is everything that happens BEFORE a key is typed:

* a file is read through the path-confinement rules, so it is never the vault, the
  audit log, the backend token, a Chrome profile or any other secret location, wherever
  they were moved to, and what it holds is bounded and read as one line;
* a ``vault:`` source is refused, never read: the password would sit in a tab the agent
  can script, and the ``login`` tool is the way to type a stored one;
* the secret is registered with :mod:`secret_registry` before anything uses it, so every
  log, debug and error-report sink masks it from then on;
* nothing a refusal says carries the secret.
"""

from __future__ import annotations

import os
import stat as stat_module
import sys
import threading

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
from vault_helpers import password_entry, reset, unlocked_vault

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


def test_a_file_larger_than_a_password_file_is_refused_not_read_from_its_start(
    tmp_path,
):
    path = _file(tmp_path, f"{MARKER}\n" + "x" * (secret_typing.MAX_FILE_BYTES * 4))

    with pytest.raises(ToolError, match="larger than") as caught:
        secret_typing.load(str(path))

    assert MARKER not in str(caught.value)


def _loads_within(source: str, seconds: float = 10.0) -> BaseException | None:
    """What ``load(source)`` raised, or a failure if it had not returned in
    ``seconds`` (a read of a pipe that has no writer waits for ever)."""
    outcome: list[BaseException | None] = []

    def run() -> None:
        try:
            secret_typing.load(source)
            outcome.append(None)
        except BaseException as error:  # noqa: BLE001  PERMANENT(the test reports what was raised)
            outcome.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), (
        "load() hung: it opened a file that is not a regular one"
    )
    return outcome[0]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe (POSIX)")
def test_a_named_pipe_is_refused_at_once_and_never_opened(tmp_path):
    fifo = tmp_path / "secrets" / "pw.fifo"
    fifo.parent.mkdir()
    os.mkfifo(fifo)

    error = _loads_within(str(fifo))

    assert isinstance(error, ToolError)
    assert "regular file" in str(error)


def test_a_file_the_system_says_is_not_regular_is_never_opened(tmp_path, monkeypatch):
    """The portable form of the named-pipe case: whatever kind of file it is, the kind is
    read from ``stat`` (which opens nothing) and anything but a regular file is refused
    before ``open``, because opening a pipe waits for a writer."""
    path = _file(tmp_path, f"{MARKER}\n")
    real_stat = type(path).stat

    def stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self.name != path.name:
            return result
        return os.stat_result((stat_module.S_IFIFO | 0o600, *tuple(result)[1:]))

    def never_open(self, *args, **kwargs):
        raise AssertionError("opened a file that is not a regular one")

    monkeypatch.setattr(type(path), "stat", stat)
    monkeypatch.setattr(type(path), "open", never_open)

    with pytest.raises(ToolError, match="regular file"):
        secret_typing.load(str(path))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows device names")
@pytest.mark.parametrize("source", ["CON", "NUL", "COM1", r"\\.\pipe\anything"])
def test_a_device_or_pipe_name_is_refused_at_once(source):
    error = _loads_within(source)

    assert isinstance(error, ToolError)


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


@pytest.mark.parametrize(
    "source", ["vault:work", "VAULT:work", "  vault:work ", "vault:nope", "vault:"]
)
def test_a_vault_source_is_refused_and_points_at_the_login_tool(source):
    """A stored password typed into the agent's OWN tab can be read back by any script
    the agent ran in it (``btoa(pw.value)``, a key listener installed first), which no
    masking can stop; the ``login`` tool types it in a tab the agent cannot reach."""
    unlocked_vault({"work": password_entry(password=MARKER, hosts=["a.example"])})

    with pytest.raises(ToolError, match=r"source.*`login`") as caught:
        secret_typing.load(source)

    assert MARKER not in str(caught.value)


def test_a_vault_source_reads_no_password_and_registers_none():
    unlocked_vault({"work": password_entry(password=MARKER, hosts=["a.example"])})
    secret_registry.clear()

    with pytest.raises(ToolError):
        secret_typing.load("vault:work")

    assert secret_registry.redact(f"x {MARKER} y") == f"x {MARKER} y"


# ----------------------------------------------------------------- masking


def test_a_file_secret_is_registered_so_every_sink_masks_it(tmp_path):
    secret_registry.clear()
    assert secret_registry.redact(f"x {MARKER} y") == f"x {MARKER} y"

    secret_typing.load(str(_file(tmp_path, f"{MARKER}\n")))

    assert secret_registry.redact(f"x {MARKER} y") == f"x {secret_registry.MASK} y"


def test_a_file_secret_is_masked_for_a_bounded_time_and_then_forgotten(
    tmp_path, monkeypatch
):
    """It used to stay registered until the vault locked, which with no vault is for the
    life of the backend: any four-character string a file held would be masked in every
    later answer for ever."""
    monkeypatch.setattr(secret_typing, "SECRET_TTL_SECONDS", 0.3)
    secret_registry.clear()

    secret_typing.load(str(_file(tmp_path, f"{MARKER}\n")))
    assert secret_registry.redact(MARKER) == secret_registry.MASK

    import time

    time.sleep(0.7)
    assert secret_registry.redact(MARKER) == MARKER


def test_the_default_lifetime_is_minutes_not_for_ever():
    assert secret_typing.SECRET_TTL_SECONDS == 30 * 60  # the tool text says 30 minutes


@pytest.mark.parametrize("word", ["true", "null", "success", "instance_id"])
def test_a_word_of_the_servers_own_answers_is_refused_and_registers_nothing(
    tmp_path, word
):
    secret_registry.note_protocol_words(["instance_id"])
    secret_registry.clear()

    with pytest.raises(ToolError, match="in its own answers") as caught:
        secret_typing.load(str(_file(tmp_path, f"{word}\n")))

    assert word not in str(caught.value)
    assert secret_registry.redact(f"x {word} y") == f"x {word} y"


def test_the_secret_does_not_render_by_accident(tmp_path):
    loaded = secret_typing.load(str(_file(tmp_path, f"{MARKER}\n")))

    assert MARKER not in repr(loaded)
    assert MARKER not in str(loaded)
    assert MARKER not in f"{loaded.secret}"


# ------------------------------------------------------------ what the tool says


def test_the_tool_description_claims_no_more_than_it_gives():
    from stealth_chrome_devtools_mcp.embedded.tool_sections import element_interaction

    doc = element_interaction.type_secret.__doc__ or ""

    assert "vault:LABEL" not in doc  # not a source
    assert "`login`" in doc  # where a stored password is typed
    assert "NOT give" in doc
    assert "script YOU run" in doc  # the read-back it does not stop
    assert "how long the call takes" in doc  # the length it does not hide
