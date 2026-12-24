"""``type_secret``: where a secret comes from, and what it does and does not protect.

``type_text`` takes the text from its caller, so the text is in the model's context.
A password must not be: ``type_secret(instance_id, selector, source)`` names WHERE the
secret is (the first line of a local file a person points at) and the backend types it,
so the model learns that it was typed and nothing else. The file goes through the same
rules every path tool does (:mod:`path_confinement`), plus the vault, its audit log and
the backend token by name wherever they were moved to, so a secret location is never a
source; it is a regular file no larger than :data:`MAX_FILE_BYTES`. Which page it is
typed into is the person's decision: a file has no hosts to check.

**There is no ``vault:`` source, on purpose.** A stored password typed into the agent's
OWN tab sits in a page the agent can script: ``execute_script`` returns it as
``btoa(pw.value)``, reversed, split, or all but the last character, in no form a mask
matches, and a key listener the agent installed earlier sees every character as it is
typed. Sealing that tab (:mod:`login_seal`) cannot fix it, because a seal is only sound
for a tab the agent never had script in: the ``login`` tool opens a fresh one, seals
it, types and closes it. So a stored password is typed by ``login`` and by nothing else,
and a ``vault:`` source says so (:data:`VAULT_REFUSAL`).

**It is the typing of ``type_text``.** The secret goes through
:meth:`DOMHandler.type_text` (the resolve, the focus confirmation, the frame, the
key-by-key read-back). There is no second typing path: a fix to ``type_text`` is a fix
here.

**What never carries it, and what this does not give.** The value is registered with
:mod:`secret_registry` for :data:`SECRET_TTL_SECONDS` before anything uses it (a word
the server's own answers are made of is refused instead), so a log record, the debug
ring, an error report, a network record and every tool answer mask the literal and its
URL-encoded and JSON-escaped forms from then on. What this module returns is
``{"typed": True}``: not the value and not its length. What it raises is a sentence that
names no value, and the message of an error from deeper down is masked before it leaves.
It does NOT stop a script the agent runs in that page from reading the field back in
another form, and the timing of a call still tells a length (keys are typed one by
one); a secret shorter than :data:`secret_registry.MIN_LENGTH` is not masked. The
tool's description says all three.
"""

from __future__ import annotations

import asyncio
import codecs
import os
import stat
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, NamedTuple

from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    secret_registry,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.path_confinement import refuse_secret_path
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from nodriver import Tab

VAULT_PREFIX = "vault:"
#: The one sentence a ``vault:`` source gets.
VAULT_REFUSAL = (
    "type_secret: a vault: source is not supported, because a password typed into "
    "your own tab can be read back by a script run in it; use the `login` tool, which "
    "types a stored password in a tab you cannot reach"
)
#: The largest file that is read: a password is one short line, and a file that is not
#: one (a key, a database, a log) is refused rather than typed from its start.
MAX_FILE_BYTES = 4096
#: The longest first line that is typed. Longer is not a password a person keeps in a
#: file for this.
MAX_SECRET_CHARS = 1024
#: How long a typed secret stays masked in every answer, log and record: while a script
#: can still read it back and a network record still holds the form's body. Not for the
#: life of the backend (a file may hold any string), and not tied to a vault (there may
#: be none).
SECRET_TTL_SECONDS = 1800.0

_SOURCE_HELP = "source must be the path of a file whose first line is the secret"
_UTF8_BOM = "\ufeff"


class Loaded(NamedTuple):
    """A secret that was read and registered."""

    secret: secret_registry.Secret


TypeText = Callable[..., Awaitable[object]]


def load(source: str) -> Loaded:
    """The secret ``source`` (a file) holds, registered with :mod:`secret_registry`.

    Raises :class:`ToolError` for a source that is not usable, and for a ``vault:``
    one, which is not a source (:data:`VAULT_REFUSAL`): nothing of the vault is read."""
    text = (source or "").strip() if isinstance(source, str) else ""
    if not text:
        raise ToolError(f"type_secret: {_SOURCE_HELP}")
    if text.lower().startswith(VAULT_PREFIX):
        raise ToolError(f"{VAULT_REFUSAL} (the source must be a file path)")
    return Loaded(secret_registry.Secret(_from_file(text)))


def _never_a_source() -> list[str]:
    """The real paths of the files that hold the vault's own secrets, wherever their
    settings moved them to: the vault, its audit log and the backend token."""
    named = (
        vault_store.VAULT_PATH,
        vault_store.AUDIT_PATH,
        backend_token.token_path(),
    )
    return [os.path.normcase(os.path.realpath(path)) for path in named]


def _from_file(text: str) -> str:
    real = refuse_secret_path(text, tool="type_secret", action="read")
    if os.path.normcase(str(real)) in _never_a_source():
        raise ToolError(
            "type_secret refuses to read a file of the login vault or the backend's "
            "own token"
        )
    try:
        # Judged from ``stat``, which opens nothing: opening a named pipe waits for a
        # writer, and a device or socket is not a password.
        info = real.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ToolError(
                "type_secret: the source is not a regular file (a folder, a pipe or "
                "a device cannot hold a password)"
            )
        if info.st_size > MAX_FILE_BYTES:
            raise ToolError(
                f"type_secret: the file is larger than {MAX_FILE_BYTES} bytes, so it "
                "is not read as a password file"
            )
        with real.open("rb") as handle:
            head = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise ToolError(
            "type_secret could not read the file (it is missing, a folder or not "
            "readable)"
        ) from None
    cut = len(head) > MAX_FILE_BYTES
    try:
        # Incremental, so a multi-byte character the read cut in two is not an error.
        decoded = codecs.getincrementaldecoder("utf-8")().decode(
            head[:MAX_FILE_BYTES], final=not cut
        )
    except UnicodeDecodeError:
        raise ToolError("type_secret: the file is not UTF-8 text") from None
    decoded = decoded.removeprefix(_UTF8_BOM)
    line = decoded.partition("\n")[0]
    first = line.removesuffix("\r")
    if not first:
        raise ToolError("type_secret: the first line of the file is empty")
    if len(first) > MAX_SECRET_CHARS:
        raise ToolError(
            f"type_secret: the first line of the file is longer than "
            f"{MAX_SECRET_CHARS} characters, so it is not read as a password"
        )
    if why := secret_registry.protocol_word_refusal(first, "type_secret: the secret"):
        raise ToolError(why)
    secret_registry.register_for(first, SECRET_TTL_SECONDS)
    return first


async def type_secret(  # noqa: PLR0913  PERMANENT(the tool's own arguments)
    tab: Tab,
    selector: str,
    source: str,
    *,
    type_text: TypeText,
    clear_first: bool = True,
    delay_ms: int = 50,
    frame: str | None = None,
) -> dict[str, object]:
    """Type the secret ``source`` names into ``selector`` through ``type_text`` (the
    DOM handler's own), and answer what it answered: ``{"typed": True}``, with the
    ``frame_url`` of a field that is in a frame."""
    loaded = await asyncio.to_thread(load, source)
    try:
        answer = await type_text(
            tab,
            selector,
            loaded.secret.reveal(),
            clear_first,
            delay_ms,
            False,
            False,
            frame=frame,
        )
    except ToolError as error:
        # Whatever deeper code said, nothing registered leaves in it.
        raise ToolError(secret_registry.redact(str(error))) from None
    return answer if isinstance(answer, dict) else {"typed": True}
