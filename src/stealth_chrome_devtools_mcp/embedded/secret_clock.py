"""THE one clock that does not run while a secret is typed (T-25002).

The backend types a vault entry's username and password key by key, so the time that
takes grows with the text (measured: about 46 ms a character). Any time shown to a
caller that counted it told the length of the secret: the difference between the
"typing the password" step of a login's trace and the next one, or between any two
steps either side of it, was the password's length to within a character.

So the places that SHOW a step time (:mod:`login_trace`: the ``ms`` of a step and its
``since_load``) read THIS clock, :func:`now`, and the typing of a secret runs under
:func:`hidden` (:func:`untimed` for a coroutine function): while it does the clock
stands still, and after it the clock goes on from where it stopped. Only readings OF it
are affected: a deadline or a timeout keeps reading ``time.monotonic`` (a login still
ends when its budget is spent, whatever it spent it on).

**One clock per login.** The stopped time lives in an object held in a context
variable. A login installs its own (:func:`install`, by ``login_trace.start``, released
by ``login_trace.end``), so a login typing in one task never shortens the times of
another (that would hand one caller the length of a secret typed for a different one),
and a login that runs inside another shares its clock. The tasks a login starts copy the
context and so share it. :func:`hidden` with no clock installed uses one of its own for
the block and leaves none behind: nothing is hidden from anyone, and nothing leaks into
the next caller.

What this does not hide: a caller that times the whole ``login`` call from outside, and
the start and end lines of the backend log (``tool login start`` / ``end``, which carry
the time of the whole call), still see the typing in it. Only padding could stop that.

A leaf: stdlib only.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import time
from typing import TYPE_CHECKING, ParamSpec, TypeVar

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

_P = ParamSpec("_P")
_T = TypeVar("_T")


class _Stopped:
    """How long the clock has been stopped in all, and since when it is stopped now."""

    def __init__(self) -> None:
        self.total = 0.0
        self.since: float | None = None
        self.depth = 0


_CLOCK: contextvars.ContextVar[_Stopped | None] = contextvars.ContextVar(
    "secret_clock", default=None
)


def now() -> float:
    """Seconds on a monotonic clock that does not count the time spent in
    :func:`hidden` in this call. Only the difference of two readings means anything."""
    state = _CLOCK.get()
    if state is None:
        return time.monotonic()
    return (time.monotonic() if state.since is None else state.since) - state.total


def install() -> contextvars.Token[_Stopped | None] | None:
    """Give the code that runs from here a clock of its own, unless it has one; the
    token to hand to :func:`release` (``None`` when there was one already)."""
    return _CLOCK.set(_Stopped()) if _CLOCK.get() is None else None


def release(token: contextvars.Token[_Stopped | None] | None) -> None:
    """Take away the clock :func:`install` gave (nothing for ``None``)."""
    if token is not None:
        _CLOCK.reset(token)


@contextlib.contextmanager
def fresh() -> Iterator[None]:
    """:func:`install` for the length of a block."""
    token = install()
    try:
        yield
    finally:
        release(token)


@contextlib.contextmanager
def hidden() -> Iterator[None]:
    """Stand the clock still for as long as the block runs, however it ends."""
    with fresh():
        state = _CLOCK.get()
        assert state is not None  # noqa: S101  PERMANENT(fresh() just installed one)
        state.depth += 1
        if state.depth == 1:
            state.since = time.monotonic()
        try:
            yield
        finally:
            state.depth -= 1
            if state.depth == 0 and state.since is not None:
                state.total += time.monotonic() - state.since
                state.since = None


def untimed(
    function: Callable[_P, Awaitable[_T]],
) -> Callable[_P, Awaitable[_T]]:
    """Decorate a coroutine function so that its whole run is under :func:`hidden`."""

    @functools.wraps(function)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        with hidden():
            return await function(*args, **kwargs)

    return wrapper
