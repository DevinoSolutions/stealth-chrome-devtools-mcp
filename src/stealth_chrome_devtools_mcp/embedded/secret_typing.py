"""``type_secret``: where a secret comes from, and where it may go (T-25100).

``type_text`` takes the text from its caller, so the text is in the model's context.
A password must not be: ``type_secret(instance_id, selector, source)`` names WHERE the
secret is and the backend types it, so the model learns that it was typed and nothing
else. ``source`` is one of

* ``vault:LABEL``: the password of a stored login, only while the vault is
  unlocked, and only into a page the login allows (:func:`gate`: the login tool's own
  check, :func:`login_frames.type_gate`, of the field's frame, the page around it and
  where the form sends);
* a path: the first line of a local file a person points at. It goes through the same
  rules every path tool does (:mod:`path_confinement`), plus the vault, its audit log
  and the backend token by name wherever they were moved to, so a secret location is
  never a source. Which page it is typed into is the person's decision: a file has no
  hosts to check.

**It is the typing of ``type_text``.** The secret goes through
:meth:`DOMHandler.type_text` (the resolve, the focus confirmation, the frame, the
key-by-key read-back), with one extra hook, ``guard``, that runs after the field is
resolved and before the first key. There is no second typing path: a fix to
``type_text`` is a fix here.

**What never carries it.** The value is registered with :mod:`secret_registry` before
anything uses it, so a log record, the debug ring, an error report or a network record
that a library writes masks it from then on. What this module returns is ``{"typed":
True}``: not the value and not its length. What it raises is a sentence that names no
value, and the message of an error from deeper down is masked before it leaves. The
timing of a call still tells a length (keys are typed one by one) and a secret shorter
than :data:`secret_registry.MIN_LENGTH` is not masked; both are named in the tool's
description rather than hidden.
"""

from __future__ import annotations

import asyncio
import codecs
import os
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, NamedTuple

from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    login_cause,
    login_flow,
    login_frames,
    secret_registry,
    vault_site,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.path_confinement import refuse_secret_path
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from nodriver import Tab

    from stealth_chrome_devtools_mcp.embedded.login_frames import Field

VAULT_PREFIX = "vault:"
#: How much of a file is read: a password is one short line, and a file that is not one
#: (a key, a database, a log) is refused rather than typed from its start.
MAX_FILE_BYTES = 4096
#: The longest first line that is typed. Longer is not a password a person keeps in a
#: file for this.
MAX_SECRET_CHARS = 1024

_SOURCE_HELP = "source must be a file path or vault:LABEL"
_UTF8_BOM = "\ufeff"


class Loaded(NamedTuple):
    """A secret, and the vault login it came from (``None`` for a file)."""

    secret: secret_registry.Secret
    entry: vault_store.Entry | None
    label: str


#: The hook :meth:`DOMHandler.type_text` calls between the resolve and the first key:
#: the resolved field and the frame it is in (``None``: the page itself).
Guard = Callable[["Field", str | None], Awaitable[None]]
TypeText = Callable[..., Awaitable[object]]


def load(source: str) -> Loaded:
    """The secret ``source`` names, registered with :mod:`secret_registry`.

    Raises :class:`ToolError` for a source that is not usable, and
    :class:`vault_store.VaultLocked` when it names a login and the vault is locked (the
    tool says what a person does about that)."""
    text = (source or "").strip() if isinstance(source, str) else ""
    if not text or text == VAULT_PREFIX.strip():
        raise ToolError(f"type_secret: {_SOURCE_HELP}")
    if text.lower().startswith(VAULT_PREFIX):
        label = text[len(VAULT_PREFIX) :].strip()
        if not label:
            raise ToolError(f"type_secret: {_SOURCE_HELP}")
        return _from_vault(label)
    return Loaded(secret_registry.Secret(_from_file(text)), None, "")


def _from_vault(label: str) -> Loaded:
    try:
        entry = vault_store.entry(label)
    except KeyError:
        raise ToolError(
            f"type_secret: there is no stored login named {label!r}; list_logins "
            "shows the stored ones"
        ) from None
    password = entry.get("password")
    if entry.get("kind") != "password" or not isinstance(
        password, secret_registry.Secret
    ):
        raise ToolError(
            f"type_secret: the login {label!r} signs in through another login and "
            "holds no password of its own"
        )
    if entry.get("frozen"):
        command = login_cause.command(f"stealthy login edit {label}")
        raise ToolError(login_flow.FROZEN_REFUSAL.format(command=command))
    secret_registry.register(password.reveal())
    return Loaded(password, entry, label)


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
    secret_registry.register(first)
    return first


def _allowed(url: str, hosts: list[str]) -> bool:
    # Looked up at call time, as login_flow's own gate does.
    return login_flow.origin_allowed(url, hosts)


async def gate(tab: Tab, loaded: Loaded, field: Field, frame_id: str | None) -> None:
    """Refuse (:class:`ToolError`) unless the login ``loaded`` may be typed into
    ``field``: the login tool's own three checks, from the browser and never from page
    script (:func:`login_frames.type_gate`)."""
    entry = loaded.entry
    if entry is None:
        return
    try:
        hosts = vault_site.hosts_of(entry)
    except vault_site.SiteError as error:
        raise ToolError(
            f"type_secret: this login's site cannot limit a password: {error}"
        ) from None
    site = "" if entry.get("login_url") else str(entry.get("site") or "")
    allowed = login_frames.Gate(
        hosts, loaded.label, login_flow.url_in, _allowed, login_flow.land, site
    )
    if why := await login_frames.type_gate(tab, allowed, field, frame_id):
        raise ToolError(f"type_secret: {why}")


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

    async def guard(field: Field, frame_id: str | None) -> None:
        await gate(tab, loaded, field, frame_id)

    try:
        answer = await type_text(
            tab,
            selector,
            loaded.secret.reveal(),
            clear_first,
            delay_ms,
            False,
            False,
            guard=guard,
            frame=frame,
        )
    except ToolError as error:
        # Whatever deeper code said, nothing registered leaves in it.
        raise ToolError(secret_registry.redact(str(error))) from None
    return answer if isinstance(answer, dict) else {"typed": True}
