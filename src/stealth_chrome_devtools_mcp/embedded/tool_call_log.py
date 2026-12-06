"""The ``tool X start`` / ``tool X end (N ms)`` pair of the backend log (T-25002).

Split out of :func:`logging_setup.with_correlation_id` (which is at its line cap) so
that its two wrappers, the ``async`` and the plain one, say it once. The ``N`` is read
from :mod:`secret_clock`, so a tool that types a secret (``login``) does not write the
secret's length into the log, and into the Sentry breadcrumb the line becomes on the
next error, as the time its typing took.

A leaf: stdlib and ``secret_clock``.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import secret_clock

if TYPE_CHECKING:
    import logging
    from collections.abc import Iterator


@contextlib.contextmanager
def timed(logger: logging.Logger, tool_name: str) -> Iterator[None]:
    """Log the start of a tool call now and its end, with the time the call took on
    :func:`secret_clock.now`, however it ends. The call gets a clock of its own."""
    with secret_clock.fresh():
        start = secret_clock.now()
        logger.info("tool %s start", tool_name)
        try:
            yield
        finally:
            logger.info(
                "tool %s end (%.1fms)", tool_name, (secret_clock.now() - start) * 1000
            )
