"""The chrome://flags experiments a DISPOSABLE clone does not inherit while a login
vault exists.

The browser gate (``browser_trust.profile_refusal``) refuses a vault login in a
profile whose ``Local State`` has chrome://flags experiments turned on: they are
command-line switches by another name. A clone is copied from the seed, so a seed
with experiments (the owner's own, left on in the shared profile) made EVERY clone
refuse, and the fix is not the gate's to loosen. It is the clone's: it is
disposable, made for one job, and not the place the owner turned a flag on.

So :func:`drop_experiments` removes the list from the clone's copied ``Local
State`` before Chrome starts, and the browser then REALLY launches without them
(the gate stays honest: it still reads the file, and still refuses if Chrome
writes the list back). It is called from ``clone_storage._copy_clone_from_source``
and nowhere else: the master, the seed, the ``default`` and ``fleet`` sessions and
every other NAMED session are never touched, and the gate's refusal for those is
its own message. Without a vault nothing is dropped.

The gate itself lets three experiments through by exact name, the ones that only say
whether a session cookie is bound to the device
(``browser_trust.SESSION_BINDING_EXPERIMENTS``), so a ``default`` profile that holds
only those is not refused. A clone still drops every experiment, those included.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import atomic_file, vault_mode
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from pathlib import Path

#: The two keys under ``browser`` in ``Local State`` that hold the experiments.
KEYS = ("enabled_labs_experiments", "enabled_labs_experiments_origin_lists")

#: ``spawn_diagnostics.profile_selection``'s key for the names that were dropped.
REPORT_KEY = "flags_dropped"


def drop_experiments(clone: Path) -> list[str]:
    """Remove the experiments from *clone*'s ``Local State`` while a vault exists, and
    return their names (``[]`` when none were set, there is no vault, or the file
    cannot be read or rewritten: the gate then reads what is really there)."""
    if not vault_mode.active():
        return []
    path = clone / "Local State"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    browser = state.get("browser") if isinstance(state, dict) else None
    if not isinstance(browser, dict):
        return []
    present = [key for key in KEYS if key in browser]
    names = browser.get(KEYS[0])
    dropped = [str(name) for name in names] if isinstance(names, list) else []
    if not present:
        return []
    for key in present:
        del browser[key]
    try:  # Chrome writes this file compact
        atomic_file.write_text(
            path, json.dumps(state, separators=(",", ":")), make_parents=False
        )
    except OSError as error:
        debug_logger.log_warning(
            "profile_flags",
            "drop_experiments",
            f"could not rewrite the clone's Local State: {error}",
        )
        return []
    return dropped
