"""The proof that a listener is our backend (T-22231, review N1 + N2).

The proof was keyed with the bearer token, which the probes, the heartbeat and the
stdio proxy send to a recorded port before anything shows who answers there, and it
bound neither the port nor the listener, so a squatter on a dead port could relay
``/proof`` to a live backend. Now a SEPARATE proof secret keys it (owner-only, next to
the token, replaced with it, never sent), and the answer is made for the port the
answering socket is bound to, which the client checks against the port it dialled.
"""

from __future__ import annotations

import asyncio
import hmac
import http.server
import threading

import httpx
import pytest

from stealth_chrome_devtools_mcp.embedded import backend_probe, backend_registry
from stealth_chrome_devtools_mcp.embedded import backend_token as bt

TOKEN, SECRET = "t" * 43, "s" * 43
# the autouse fixture below replaces both
_REAL_READ, _REAL_READ_PROOF = bt.read, bt.read_proof


def _real_backend(proof=SECRET):
    async def app(scope, receive, send):  # the app behind the middleware: never reached
        raise AssertionError("the proof route is answered by the middleware")

    return bt.BearerTokenMiddleware(app, token=TOKEN, proof=proof)


def _answer_of(middleware, query: str, *, bound_port: int, headers=()):
    """What ``middleware`` says to ``GET /proof?<query>`` on a socket bound to
    ``bound_port``, as a ``(status, body)``."""
    scope = {
        "type": "http",
        "method": "GET",
        "path": bt.PROOF_PATH,
        "query_string": query.encode("ascii"),
        "headers": list(headers),
        "server": ("127.0.0.1", bound_port),
    }
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request"}

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    return sent[0]["status"], sent[1]["body"].decode("ascii")


