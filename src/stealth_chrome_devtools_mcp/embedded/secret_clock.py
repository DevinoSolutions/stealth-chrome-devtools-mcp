"""THE one clock that does not run while a secret is typed (T-25002).

The backend types a vault entry's username and password key by key, so the time that
takes grows with the text (measured: about 46 ms a character). Any time shown to a
caller that counted it told the length of the secret: the difference between the
"typing the password" step of a login's trace and the next one, or between any two
steps either side of it, was the password's length to within a character, and the
``tool login end (N ms)`` line of the backend log held it too.

So the places that SHOW a time read THIS clock, :func:`now`, and the typing of a secret
runs under :func:`hidden` (:func:`untimed` for a coroutine function): while it does the
clock stands still, and after it the clock goes on from where it stopped. The trace's
``ms`` and ``since_load`` (:mod:`login_trace`) and the elapsed time of a tool's own log
line (:mod:`tool_call_log`) read it, so none of them shows a time that depends on how
long a secret is. Only readings OF it are affected: a deadline or a timeout keeps
reading ``time.monotonic`` (a login still ends when its budget is spent, whatever it
spent it on).

**One clock per call.** The stopped time lives in an object held in a context variable,
and :func:`fresh` gives a tool call its own, so a login typing in one call never
shortens the times of another (that would hand one caller the length of a secret typed
for a different one). The tasks a call starts copy the context and so share its clock.

What this does not hide: a caller that times the whole ``login`` call itself, from
outside, still sees the typing in it. Only padding could stop that.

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


@contextlib.contextmanager
def fresh() -> Iterator[None]:
    """Give the code that runs in the block a clock of its own (a tool call's)."""
    token = _CLOCK.set(_Stopped())
    try:
        yield
    finally:
        _CLOCK.reset(token)


@contextlib.contextmanager
def hidden() -> Iterator[None]:
    """Stand the clock still for as long as the block runs, however it ends."""
    state = _CLOCK.get()
    if state is None:
        state = _Stopped()
        _CLOCK.set(state)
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
