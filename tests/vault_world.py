"""A real backend and a real ``stealthy`` CLI under an isolated home, for tests of the
login vault that must cross a process boundary.

``release_gate_harness._isolated_env`` moves ``Path.home()`` (and with it
``~/.stealth-mcp``: the vault, the token, the registry) into a temp directory, so
nothing here can reach the real vault. :class:`World` makes a vault there with a cheap
KDF, starts a backend process on a free port, records it in the isolated registry (a
backend started by hand is not recorded by anyone else), unlocks and locks it the way
``stealthy login unlock`` does, and runs ``stealthy login ...`` with a pipe for stdin and
a hard timeout (a hang is a FAILED node, never a stuck suite). Only the one backend
process it started is ever stopped.
"""

from __future__ import annotations

import base64
import http.client
import socket
import subprocess
import sys
import time
from typing import TYPE_CHECKING

import httpx
import pytest

import vault_helpers
from release_gate_harness import _isolated_env
from stealth_chrome_devtools_mcp.embedded import (
    backend_registry,
    backend_token,
    display_context,
    singleton,
    vault_crypto,
    vault_routes,
    vault_store,
)
from vault_helpers import PASSPHRASE

if TYPE_CHECKING:
    from pathlib import Path

#: The most a CLI run may take. The defect was an endless block; a healthy refusal or
#: a write through the backend is a second or two.
CLI_TIMEOUT_S = 90
BOOT_TIMEOUT_S = 120


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _answers_http(port: int) -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/")
        connection.getresponse().read()
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()
    return True


class World:
    """An isolated home, its vault, a backend process, and a way to run the CLI."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.state = self.home / ".stealth-mcp"
        self.state.mkdir(parents=True)
        for name in ("session-root", "logs", "clones"):
            (root / name).mkdir()
        self.env = _isolated_env(
            home_dir=self.home,
            session_root=root / "session-root",
            log_dir=root / "logs",
            clone_dir=root / "clones",
        )
        self.vault = self.state / "vault.json"
        self.port = 0
        self.process: subprocess.Popen[bytes] | None = None
        self.key = b""
        self.log = root / "backend.log"

    # ---- the vault, made here with a cheap KDF ----

    def make_vault(self, entries: dict[str, dict]) -> None:
        """Write the isolated home's vault, with a cheap KDF (the header carries its
        own cost, so everything that opens it later follows)."""
        saved = (vault_crypto.SCRYPT_N, vault_store.VAULT_PATH)
        vault_crypto.SCRYPT_N = 2**10
        vault_store.VAULT_PATH = self.vault
        try:
            self.key = vault_helpers.make_vault(entries)
        finally:
            vault_crypto.SCRYPT_N, vault_store.VAULT_PATH = saved

    def entries(self) -> dict[str, dict]:
        document = vault_crypto.read_file(self.vault)
        key = vault_crypto.derive_key(PASSPHRASE, document)
        return vault_crypto.open_sealed(key, document)["entries"]

    # ---- the backend ----

    def start_backend(self) -> None:
        self.port = _free_port()
        command = [
            sys.executable,
            "-m",
            "stealth_chrome_devtools_mcp",
            "--transport",
            "http",
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
        ]
        with self.log.open("w", encoding="utf-8") as sink:
            self.process = subprocess.Popen(
                command,
                stdout=sink,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=self.env,
            )
        deadline = time.monotonic() + BOOT_TIMEOUT_S
        while time.monotonic() < deadline:
            if _answers_http(self.port):
                break
            if self.process.poll() is not None:
                pytest.fail(
                    "the backend died at start:\n"
                    + self.log.read_text(encoding="utf-8", errors="replace")
                )
            time.sleep(0.25)
        else:
            pytest.fail("the backend never answered")
        backend_registry.record_backend(
            self.state / "server.json",
            port=self.port,
            version=singleton._server_version(),
            pid=self.process.pid,
            source_fingerprint=None,
            display_context=display_context.display_context(),
        )

    def stop_backend(self) -> None:
        process = self.process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)

    def post(self, path: str, body: object = None, method: str = "POST"):
        headers = backend_token.auth_headers(self.state / "backend.token")
        with httpx.Client(trust_env=False, timeout=30) as client:
            return client.request(
                method,
                f"http://127.0.0.1:{self.port}{path}",
                json=body,
                headers=headers,
            )

    def unlock(self) -> None:
        reply = self.post(
            vault_routes.UNLOCK_PATH,
            {"key": base64.b64encode(self.key).decode("ascii"), "ttl_seconds": None},
        )
        assert reply.status_code == 200, reply.text

    def lock(self) -> None:
        assert self.post(vault_routes.LOCK_PATH).status_code == 200

    # ---- the CLI, with a pipe and no terminal ----

    def cli(self, *argv: str, stdin: str = "", timeout: float = CLI_TIMEOUT_S):
        """``(returncode, stdout, stderr, seconds)`` of ``stealthy login ...`` run with
        a pipe for stdin. A run that does not end is a failed node."""
        started = time.monotonic()
        try:
            done = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "stealth_chrome_devtools_mcp.cli",
                    "login",
                    *argv,
                ],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self.env,
                check=False,
            )
        except subprocess.TimeoutExpired:
            pytest.fail(
                f"`stealthy login {' '.join(argv)}` did not end in {timeout:g}s: it "
                "is waiting for input that cannot come (no terminal)"
            )
        assert "Traceback (most recent call last)" not in done.stderr, done.stderr
        return done.returncode, done.stdout, done.stderr, time.monotonic() - started