class Listener:
    """A real loopback listener (a thread) that answers ``/proof`` with ``answer`` and
    records every request it was sent, raw."""

    def __init__(self, answer):
        outer = self
        self.seen: list[tuple[str, dict[str, str]]] = []
        self.posted: list[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # the name http.server dispatches on
                outer.seen.append((self.path, dict(self.headers)))
                self._reply()

            def do_POST(self):  # the name http.server dispatches on
                outer.posted.append(self.path)
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self._reply()

            def _reply(self):
                status, body = answer(self.path, outer.port)
                payload = body if isinstance(body, bytes) else body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                return

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def listeners():
    made: list[Listener] = []

    def make(answer):
        made.append(Listener(answer))
        return made[-1]

    yield make
    for one in made:
        one.close()


@pytest.fixture(autouse=True)
def _secrets(monkeypatch):
    monkeypatch.setattr(bt, "read", lambda path=None: TOKEN)
    monkeypatch.setattr(bt, "read_proof", lambda path=None: SECRET)


def _prove(url: str) -> str | None:
    with httpx.Client(trust_env=False, timeout=5.0) as client:
        return bt.prove(client, url, "the listener")


def test_a_backend_that_holds_the_proof_secret_is_proven_on_its_own_port(listeners):
    honest = listeners(
        lambda path, port: _answer_of(
            _real_backend(), path.split("?", 1)[1], bound_port=port
        )
    )
    assert _prove(honest.url) is None
    assert all("authorization" not in {k.lower() for k in h} for _p, h in honest.seen)


def test_a_listener_that_relays_the_proof_of_a_real_backend_does_not_pass(listeners):
    """N2: P forwards ``/proof`` to the real middleware, which is bound to Q. The
    answer is made for Q, the client dialled P, and so it is refused; nothing secret
    reached P (the request is a bare GET with a nonce)."""
    real = listeners(lambda path, port: (200, "unused"))  # Q: only its port is used
    relay = listeners(
        lambda path, _port: _answer_of(
            _real_backend(), path.split("?", 1)[1], bound_port=real.port
        )
    )
    refusal = _prove(relay.url)
    assert refusal is not None and "nothing was sent to it" in refusal
    assert "another port" in refusal
    ((path, headers),) = relay.seen
    assert path.startswith(bt.PROOF_PATH + "?nonce=")
    assert "authorization" not in {k.lower() for k in headers}
    for secret in (TOKEN, SECRET):
        assert secret not in path and secret not in repr(headers)


def test_a_squatter_that_learnt_the_bearer_token_still_cannot_prove(listeners):
    """N1: the token is sent by every probe to whatever answers on a recorded port, so
    a squatter has it. The old proof was keyed with it. The new one is not."""

    def old_scheme(nonce):
        data = b"stealth-backend-proof\0" + nonce.encode()
        return hmac.new(TOKEN.encode(), data, "sha256").hexdigest()

    guessing = listeners(
        lambda path, port: _answer_of(
            _real_backend(proof="x" * 43), path.split("?", 1)[1], bound_port=port
        )
    )
    old = listeners(lambda path, _port: (200, old_scheme(path.split("nonce=")[1])))
    keyed_with_token = listeners(
        lambda path, port: _answer_of(
            _real_backend(proof=TOKEN), path.split("?", 1)[1], bound_port=port
        )
    )
    for squatter in (guessing, old, keyed_with_token):
        refusal = _prove(squatter.url)
        assert refusal is not None and "not this user's" in refusal


def test_the_port_comes_from_the_bound_socket_never_from_the_host_header():
    middleware = _real_backend()
    nonce = "ab" * 8
    status, body = _answer_of(
        middleware,
        f"nonce={nonce}",
        bound_port=4242,
        headers=[(b"host", b"127.0.0.1:1")],
    )
    assert status == 200
    assert body == bt.proof_of(SECRET, 4242, nonce)
    assert body != bt.proof_of(SECRET, 1, nonce)


def test_a_non_ascii_reply_is_a_refusal_not_a_crash(listeners):
    """2.1: ``compare_digest`` of a ``str`` with a non-ASCII character raises
    ``TypeError``, which ``_ask_one`` does not catch, so one stranger's reply ended a
    whole ``lock`` partway. Whatever the body is, it is "not proven"."""
    stranger = listeners(lambda path, port: (200, "\u00e9" * 64))
    refusal = _prove(stranger.url)
    assert refusal is not None and "nothing was sent to it" in refusal
    assert "not this user's" in refusal
    garbage = listeners(lambda path, port: (200, bytes([0xFF, 0xFE, 0x00]) * 40))
    assert "nothing was sent to it" in (_prove(garbage.url) or "")


def test_a_body_past_the_cap_is_not_a_proof_even_when_it_starts_with_one(listeners):
    honest = _real_backend()

    def too_long(path, port):
        _status, proof = _answer_of(honest, path.split("?", 1)[1], bound_port=port)
        return 200, proof + " " * 4096 + "tail"

    refusal = _prove(listeners(too_long).url)
    assert refusal is not None and "nothing was sent to it" in refusal


def test_a_backend_that_read_the_token_before_a_rotation_leaves_the_current_proof(
    tmp_path, real_secrets
):
    """NF3: A rotated the token and made its proof. B read the OLD token just before, and
    asks for a proof tagged for it, so the file looks stale to B. B must not replace it:
    every backend would then fail the proof until one was restarted."""
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    bt.ensure(token_file)
    current = bt.ensure_proof(token_file)
    stored = (tmp_path / bt.PROOF_FILE_NAME).read_text(encoding="ascii")
    served = bt.ensure_proof(token_file, token="o" * 43)  # the token B read before
    assert (tmp_path / bt.PROOF_FILE_NAME).read_text(encoding="ascii") == stored
    assert served == current == bt.read_proof(token_file)


# ------------------------------------------------ what is read from a listener (N4)


class _Pulled(httpx.SyncByteStream):
    """A response body of ``chunks`` pieces of ``size`` bytes that counts what the
    client pulled from it."""

    def __init__(self, chunks: int, size: int) -> None:
        self.chunks, self.size, self.pulled = chunks, size, 0

    def __iter__(self):
        for _ in range(self.chunks):
            self.pulled += self.size
            yield b"0" * self.size


def _prove_over(handler) -> str | None:
    client = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
    with client:
        return bt.prove(client, "http://127.0.0.1:9", "the listener")


class _Wire(httpx.SyncByteStream):
    """``body`` as a transport hands it over: a stream, not a body already read (a
    ``Response(content=...)`` is decoded and consumed on construction)."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    def __iter__(self):
        yield self.body


def _honest(request: httpx.Request, **headers) -> httpx.Response:
    nonce = request.url.params["nonce"]
    proof = bt.proof_of(SECRET, 9, nonce).encode("ascii")
    return httpx.Response(200, headers=headers, stream=_Wire(proof))


def test_the_proof_request_asks_for_an_unencoded_body():
    """N4: httpx sends ``Accept-Encoding: gzip, deflate`` by default, and a listener
    that takes it up sends a body that is inflated chunk by chunk in memory."""
    asked: list[str] = []

    def handler(request):
        asked.append(request.headers["accept-encoding"])
        return _honest(request)

    assert _prove_over(handler) is None
    assert asked == ["identity"]


@pytest.mark.parametrize(
    "encoding", ["gzip", "GZip", "deflate", "br", "gzip, gzip", "identity, gzip"]
)
def test_an_encoded_reply_is_refused_without_decoding_a_byte(encoding, monkeypatch):
    """N4: 40 KB of gzip is 40 MB inflated, and stacked encodings multiply it. The
    reply is refused on its header; the decoder is never run."""
    import gzip

    from httpx import _decoders

    decoded: list[int] = []
    for decoder in (_decoders.GZipDecoder, _decoders.DeflateDecoder):
        real = decoder.decode
        monkeypatch.setattr(
            decoder,
            "decode",
            lambda self, data, real=real: (decoded.append(len(data)), real(self, data))[
                1
            ],
        )
    bomb = gzip.compress(b"0" * 40_000_000)

    def handler(_request):
        return httpx.Response(
            200, headers={"content-encoding": encoding}, stream=_Wire(bomb)
        )

    refusal = _prove_over(handler)
    assert decoded == []
    assert refusal is not None and "nothing was sent to it" in refusal
    assert "encoded body" in refusal and "not this user's backend" in refusal
    assert encoding not in refusal  # a listener's header is not echoed to a person


def test_a_reply_that_says_identity_is_not_an_encoded_one():
    assert (
        _prove_over(
            lambda request: _honest(request, **{"content-encoding": "identity"})
        )
        is None
    )


def test_a_body_declared_past_the_cap_is_refused_before_it_is_read():
    """N4: a body past the cap was refused only after the first chunk of it had been
    pulled; one that declares itself past the cap is refused on its header."""
    stream = _Pulled(chunks=10_000, size=1_000)

    def handler(_request):
        return httpx.Response(
            200, headers={"content-length": "10000000"}, stream=stream
        )

    refusal = _prove_over(handler)
    assert refusal is not None and "nothing was sent to it" in refusal
    assert stream.pulled == 0


def test_a_body_with_no_length_is_read_no_further_than_one_byte_past_the_cap():
    stream = _Pulled(chunks=10_000, size=100)

    def handler(_request):
        return httpx.Response(200, stream=stream)

    refusal = _prove_over(handler)
    assert refusal is not None and "nothing was sent to it" in refusal
    assert stream.pulled <= bt._PROOF_BODY_CAP + 100


def test_a_lock_still_reaches_the_good_backend_after_a_listener_that_breaks_proof(
    listeners, monkeypatch
):
    from stealth_chrome_devtools_mcp import cli_login
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    bad = listeners(lambda path, port: (200, "\u00e9" * 64))
    good = listeners(
        lambda path, port: (
            _answer_of(_real_backend(), path.split("?", 1)[1], bound_port=port)
            if path.startswith(bt.PROOF_PATH)
            else (200, "{}")
        )
    )
    entries = [{"port": p.port, "version": "9", "pid": p.port} for p in (bad, good)]
    monkeypatch.setattr(cli_login, "_census", lambda: ([dict(e) for e in entries], []))

    def no_resolved_backend(*_a, **_k):
        raise cli_login._NoBackendError("no backend")

    monkeypatch.setattr(cli_login, "_request", no_resolved_backend)
    warnings = cli_login._lock_everywhere()
    assert good.posted == [vault_routes.LOCK_PATH]  # the later backend was locked
    assert bad.posted == []  # and nothing was sent to the one that could not prove
    assert any("nothing was sent to it" in w for w in warnings)


def test_a_scope_with_no_bound_port_is_not_answered():
    scope = {
        "type": "http",
        "method": "GET",
        "path": bt.PROOF_PATH,
        "query_string": b"nonce=" + b"ab" * 8,
        "headers": [],
    }
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request"}

    asyncio.run(_real_backend()(scope, receive, send))
    assert sent[0]["status"] == 400


def test_a_backend_of_an_older_preview_is_refused_with_the_command_that_cures_it(
    listeners,
):
    """No proof file, no route: its middleware answers the proof path with its own
    401, so the refusal says what it is and what to run."""
    older = listeners(
        lambda path, port: _answer_of(
            _real_backend(proof=None), path.split("?", 1)[1], bound_port=port
        )
    )
    refusal = _prove(older.url)
    assert refusal is not None
    assert "HTTP 401" in refusal and "older preview" in refusal
    assert "`stealthy restart`" in refusal
    assert "nothing was sent to it" in refusal


def test_a_shell_with_no_proof_secret_says_so_and_what_starts_one(
    listeners, monkeypatch
):
    monkeypatch.setattr(bt, "read_proof", lambda path=None: None)
    anything = listeners(lambda path, port: (200, "x"))
    refusal = _prove(anything.url)
    assert refusal is not None and "no backend proof secret" in refusal
    assert "`stealthy restart`" in refusal
    assert anything.seen == []  # not even the proof request: nothing to check against


# ------------------------------------------------------------ the secret and its file


def test_the_proof_secret_is_its_own_owner_only_file_made_with_the_token(
    tmp_path, monkeypatch
):
    narrowed: list[str] = []
    real = bt._owner_only
    monkeypatch.setattr(
        bt, "_owner_only", lambda path: (narrowed.append(path.name), real(path))
    )
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    token = bt.ensure(token_file)
    secret = bt.ensure_proof(token_file)
    assert secret != token
    stored = (tmp_path / bt.PROOF_FILE_NAME).read_text(encoding="ascii")
    assert stored == f"{secret}.{bt._tag_of(token)}"
    assert any(name.startswith(bt.PROOF_FILE_NAME) for name in narrowed)
    assert bt.ensure_proof(token_file) == secret  # reused, not remade


def test_a_new_token_takes_a_new_proof_secret_with_it(tmp_path):
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    first_token = bt.ensure(token_file)
    first = bt.ensure_proof(token_file)
    assert bt.ensure(token_file) == first_token and bt.ensure_proof(token_file) == first
    token_file.unlink()  # rotating the token is deleting it
    assert bt.ensure(token_file) != first_token
    assert bt.ensure_proof(token_file) != first


def test_a_token_from_an_older_preview_gets_a_proof_secret_and_keeps_its_token(
    tmp_path,
):
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    token = bt.ensure(token_file)
    (tmp_path / bt.PROOF_FILE_NAME).unlink(missing_ok=True)
    assert bt.ensure(token_file) == token  # the token is not rotated ...
    assert bt.ensure_proof(token_file)  # ... and the proof secret is made


@pytest.fixture
def real_secrets(monkeypatch):
    """Undo the autouse stand-ins: these tests read the files they write."""
    monkeypatch.setattr(bt, "read", _REAL_READ)
    monkeypatch.setattr(bt, "read_proof", _REAL_READ_PROOF)


def _write_proof(tmp_path, text: str) -> None:
    (tmp_path / bt.PROOF_FILE_NAME).write_text(text, encoding="ascii")


def test_a_proof_file_made_for_another_token_is_stale_and_the_backend_rereads_once(
    tmp_path, monkeypatch, real_secrets
):
    """2.6(b): B reads the old proof file, then A rotates the token and replaces it.
    B's second look finds A's file, which it serves, instead of an old secret no
    client can verify."""
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    token = bt.ensure(token_file)
    _write_proof(tmp_path, "o" * 43 + "." + "0" * 8)  # made for a token that is gone
    others = "a" * 43
    real = bt._read_file
    reads: list[bool] = []

    def a_replaces_it_after_the_first_look(path, tag=None):
        found = real(path, tag)
        if path.name == bt.PROOF_FILE_NAME:
            reads.append(found is not None)
            if len(reads) == 1:  # ... and A's file lands right after B's first look
                _write_proof(tmp_path, f"{others}.{bt._tag_of(token)}")
        return found

    monkeypatch.setattr(bt, "_read_file", a_replaces_it_after_the_first_look)
    assert bt.ensure_proof(token_file) == others  # A's secret, not a third one
    assert reads == [False, True]
    assert bt.read_proof(token_file) == others


def test_a_proof_file_from_an_older_preview_has_no_tag_and_is_replaced_not_crashed_on(
    tmp_path, real_secrets
):
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    token = bt.ensure(token_file)
    old = "o" * 43
    _write_proof(tmp_path, old)  # the old format: the bare secret
    assert bt.read_proof(token_file) is None  # a client does not trust it
    fresh = bt.ensure_proof(token_file)
    assert fresh != old
    assert (tmp_path / bt.PROOF_FILE_NAME).read_text(
        encoding="ascii"
    ) == f"{fresh}.{bt._tag_of(token)}"
    assert bt.read_proof(token_file) == fresh


def test_a_client_does_not_check_a_proof_with_a_secret_made_for_another_token(
    tmp_path, real_secrets
):
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    bt.ensure(token_file)
    secret = bt.ensure_proof(token_file)
    assert bt.read_proof(token_file) == secret
    _write_proof(tmp_path, f"{secret}.{'f' * 8}")  # the tag of some other token
    assert bt.read_proof(token_file) is None
    garbage = tmp_path / bt.PROOF_FILE_NAME
    garbage.write_bytes(bytes([0xFF, 0xFE]) + b" not a proof")
    assert bt.read_proof(token_file) is None  # never raises


def test_a_backend_that_answers_with_a_proof_that_does_not_verify_may_be_our_own_old_one(
    listeners,
):
    """2.6(a): a backend of older code answers 200 with a proof keyed some other way.
    We cannot tell it from a stranger, so the refusal says both, and the command."""
    older = listeners(
        lambda path, port: _answer_of(
            _real_backend(proof="x" * 43), path.split("?", 1)[1], bound_port=port
        )
    )
    refusal = _prove(older.url)
    assert refusal is not None and "nothing was sent to it" in refusal
    assert "not this user's" in refusal  # the stranger is still named
    assert "`stealthy restart`" in refusal and "before an update" in refusal


def test_the_backend_s_middleware_is_built_with_both_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(backend_registry, "STATE_DIR", tmp_path)
    built = bt.middleware()
    assert built.kwargs["token"] == bt.ensure()
    assert built.kwargs["proof"] == bt.ensure_proof()
    assert built.kwargs["proof"] != built.kwargs["token"]


def test_the_proof_is_made_for_the_token_the_middleware_enforces(tmp_path, monkeypatch):
    """N3: ``ensure()`` and ``ensure_proof()`` each read the token, so a rotation
    between them left a proof tagged for a token the middleware does not enforce, and no
    client could verify it. One ``ensure()`` call, and the proof is made for its token."""
    monkeypatch.setattr(backend_registry, "STATE_DIR", tmp_path)
    tokens = iter(["a" * 43, "b" * 43, "c" * 43])
    calls: list[str] = []

    def rotating_ensure(path=None):
        calls.append("ensure")
        return next(tokens)

    monkeypatch.setattr(bt, "ensure", rotating_ensure)
    built = bt.middleware()
    assert calls == ["ensure"]
    assert built.kwargs["token"] == "a" * 43
    stored = (tmp_path / bt.PROOF_FILE_NAME).read_text(encoding="ascii")
    assert stored == f"{built.kwargs['proof']}.{bt._tag_of('a' * 43)}"


def test_ensure_does_not_delete_a_proof_made_for_the_new_token(tmp_path, monkeypatch):
    """N3: between creating the token and removing the old proof, a backend that adopted
    the token made its proof. That one is current; only a stale proof is removed."""
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    real = bt._create

    def another_backend_adopts_it_and_proves(path, tag=None):
        made = real(path, tag)
        if tag is None:
            (tmp_path / bt.PROOF_FILE_NAME).write_text(
                f"{'p' * 43}.{bt._tag_of(made[0])}", encoding="ascii"
            )
        return made

    monkeypatch.setattr(bt, "_create", another_backend_adopts_it_and_proves)
    token = bt.ensure(token_file)
    stored = (tmp_path / bt.PROOF_FILE_NAME).read_text(encoding="ascii")
    assert stored == f"{'p' * 43}.{bt._tag_of(token)}"
    assert bt.ensure_proof(token_file) == "p" * 43


def test_ensure_still_removes_a_proof_made_for_another_token(tmp_path):
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    _write_proof(tmp_path, f"{'o' * 43}.{'0' * 8}")  # for a token that is gone
    bt.ensure(token_file)
    assert not (tmp_path / bt.PROOF_FILE_NAME).exists()


def test_two_backends_starting_together_over_an_untagged_proof_serve_the_files_secret(
    tmp_path, monkeypatch, real_secrets
):
    """N3: both read the older preview's untagged file as stale. The second used to
    remove the file the first had just made and write its own, so the first served a
    secret that was in no file. Now the second finds the first's file and serves it."""
    token_file = tmp_path / bt.TOKEN_FILE_NAME
    bt.ensure(token_file)
    _write_proof(tmp_path, "o" * 43)  # the old format: no tag
    served_a = bt.ensure_proof(token_file)
    real = bt._read_file
    stale_views = [True, True]  # B's two looks happened before A made its file

    def b_looked_before_a_made_it(path, tag=None):
        if tag is not None and stale_views:
            stale_views.pop()
            return None
        return real(path, tag)

    monkeypatch.setattr(bt, "_read_file", b_looked_before_a_made_it)
    served_b = bt.ensure_proof(token_file)
    monkeypatch.setattr(bt, "_read_file", real)
    assert served_a == served_b == bt.read_proof(token_file)
    assert not stale_views


# ------------------------------------------------------- what a probe sends


def test_a_probe_made_inside_withhold_token_sends_no_bearer_token(
    listeners, monkeypatch
):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    monkeypatch.setattr(bt, "auth_headers", lambda path=None: {"authorization": "x"})
    # The listener has been through the proof (T-23694: a probe sends the token to no
    # other), so what is pinned here is that `withhold_token` still holds it back.
    monkeypatch.setattr(backend_trust, "vouched", lambda _url: True)
    monkeypatch.setattr(backend_trust, "vouch", lambda *_a, **_k: None)
    seen: list[dict[str, str]] = []

    class Stranger(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # the name http.server dispatches on
            seen.append(dict(self.headers))
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stranger)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/mcp"
        with backend_probe.withhold_token():
            backend_probe.probe(url, 2.0)
        backend_probe.probe(url, 2.0)
    finally:
        server.shutdown()
        server.server_close()
    assert [("authorization" in {k.lower() for k in h}) for h in seen] == [False, True]
