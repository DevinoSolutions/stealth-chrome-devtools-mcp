"""T-24164 - a proof ticket is for the listener it was made for, whoever holds it.

``backend_trust.vouch`` hands the caller that proved a listener a ``Ticket``, and
``token_headers(url, ticket)`` turns it into the bearer token for that caller's request.
The docstring said a ticket "cannot go to another listener"; that held only because
every shipped caller passes the ticket with the URL it proved. A reviewer ran it the
other way: a ticket proved for listener A, passed with a request for listener B, returned
the token. These tests pin the guarantee in the ticket itself:

* a ticket proved for one real listener gives nothing for another (the token that would
  have gone to the other listener's socket is not in the headers), for the ticket of a
  listener whose process is remembered and for the single-use one;
* what counts as the same listener is the strict reading, pinned case by case: the
  lower-cased host and the port with its scheme default, and nothing else, so
  ``127.0.0.1``, ``localhost`` and ``[::1]`` are three listeners, ``http`` and ``https``
  default to different ports, and a URL with no address is none;
* a refused use does not spend a single-use ticket;
* a probe's cleanup ``DELETE`` is a request of its own and is proved before it carries
  the token (the proof is good for one request).

Each against real loopback sockets from ``fakes_listeners``.
"""

from __future__ import annotations

import httpx
import psutil
import pytest

from fakes import RawListener, backend_like
from stealth_chrome_devtools_mcp.embedded import backend_probe, backend_trust
from stealth_chrome_devtools_mcp.embedded import backend_token as bt

TOKEN, SECRET = "t" * 43, "s" * 43
BEARER = f"Bearer {TOKEN}"


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    monkeypatch.setattr(bt, "read", lambda path=None: TOKEN)
    monkeypatch.setattr(bt, "read_proof", lambda path=None: SECRET)
    backend_trust._vouched.clear()
    backend_trust._refused.clear()
    backend_trust._dropped.clear()
    yield
    backend_trust._vouched.clear()
    backend_trust._refused.clear()
    backend_trust._dropped.clear()


@pytest.fixture
def backends():
    made: list[RawListener] = []

    def make() -> RawListener:
        made.append(RawListener(backend_like(SECRET, TOKEN)))
        return made[-1]

    yield make
    for one in made:
        one.close()


def _the_os_cannot_say(monkeypatch) -> None:
    def denied(*_a, **_k):
        raise psutil.AccessDenied(0)

    monkeypatch.setattr(psutil, "net_connections", denied)
    monkeypatch.setattr(psutil.Process, "net_connections", denied)


@pytest.mark.parametrize("single_use", [False, True], ids=["remembered", "single-use"])
def test_a_ticket_proved_for_one_listener_gives_nothing_for_another(
    backends, monkeypatch, single_use
):
    first, second = backends(), backends()
    if single_use:
        _the_os_cannot_say(monkeypatch)
    ticket = backend_trust.vouch_url(first.url)
    assert isinstance(ticket, backend_trust.Ticket)
    # the ticket passed with the OTHER listener's URL: no token, and nothing reaches it
    assert backend_trust.token_headers(second.url, ticket) == {}
    with httpx.Client(trust_env=False, timeout=5) as client:
        client.post(second.url, headers=backend_trust.token_headers(second.url, ticket))
    assert second.tokens == []
    # and it is still good for the listener it was made for
    assert backend_trust.token_headers(first.url, ticket) == {"authorization": BEARER}


@pytest.mark.parametrize(
    ("made_for", "asked_for", "token"),
    [
        ("http://127.0.0.1:19999/mcp/", "http://127.0.0.1:19999/mcp/", True),
        # another path, query or fragment on the same listener is the same listener
        ("http://127.0.0.1:19999/mcp/", "http://127.0.0.1:19999/_stealth/health", True),
        # the name is lower-cased (host names are case-insensitive), nothing else is
        ("http://localhost:19999/mcp/", "http://LOCALHOST:19999/mcp/", True),
        # a port is its scheme's default when none is written
        ("http://127.0.0.1/mcp/", "http://127.0.0.1:80/mcp/", True),
        ("https://127.0.0.1/mcp/", "https://127.0.0.1:443/mcp/", True),
        ("http://127.0.0.1:19999/mcp/", "http://127.0.0.1:19998/mcp/", False),
        ("http://127.0.0.1/mcp/", "https://127.0.0.1/mcp/", False),  # 80 against 443
        # three spellings of "this machine" are three listeners: a name can resolve
        # to several addresses and the proof was for the one that was dialled
        ("http://127.0.0.1:19999/mcp/", "http://localhost:19999/mcp/", False),
        ("http://127.0.0.1:19999/mcp/", "http://[::1]:19999/mcp/", False),
        ("http://localhost:19999/mcp/", "http://127.0.0.1:19999/mcp/", False),
        ("http://[::1]:19999/mcp/", "http://[::1]:19999/mcp/", True),
        ("http://127.0.0.1:19999/mcp/", "http://127.0.0.2:19999/mcp/", False),
        ("http://localhost:19999/", "http://localhost.:19999/", False),  # trailing dot
        # a host written to look like ours: the address is the part after the "@"
        ("http://127.0.0.1:19999/", "http://127.0.0.1:19999@evil.test:80/", False),
        # no address on either side is no listener
        ("http://127.0.0.1:19999/mcp/", "not a url", False),
        ("http://127.0.0.1:19999/mcp/", "http://127.0.0.1:99999999/", False),
        ("not a url", "not a url", False),
        ("", "", False),
    ],
)
def test_which_requests_are_for_the_listener_a_ticket_was_made_for(
    made_for, asked_for, token
):
    ticket = backend_trust.Ticket(made_for, once=True)
    assert backend_trust.token_headers(asked_for, ticket) == (
        {"authorization": BEARER} if token else {}
    )


def test_a_use_for_another_listener_does_not_spend_a_single_use_ticket():
    ticket = backend_trust.Ticket("http://127.0.0.1:19999/mcp/", once=True)
    assert backend_trust.token_headers("http://127.0.0.1:19998/mcp/", ticket) == {}
    assert backend_trust.token_headers("http://127.0.0.1:19999/mcp/", ticket)
    assert backend_trust.token_headers("http://127.0.0.1:19999/mcp/", ticket) == {}


def test_the_session_cleanup_of_a_probe_is_a_request_of_its_own_and_is_proved(
    backends, monkeypatch
):
    """Where the OS cannot name the listener a ticket is the proof itself, good for one
    request. The probe's ``initialize`` and its cleanup ``DELETE`` are two requests, so
    the listener is proved before each, and each carries the token only after its own."""
    backend = backends()
    _the_os_cannot_say(monkeypatch)
    assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_ALIVE
    kinds = [
        "proof" if r.path.startswith(bt.PROOF_PATH) else r.method for r in backend.seen
    ]
    assert kinds == ["proof", "POST", "proof", "DELETE"]
    assert [r.method for r in backend.tokens] == ["POST", "DELETE"]
