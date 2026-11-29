"""What a rejected password costs the login: it is frozen so it is not retried into an
account lockout (moved out of ``login_flow`` for its line cap, T-22231)."""

from __future__ import annotations

from stealth_chrome_devtools_mcp.embedded import vault_crypto, vault_store
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

FROZEN_NOTE = "; this login is now frozen"
NOT_FROZEN_NOTE = (
    "; it could NOT be frozen (the vault could not be written), so it will not "
    "stop another try: do not retry it"
)


def freeze(label: str) -> bool:
    """Freeze ``label``; ``False`` when the vault would not take the write."""
    try:
        vault_store.freeze(label)
    except (
        vault_store.VaultLocked,
        KeyError,
        OSError,
        vault_crypto.VaultError,
    ) as error:
        debug_logger.log_warning(
            "login_flow",
            "_freeze",
            f"could not freeze a login ({type(error).__name__})",
        )
        return False
    return True


def note(label: str) -> str:
    """Freeze ``label`` and say so (or say it could not be)."""
    return FROZEN_NOTE if freeze(label) else NOT_FROZEN_NOTE
