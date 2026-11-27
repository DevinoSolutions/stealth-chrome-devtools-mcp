"""The Public Suffix List: which part of a host belongs to nobody (T-22231).

``co.uk``, ``com`` and ``github.io`` are *public suffixes*: every name directly under
one belongs to a different owner. A login that names only its site is typed on that
site and its subdomains, so a site that IS a public suffix would let a stranger's page
receive the password; :func:`registrable` is how that is told, and :func:`label` is the
name left of the suffix (``bbc.co.uk`` is ``bbc``).

**The data** is a vendored snapshot of https://publicsuffix.org/list/public_suffix_list.dat
(both the ICANN and the PRIVATE sections, so ``github.io`` and ``herokuapp.com`` count),
in ``embedded/data/public_suffix_list.dat``, whose header says where and when it was
fetched. It is MPL-2.0 data, kept byte-for-byte below that header. A list is a moment in
time: a suffix added after the snapshot is not known until the file is refreshed (fetch
the same URL over it), and a site under one is accepted like any other.

**The algorithm** is the one the list documents: the rule with the most labels wins, a
``*.`` rule matches any one label, a ``!`` rule is an exception that wins over all of
them (and its suffix is the rule minus its first label), and a host no rule mentions has
its last label as the suffix. Rules written in Unicode are read as their punycode form,
the form a URL's host has.

Pure, no network: the file is read once and cached.
"""

from __future__ import annotations

import functools
from pathlib import Path

DATA = Path(__file__).parent / "data" / "public_suffix_list.dat"

_Rules = tuple[frozenset[str], frozenset[str], frozenset[str]]


def _ascii(rule: str) -> str | None:
    """``rule`` as a punycode host name, or ``None`` when it cannot be one."""
    if rule.isascii():
        return rule
    try:
        return rule.encode("idna").decode("ascii")
    except UnicodeError:
        return None


@functools.cache
def _rules() -> _Rules:
    """``(exact, wildcard parents, exceptions)`` of the vendored list."""
    exact: set[str] = set()
    wildcard: set[str] = set()
    exception: set[str] = set()
    for raw in DATA.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        rule = line.split()[0].lower()
        bucket = exact
        if rule.startswith("!"):
            bucket, rule = exception, rule[1:]
        elif rule.startswith("*."):
            bucket, rule = wildcard, rule[2:]
        ascii_rule = _ascii(rule)
        if ascii_rule:
            bucket.add(ascii_rule)
    return frozenset(exact), frozenset(wildcard), frozenset(exception)


def suffix(host: str) -> str:
    """The public suffix of the lower-case ASCII ``host`` (a host with no rule has its
    last label)."""
    exact, wildcard, exception = _rules()
    labels = host.split(".")
    count = len(labels)
    longest = 1
    for start in range(count):
        candidate = ".".join(labels[start:])
        if candidate in exception:
            return ".".join(labels[start + 1 :])
        if candidate in exact or (
            start + 1 < count and ".".join(labels[start + 1 :]) in wildcard
        ):
            longest = max(longest, count - start)
    return ".".join(labels[count - longest :])


def registrable(host: str) -> str | None:
    """The suffix plus the one label left of it (what a person registers), or ``None``
    when ``host`` is itself a public suffix and so has no owner."""
    labels, tail = host.split("."), suffix(host).count(".") + 1
    return ".".join(labels[-tail - 1 :]) if len(labels) > tail else None


def label(host: str) -> str | None:
    """The name left of the public suffix (``accounts.google.com`` is ``google``), or
    ``None`` for a host that is itself a public suffix."""
    owned = registrable(host)
    return owned.split(".")[0] if owned else None
