"""THE one home for "who may talk to the HTTP backend" (F-1018): a bearer token.

F-1013's Host/Origin guard keeps a WEB PAGE out of the backend. It does nothing
about another process on the machine: any local process, and any other OS user,
could ``initialize`` a session and call ``create_python_binding`` (``exec`` in
the backend) or read cookies. This module closes that with the smallest thing
that does: a random secret in a file only the current OS user can read, which
the backend demands as ``Authorization: Bearer <secret>`` and every first-party
client sends.

**One file, one token, per user — not per backend.** The backend registry holds
one entry per (display context, identity), so a headless and a desktop backend
and two source identities coexist. A token minted at each backend's startup would
make the newest one lock out every client of its siblings, and ``stealthy`` would
have to know WHICH backend's token to send. So the file is created once, by the
first backend that starts (:func:`ensure`, run before it binds its port, which is
why no client ever finds a listening backend without a token file), and REUSED
while it is well-formed; every backend and client of the user reads the same
file. Rotating it is deleting it and restarting the backends.

**Where it lives and who can read it.** ``<state dir>/backend.token``. POSIX:
mode ``0600``, created that way (never widened and narrowed after the secret is
written). Windows: the default ACL inherits Modify for other principals — on the
measuring machine that included a ``CodexSandboxUsers`` group — so the file is
created empty, its DACL is replaced with a protected one holding the current
user's SID alone (full control) in a single ``SetNamedSecurityInfoW`` call, and
only THEN is the secret written. The secret
is written to a scratch name and hard-linked into place, so a concurrent reader
sees the whole file or no file, and the loser of a creation race reads the
winner's token instead of overwriting it.

**Fail closed on the server, fail soft on the client.** :func:`ensure` raises
``ToolError`` (the one error convention) when it cannot make the file owner-only
or finds a file it must not trust, and the backend does not serve: an
unauthenticated backend is exactly what this exists to prevent. :func:`read` and
:func:`auth_headers` never raise — a client with no readable token sends no
header and the backend answers 401, which is the true, diagnosable outcome
(:data:`UNAUTHORIZED`), rather than a crash in the proxy's cold start.

**Proof that a listener is ours (T-22231).** The bearer token is a shared secret for a
loopback socket, not a channel binding, and the probes, the heartbeat and the stdio
proxy send it to a recorded port before anything has shown who answers there. So the
proof is NOT made with it: a second secret, ``<state dir>/backend.proof`` (owner-only,
made when the token is and replaced with it, and tagged with a hash of the token it was
made for, so a secret that outlived its token is stale to both sides), keys
:func:`prove`, and it is never sent anywhere. The CLI's secret-bearing requests make the
check FIRST: a fresh random nonce, unauthenticated, to :data:`PROOF_PATH`, which the
middleware answers itself with ``HMAC-SHA256(proof secret, domain + port + 0 + nonce)``.
The port is the one the answering socket is bound to (the ASGI ``server`` of the scope,
never the ``Host`` header) and the one the client dialled, so a proof relayed from a
real backend by a listener on another port does not verify. Only a process that holds
the proof file can make the answer; a bearer token learnt from a probe is no help, and
nothing about the secret is learnt from a nonce and its proof. Nothing is sent to a
listener that fails it. A backend of an older preview has no proof file and no route: it
fails the check too, and the refusal says so and names ``stealthy restart``. The same
account's own processes can read the file, as they can read the browser profiles.

A leaf: stdlib at module level, ``starlette`` (already a dependency of FastMCP)
only inside the factory that needs it, and ``backend_registry`` for the state
dir and ``tool_errors`` for the error. It imports neither ``server`` nor any
client; the clients (``backend_client``, ``backend_probe``) import it.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import stat
import sys
import threading
import time
import urllib.parse
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import backend_registry
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    import httpx
    from starlette.middleware import Middleware
    from starlette.types import ASGIApp, Receive, Scope, Send

_logger = logging.getLogger("stealth.backend_token")

TOKEN_FILE_NAME = "backend.token"  # noqa: S105  PERMANENT(a file NAME, not a secret)
PROOF_FILE_NAME = "backend.proof"

#: The one request header, and the scheme the backend accepts in it.
AUTH_HEADER = "authorization"
SCHEME = "Bearer"

#: The one unauthenticated request the backend answers: ``GET`` with ``?nonce=<hex>``.
PROOF_PATH = "/_stealth/backend/proof"
_PROOF_DOMAIN = b"stealth-backend-proof\0"
_PID_DOMAIN = b"stealth-backend-pid\0"
#: The backend also says which process it is, in headers a client from before this
#: change ignores: ``PID_HEADER`` holds the pid and ``PID_PROOF_HEADER`` an HMAC of
#: ``(port, nonce, pid)`` under the same secret, so the pid is the backend's own word
#: and not a registry's (T-23694). A backend from before it sends neither.
PID_HEADER = "x-stealth-backend-pid"
PID_PROOF_HEADER = "x-stealth-backend-pid-proof"
_NONCE = re.compile(r"[0-9a-f]{16,64}")

#: What a 401 from the backend means, in the words every client shows. One
#: sentence so the CLI, the proxy log and the docs cannot drift apart.
UNAUTHORIZED = (
    "the backend refused the request: missing or wrong bearer token "
    f"(read from <state dir>/{TOKEN_FILE_NAME}; a backend started by another "
    "OS user or under another home has a different one); if it keeps refusing, "
    "run `stealthy restart`"
)

#: The body of the 401 :class:`BearerTokenMiddleware` writes, and with the
#: ``www-authenticate`` scheme below the only thing that tells it from some other
#: auth-protected server's 401 on a port our dead backend used to hold.
UNAUTHORIZED_BODY = b'{"error":"unauthorized"}'

#: ``secrets.token_urlsafe(32)`` is 43 characters of this alphabet. A file that
#: is shorter or longer or holds anything else (empty, hand-edited, appended to,
#: truncated) is not a token and is replaced rather than trusted.
_TOKEN_BYTES = 32
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")

#: The proof file holds ``<secret>.<tag>``: the tag is the first 8 hex characters of
#: SHA-256 of the token it was made WITH, so a secret that outlived its token (a
#: backend that read the old file as another rotated the token) is told from a
#: current one, and so is the old format, which has no tag.
_PROOF_RE = re.compile(r"([A-Za-z0-9_-]{43})\.([0-9a-f]{8})")

#: At most one refusal is logged per this many seconds: a local process hammering
#: the port must not turn the backend's log into the thing it is flooded through.
_LOG_EVERY_SECONDS = 60.0

# Win32 values, spelled out because the type gate also runs on Linux.
_SDDL_REVISION_1 = 1
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_ERROR_FILE_NOT_FOUND = 2
_ERROR_PATH_NOT_FOUND = 3
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_TOKEN_QUERY = 0x0008  # TOKEN_QUERY
_TOKEN_USER = 1  # TOKEN_INFORMATION_CLASS.TokenUser
_TOKEN_OWNER = 4  # TOKEN_INFORMATION_CLASS.TokenOwner


def token_path() -> Path:
    """The token file. Resolved on every call, not at import, so a test (or an
    isolated backend under another home) that redirects the state dir is honoured."""
    return backend_registry.STATE_DIR / TOKEN_FILE_NAME


def proof_path(token_file: Path | None = None) -> Path:
    """The proof secret's file: next to the token's (the state dir's by default)."""
    return (token_file or token_path()).with_name(PROOF_FILE_NAME)


# ---------------------------------------------------------------- the file


def ensure(path: Path | None = None) -> str:
    """The user's token, created if it does not exist yet (server side).

    Raises ``ToolError`` when the file cannot be made owner-only or is not ours.
    """
    path = path or token_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolError(f"cannot create the state dir {path.parent}: {exc}") from exc
    _refuse_a_foreign_file(path)
    existing = _read_file(path)
    if existing is not None:
        _owner_only(path)  # idempotent: tightens a file someone widened
        return existing
    token, mine = _create(path)
    if mine:  # a new token takes a new proof secret with it: one rotation
        _drop_a_stale_proof(path, token)
    return token


def _drop_a_stale_proof(token_file: Path, token: str) -> None:
    """Remove the proof file unless it is already made for ``token``: another backend
    that adopted the new token may have made its proof between our creating the token
    and this call, and that one is the current proof, not a stale one."""
    proof = proof_path(token_file)
    if _read_file(proof, _tag_of(token)) is None:
        proof.unlink(missing_ok=True)


def ensure_proof(path: Path | None = None, token: str | None = None) -> str:
    """The proof secret (server side), created if it is not there yet, owner-only, in
    the file next to the token's. Raises ``ToolError`` as :func:`ensure` does.

    The file is good only if its tag is the token's: the ``token`` given (the one the
    caller enforces) or, with none, the current one. A mismatch reads the file once
    more (and the token, when none was given: another backend may be rotating them at
    this moment); one that still does not match, or a file with no tag (an older
    preview's), is stale. It is replaced by :func:`_create`, never removed first: a
    removal could take the file another backend made in the meantime, and that
    backend's secret would then be in no file. The one that loses the creation race
    reads the winner's secret instead."""
    token_file = path or token_path()
    path = proof_path(token_file)
    _refuse_a_foreign_file(path)
    for _attempt in range(2):
        tag = _tag_of(token or ensure(token_file))
        existing = _read_file(path, tag)
        if existing is not None:
            _owner_only(path)
            return existing
    return _create(path, tag)[0]


def _tag_of(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:8]


def read(path: Path | None = None) -> str | None:
    """The token a client should send, or ``None``. Never raises."""
    return _read_file(path or token_path())


def read_proof(path: Path | None = None) -> str | None:
    """The proof secret a client checks an answer with, or ``None`` (no file, a file
    of an older preview, or one made for another token). Never raises. It is read to
    compute a check and is never sent."""
    token = read(path)
    return _read_file(proof_path(path), _tag_of(token)) if token else None


def is_our_refusal(headers: Mapping[str, str], body: bytes) -> bool:
    """True iff a 401's ``headers`` and ``body`` are the ones
    :class:`BearerTokenMiddleware` writes (see :data:`UNAUTHORIZED_BODY`): the
    backend client's test that the 401 it got is OUR backend's, not a stranger's."""
    return body == UNAUTHORIZED_BODY and headers.get("www-authenticate") == SCHEME


def auth_headers(path: Path | None = None) -> dict[str, str]:
    """``{"Authorization": "Bearer <token>"}``, or ``{}`` when there is no token.

    ``{}`` and not an error: against a backend that predates the token (an old
    adopted backend) no header is the correct request, and against one that
    enforces it the 401 names the cause (:data:`UNAUTHORIZED`).
    """
    token = read(path)
    return {AUTH_HEADER: f"{SCHEME} {token}"} if token else {}


def _read_file(path: Path, tag: str | None = None) -> str | None:
    """The secret in ``path``: a bare token, or with ``tag`` the secret of a
    ``<secret>.<tag>`` proof file whose tag is that one. ``None`` otherwise."""
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None
    if tag is None:
        return text if _TOKEN_RE.fullmatch(text) else None
    found = _PROOF_RE.fullmatch(text)
    return found[1] if found and found[2] == tag else None


def _refuse_a_foreign_file(path: Path) -> None:
    """A token file another user owns is not ours to trust or to tighten.

    POSIX compares the file's uid with ours; Windows compares the owner SID with
    the SIDs this process makes files with (:func:`_file_owner_sid`,
    :func:`_own_sids`). A file that is not there is nothing to refuse, and on
    Windows an owner that cannot be read is refused (fail closed) rather than
    assumed to be ours.
    """
    if sys.platform == "win32":
        try:
            owner = _file_owner_sid(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ToolError(
                _unverifiable(path, f"its owner could not be read ({exc})")
            ) from exc
        try:
            mine = _own_sids()
        except OSError as exc:
            raise ToolError(
                _unverifiable(path, f"this process's SID could not be read ({exc})")
            ) from exc
        if owner not in mine:
            raise ToolError(_foreign_owner(path, f"SID {owner}"))
        return
    try:
        owner_uid = path.stat().st_uid
    except OSError:
        return
    if owner_uid != os.geteuid():
        raise ToolError(_foreign_owner(path, f"uid {owner_uid}"))


def _unverifiable(path: Path, why: str) -> str:
    return (
        f"{path}: {why}; refusing to serve with a token that may be readable by "
        "another user. Remove it and start the backend again."
    )


def _foreign_owner(path: Path, who: str) -> str:
    return (
        f"{path} is owned by another user ({who}); refusing to serve "
        "with a token that user can read. Remove it and start the backend again."
    )


def _current_proof(path: Path, tag: str | None) -> str | None:
    """The secret in the proof file ``path`` when it is made for the token file's
    CURRENT token, else ``None``. A caller that holds a token read before a rotation
    asks for a proof tagged for that old token, finds this one "stale" by its own tag,
    and must not replace it: every backend that answers with it would then fail the
    proof until one is restarted. Only a proof (``tag``) has such a file."""
    if tag is None:
        return None
    current = _read_file(path.with_name(TOKEN_FILE_NAME))
    return _read_file(path, _tag_of(current)) if current else None


def _create(path: Path, tag: str | None = None) -> tuple[str, bool]:
    """Write a new secret: scratch file made owner-only FIRST, secret second, hard
    link into place so the final name is never half-written. ``(secret, True)`` when
    this call made the file, ``(the winner's secret, False)`` when another did. A
    ``tag`` makes it a proof file (``<secret>.<tag>``, see :data:`_PROOF_RE`)."""
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    scratch = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        descriptor = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            _owner_only(scratch)  # before the secret is in the file
            handle.write(token if tag is None else f"{token}.{tag}")
        try:
            os.link(scratch, path)
        except FileExistsError:
            # Lost the race to another backend: theirs is the token. A
            # file that is NOT a token (empty, truncated, hand-edited) is
            # replaced instead of trusted; the answer is then whatever is in
            # the file now, so a second repairer converges on the last writer.
            winner = _read_file(path, tag)
            if winner is None and (current := _current_proof(path, tag)) is not None:
                return current, False  # not ours to replace: it is the current token's
            if winner is None:
                scratch.replace(path)
                winner = _read_file(path, tag) or token
            return winner, winner == token
        else:
            return token, True
    except OSError as exc:
        raise ToolError(f"cannot create the backend secret file {path}: {exc}") from exc
    finally:
        scratch.unlink(missing_ok=True)


def _owner_only(path: Path) -> None:
    """Make ``path`` readable and writable by the current user alone, or raise."""
    try:
        if sys.platform == "win32":
            _owner_only_windows(path)
        else:
            path.chmod(0o600)
            mode = stat.S_IMODE(path.stat().st_mode)
            if mode & 0o077:
                raise ToolError(f"{path} is mode {mode:o} and could not be narrowed")
    except OSError as exc:
        raise ToolError(f"cannot restrict {path} to the current user: {exc}") from exc


def owner_only(path: Path) -> None:
    """The public spelling of :func:`_owner_only`, for the other secret files this
    package keeps in the state dir (the login vault): one way to narrow a file."""
    _owner_only(path)


def _owner_only_windows(path: Path) -> None:
    """Replace the file's DACL, in one call, with a protected one holding a single
    ACE: full control for the current user's SID. Nothing is inherited and every
    explicit ACE already on the file is dropped, so a widened file is narrowed by
    the same call that secures a new one (``icacls /grant:r`` replaces only the
    named principal's entry, which would leave a widened ACL widened)."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    advapi32.GetSecurityDescriptorDacl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.BOOL),
    ]
    advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    # D:P = a protected DACL (no inheritance); one allow-ACE, FA = full control.
    sddl = f"D:P(A;;FA;;;{_user_sid()})"
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, _SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        raise OSError("ConvertStringSecurityDescriptorToSecurityDescriptorW failed")
    try:
        present, defaulted = wintypes.BOOL(), wintypes.BOOL()
        dacl = ctypes.c_void_p()
        if not advapi32.GetSecurityDescriptorDacl(
            descriptor,
            ctypes.byref(present),
            ctypes.byref(dacl),
            ctypes.byref(defaulted),
        ):
            raise OSError("GetSecurityDescriptorDacl failed")
        failed = advapi32.SetNamedSecurityInfoW(
            str(path),
            _SE_FILE_OBJECT,
            _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
            None,
            None,
            dacl,
            None,
        )
        if failed:
            raise OSError(f"SetNamedSecurityInfoW failed (error {failed})")
    finally:
        kernel32.LocalFree(descriptor)


def _own_sids() -> frozenset[str]:
    """The SIDs a file this process creates can be owned by: the token's user and
    its default owner. They differ in an elevated admin process, whose files are
    owned by the Administrators group (``S-1-5-32-544``), so comparing with the user
    alone would refuse the backend's own token on its next start."""
    return frozenset({_user_sid(), _token_sid(_TOKEN_OWNER)})


def _user_sid() -> str:
    """The current process token's user SID as a string (``S-1-5-21-...``)."""
    return _token_sid(_TOKEN_USER)


def _token_sid(info_class: int) -> str:
    """The SID a ``TOKEN_USER`` or ``TOKEN_OWNER`` of this process's token names.
    Both structures start with the SID pointer."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    process_token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(process_token)
    ):
        raise OSError("OpenProcessToken failed")
    try:
        needed = wintypes.DWORD()
        advapi32.GetTokenInformation(
            process_token, info_class, None, 0, ctypes.byref(needed)
        )
        buffer = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(
            process_token, info_class, buffer, needed, ctypes.byref(needed)
        ):
            raise OSError("GetTokenInformation failed")
        return _sid_string(ctypes.c_void_p.from_buffer(buffer).value)
    finally:
        kernel32.CloseHandle(process_token)


def _sid_string(sid_pointer: int | None) -> str:
    """A SID, by pointer, as its string form (``S-1-5-21-...``). ``OSError`` when
    the conversion fails, including for a NULL pointer."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    text = wintypes.LPWSTR()
    if not advapi32.ConvertSidToStringSidW(sid_pointer, ctypes.byref(text)):
        raise OSError("ConvertSidToStringSidW failed")
    try:
        return str(text.value)
    finally:
        kernel32.LocalFree(text)


def _file_owner_sid(path: Path) -> str:
    """The SID that OWNS ``path`` as a string. ``FileNotFoundError`` when it is
    not there; ``OSError`` for any other failure to read the owner."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    pointer = ctypes.POINTER(ctypes.c_void_p)
    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        pointer,
        pointer,
        pointer,
        pointer,
        pointer,
    ]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    failed = advapi32.GetNamedSecurityInfoW(
        str(path),
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        None,
        None,
        ctypes.byref(descriptor),
    )
    if failed in (_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND):
        raise FileNotFoundError(str(path))
    if failed:
        raise OSError(f"GetNamedSecurityInfoW failed (error {failed})")
    try:
        # The owner SID points INTO the descriptor, so read it before freeing.
        return _sid_string(owner.value)
    finally:
        kernel32.LocalFree(descriptor)


# ---------------------------------------------------------------- the guard


class BearerTokenMiddleware:
    """Pure ASGI: every HTTP request must carry ``Authorization: Bearer <token>``.

    Compared in constant time. A missing header, another scheme and a wrong value
    are all the same 401, so the answer says nothing about which. Lifespan scopes
    pass through (the app must still start), websockets are closed.
    """

    def __init__(self, app: ASGIApp, token: str, proof: str | None = None) -> None:
        self.app = app
        self._proof = proof
        self._expected = f"{SCHEME} {token}".encode("ascii")
        self._last_logged = float("-inf")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if (
            scope["type"] == "http"
            and scope["path"] == PROOF_PATH
            and scope["method"] == "GET"
            and self._proof is not None
        ):
            await self._prove(scope, send, self._proof)
            return
        if scope["type"] == "http" and self._allowed(scope):
            await self.app(scope, receive, send)
            return
        self._note_refusal(scope)
        if scope["type"] == "http":
            await _unauthorized(send)
        else:
            await send({"type": "websocket.close", "code": 1008})

    async def _prove(self, scope: Scope, send: Send, secret: str) -> None:
        """Answer :data:`PROOF_PATH`: the proof of the nonce, made for the port THIS
        socket is bound to (the server's own ``scope["server"]``, never a Host header,
        which the caller writes), or a 400 for anything that is not a fresh hex nonce.
        The only answer given without a token."""
        query = urllib.parse.parse_qs(scope.get("query_string", b"").decode("latin-1"))
        nonce = (query.get("nonce") or [""])[0]
        server = scope.get("server")
        port = server[1] if server and isinstance(server[1], int) else None
        ok = port is not None and bool(_NONCE.fullmatch(nonce))
        body = (
            proof_of(secret, port, nonce).encode("ascii")
            if ok and port is not None
            else b"bad nonce"
        )
        headers = [
            (b"content-type", b"text/plain"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]
        if ok and port is not None:
            pid = os.getpid()
            headers += [
                (PID_HEADER.encode("ascii"), str(pid).encode("ascii")),
                (
                    PID_PROOF_HEADER.encode("ascii"),
                    pid_proof_of(secret, port, nonce, pid).encode("ascii"),
                ),
            ]
        await send(
            {
                "type": "http.response.start",
                "status": 200 if ok else 400,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})

    def _allowed(self, scope: Scope) -> bool:
        presented = next(
            (v for k, v in scope["headers"] if k.lower() == AUTH_HEADER.encode()),
            b"",
        )
        return hmac.compare_digest(presented, self._expected)

    def _note_refusal(self, scope: Scope) -> None:
        now = time.monotonic()
        if now - self._last_logged < _LOG_EVERY_SECONDS:
            return
        self._last_logged = now
        _logger.warning(
            "refused a request with no valid bearer token: %s %s",
            scope.get("method", scope["type"]),
            scope.get("path", ""),
        )


def proof_of(secret: str, port: int, nonce: str) -> str:
    """The answer a backend that holds the proof ``secret`` and is bound to ``port``
    gives to ``nonce``. The port is in what is signed: an answer is good for the one
    socket it was made on, so a listener that relays it from another does not pass."""
    data = _PROOF_DOMAIN + str(port).encode("ascii") + b"\0" + nonce.encode("ascii")
    return hmac.new(secret.encode("ascii"), data, hashlib.sha256).hexdigest()


def pid_proof_of(secret: str, port: int, nonce: str, pid: int) -> str:
    """The HMAC that ties ``pid`` to one proof exchange: made under the proof secret
    for the port and the nonce, so only a holder of it can say which process it is."""
    data = (
        _PID_DOMAIN
        + str(port).encode("ascii")
        + b"\0"
        + nonce.encode("ascii")
        + b"\0"
        + str(pid).encode("ascii")
    )
    return hmac.new(secret.encode("ascii"), data, hashlib.sha256).hexdigest()


#: The whole proof exchange (connect, headers and every byte of the body) gets this many
#: seconds in all, unless the caller says otherwise. ``httpx`` times each read, not the
#: exchange: a listener that sends one byte every few tenths of a second would otherwise
#: hold the caller for (reads allowed) x (the read timeout).
PROOF_SECONDS = 5.0


def prove(
    client: httpx.Client,
    base_url: str,
    who: str = "the listener",
    *,
    seconds: float = PROOF_SECONDS,
) -> str | None:
    """``None`` when the listener at ``base_url`` ("scheme://host:port...") holds this
    user's proof secret and is bound to that port, else the sentence saying that
    ``who`` could not be shown to and that nothing was sent. Run it BEFORE a
    request that carries a password or a key; for the bearer token use
    ``backend_trust.vouch``, which asks this and remembers the listener.
    ``httpx.HTTPError`` from a refused connection, or from an exchange that does not
    finish in ``seconds`` (a stalled or dribbling listener), is the caller's to handle
    (a dead listener is not a stranger)."""
    return prove_pid(client, base_url, who, seconds=seconds)[0]


def prove_pid(
    client: httpx.Client,
    base_url: str,
    who: str = "the listener",
    *,
    seconds: float = PROOF_SECONDS,
) -> tuple[str | None, int | None]:
    """:func:`prove`, and the pid the backend gave in the proof when it gave one: the
    backend's own word for which process it is, signed under the secret (``None`` for
    a backend from before 2.1.72, which does not say). The pid is only returned with
    a proof that passed."""
    why, pid = _bounded(lambda stop: _unproven(client, base_url, stop), seconds)
    if why is None:
        return None, pid
    return Unproven(
        f"{who} could not be shown to be this user's backend ({why}); "
        "nothing was sent to it",
        answered=isinstance(why, _Answered),
    ), None


class Unproven(str):
    """The sentence :func:`prove_pid` refuses a listener with, and ONE more fact about
    it (T-24097): ``answered`` is true when the listener ANSWERED the proof request and
    what it answered is not a proof for this user and this port (a body that is not the
    proof, one that is encoded or too long, or bytes that are not HTTP). It is false
    where the listener did not answer in a way that says anything about it: this shell
    has no secret to check against, or the proof route is not there (HTTP 404, or the
    401 of 2.1.40 to 2.1.70: a backend from before the proof, or another program, which
    this cannot tell apart). Only ``answered`` is evidence that the listener is not this
    user's backend; a timeout, a refused connection and a dropped one raise instead and
    are no evidence at all."""

    answered: bool

    def __new__(cls, sentence: str, *, answered: bool) -> Unproven:
        self = super().__new__(cls, sentence)
        self.answered = answered
        return self


class _Answered(str):
    """A ``why`` that marks a listener that answered the proof request with something
    that is not a proof (:class:`Unproven`'s ``answered``)."""


def _bounded(
    work: Callable[[threading.Event], tuple[str | None, int | None]], seconds: float
) -> tuple[str | None, int | None]:
    """``work(stop)`` with ONE deadline over all of it. It runs on a thread the caller
    stops waiting for at ``seconds`` (a read that has not returned cannot be taken
    back, so the caller's clock is what is kept); ``stop`` is set then, and the thread
    ends at its next chunk of the body. ``httpx.ReadTimeout`` says it ran out."""
    import httpx

    stop = threading.Event()
    value: list[tuple[str | None, int | None]] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            value.append(work(stop))
        except BaseException as exc:  # noqa: BLE001  PERMANENT(re-raised on the caller's thread)
            errors.append(exc)

    worker = threading.Thread(target=run, name="backend-proof", daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        stop.set()
        raise httpx.ReadTimeout(
            f"the proof exchange did not finish within {seconds:g} s"
        )
    if errors:
        raise errors[0]
    return value[0]


#: Said when the listener has no proof route: our own backend from before 2.1.71 (the
#: proof came in that release: 2.1.40 to 2.1.70 answer their own 401, earlier ones a
#: 404), or another program. The first is cured by a restart, so the sentence says so.
_NO_PROOF = (
    "it did not answer the proof request (HTTP {status}): a backend from before "
    "2.1.71 (an older release, or an older preview) cannot prove itself, and "
    "`stealthy restart` replaces it; anything else is not this user's backend"
)


#: A proof is 64 hex characters; a listener that sends more is not ours, and no more
#: than this (plus one byte, to see it is over) is ever read from it.
_PROOF_BODY_CAP = 256

#: Said when the reply carries a ``Content-Encoding``. A proof is 64 plain characters
#: and is asked for unencoded, so no honest backend compresses it; a listener that does
#: is sending a body that grows in memory as it is decoded, and it is not read at all.
_ENCODED = (
    "it answered the proof request with an encoded body (a Content-Encoding header), "
    "which a proof, 64 plain hex characters, never is; anything that does so is not "
    "this user's backend, and `stealthy restart` starts one that is"
)


def _encoded(reply: httpx.Response) -> bool:
    """Whether the reply says its body is encoded in any way but ``identity``."""
    names = reply.headers.get("content-encoding", "").split(",")
    return any(name.strip().lower() not in ("", "identity") for name in names)


def _read_capped(reply: httpx.Response, stop: threading.Event) -> bytes | None:
    """The reply's body as the wire carries it (never decoded), or ``None`` when it is
    longer than the cap: by its ``Content-Length``, before a byte of it is read, or by
    reading it, which stops one byte past the cap."""
    declared = reply.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > _PROOF_BODY_CAP:
        return None
    body = b""
    for chunk in reply.iter_raw():
        body += chunk
        if len(body) > _PROOF_BODY_CAP or stop.is_set():
            return None
    return body


def _unproven(
    client: httpx.Client, base_url: str, stop: threading.Event
) -> tuple[str | None, int | None]:
    """``(sentence, None)`` when the listener is not shown to be ours, else
    ``(None, pid)``, with the pid the backend signed (``None`` when it said none)."""
    import httpx

    secret = read_proof()
    if not secret:
        return (
            f"this shell has no backend proof secret to check it against "
            f"({PROOF_FILE_NAME} is made when a backend starts; `stealthy restart` "
            "starts one)"
        ), None
    nonce = secrets.token_hex(16)
    parts = urllib.parse.urlsplit(base_url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    url = parts._replace(path=PROOF_PATH, query=f"nonce={nonce}", fragment="")
    # Asked for unencoded: httpx would otherwise send ``Accept-Encoding: gzip, deflate``
    # and inflate each chunk in full before the cap could be looked at.
    try:
        with client.stream(
            "GET", url.geturl(), headers={"Accept-Encoding": "identity"}
        ) as reply:
            if reply.status_code != 200:  # noqa: PLR2004  PERMANENT(HTTP OK)
                return _NO_PROOF.format(status=reply.status_code), None
            if _encoded(reply):
                return _Answered(_ENCODED), None
            body = _read_capped(reply, stop)
            said = (
                reply.headers.get(PID_HEADER, ""),
                reply.headers.get(PID_PROOF_HEADER, ""),
            )
    except httpx.RemoteProtocolError as exc:
        if not _not_http(exc):
            raise  # a connection closed before it said anything: no evidence
        return _Answered(_NOT_HTTP.format(port=port)), None
    # Bytes against bytes: ``compare_digest`` raises ``TypeError`` on a ``str`` with a
    # non-ASCII character, and a listener that is not ours writes what it likes. A body
    # past the cap is not a proof (a real one is 64 hex characters), whatever it holds.
    if body is None or not hmac.compare_digest(
        body.strip(), proof_of(secret, port, nonce).encode("ascii")
    ):
        return _Answered(
            "it answered the proof request with a proof that is not this user's, or "
            f"one made on another port than {port}: a backend started before an "
            "update, or by one that rotated the token since, answers so too and "
            "`stealthy restart` replaces it; anything else is not this user's backend"
        ), None
    return None, _signed_pid(secret, port, nonce, *said)


#: Said when the listener answers the proof request with bytes that are not an HTTP
#: response at all. No backend of ours, healthy or dying, sends those.
_NOT_HTTP = (
    "it answered the proof request with bytes that are not HTTP, which no backend of "
    "ours sends: another program is listening on port {port}, and `stealthy restart` "
    "starts a backend that can be named, on a free port"
)

#: What h11 (inside httpx) says of bytes that are not a response, as against a
#: connection that was closed or cut ("Server disconnected without sending a
#: response", "peer closed connection without sending complete message body", which a
#: backend that is dying does too and which say nothing about whose it was).
_NOT_HTTP_WORDS = ("illegal ", "malformed", "buffer too long")


def _not_http(exc: Exception) -> bool:
    """Whether the ``RemoteProtocolError`` is the listener sending bytes that are not
    HTTP, and not a connection that ended early. Anything it does not know is the
    second: no evidence."""
    return any(word in str(exc).lower() for word in _NOT_HTTP_WORDS)


def _signed_pid(secret: str, port: int, nonce: str, pid: str, proof: str) -> int | None:
    """The pid a backend signed in this exchange, or ``None`` for one that said none
    (from before 2.1.72) or whose pid does not verify: an unverified pid is no pid."""
    if not (pid.isascii() and pid.isdigit() and 0 < len(pid) <= 10):  # noqa: PLR2004  PERMANENT(a pid has at most 10 digits)
        return None
    expected = pid_proof_of(secret, port, nonce, int(pid)).encode("ascii")
    if not (
        proof.isascii() and hmac.compare_digest(proof.strip().encode("ascii"), expected)
    ):
        return None
    return int(pid)


async def _unauthorized(send: Send) -> None:
    body = UNAUTHORIZED_BODY
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"www-authenticate", SCHEME.encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def middleware() -> Middleware:
    """The Starlette ``Middleware`` the backend's app is built with. Creates the
    token file if it is not there yet (:func:`ensure`) and raises if it cannot."""
    from starlette.middleware import Middleware

    token = ensure()  # the proof is made for THIS token, the one enforced below
    return Middleware(
        BearerTokenMiddleware, token=token, proof=ensure_proof(token=token)
    )
