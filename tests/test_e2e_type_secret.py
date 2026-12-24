"""``type_secret`` in a REAL Chrome: the secret arrives, and nothing else ever has it.

A local sign-in page (a form that POSTs to the test's own server), a secret that is
random per run and a marker nothing else could contain. What is pinned:

* the secret reaches the field and the SERVER, read on the server side (the form's POST)
  and by the page, and not only from the tool's own answer;
* the answer is ``{"typed": True}`` and every place a secret could land is searched for
  it afterwards: the answer, the debug view, the debug export, the network record, the
  backend log, the whole log directory, every record Python logged (DEBUG);
* ``vault:LABEL`` is refused with nothing typed: a stored password in the agent's own
  tab can be read back by a script it ran (``btoa(pw.value)``);
* the typing is ``type_text``'s: a page that takes the focus back is the same refusal,
  and the refusal carries no secret.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import http.server
import json
import logging
import secrets
import threading
import urllib.parse
from pathlib import Path

import pytest

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    navigate_and_settle,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import (
    logging_setup,
    secret_registry,
    vault_crypto,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import (
    LOOPBACK_ENV,
    password_entry,
    reset,
    unlocked_vault,
)

pytestmark = integration_pytestmark()

# 19 random characters plus five that percent-encode, so the URL-encoded form differs.
SECRET = secrets.token_urlsafe(14)[:19] + "&=+/%"
FORMS = (SECRET, urllib.parse.quote(SECRET), urllib.parse.quote_plus(SECRET))

#: The page's form posts to ``{action}``; ``__ARM__`` is the page's own script.
PAGE = """<html><body><form id=f method=post action="{action}">
<input id=user name=user type=text value="">
<input id=pw name=password type=password autocomplete=current-password>
<button id=go>go</button></form><script>__ARM__</script></body></html>"""

NO_ARM = ""
#: A page that gives the focus to another input whenever the password box has it.
TAKES_FOCUS = """const other = document.createElement('input'); other.id = 'decoy';
document.body.appendChild(other);
document.getElementById('pw').addEventListener('focusin', () => other.focus());"""


class Site:
    def __init__(self):
        self.posts: list[dict[str, str]] = []
        self.server = None

    def url(self, path: str, host: str = "127.0.0.1") -> str:
        return f"http://{host}:{self.server.server_port}{path}"


@pytest.fixture
def site():
    state = Site()

    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, body: str):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parts.query)
            action = query.get("action", ["/submit"])[0]
            arm = {"focus": TAKES_FOCUS}.get(query.get("arm", [""])[0], NO_ARM)
            if parts.path == "/signin":
                self._send(PAGE.replace("{action}", action).replace("__ARM__", arm))
            elif parts.path == "/framed":
                self._send(
                    f'<html><body><iframe src="{query["src"][0]}" width=420 '
                    "height=240></iframe></body></html>"
                )
            else:
                self._send("<html><body>ok</body></html>")

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode()
            state.posts.append(
                dict(urllib.parse.parse_qsl(body, keep_blank_values=True))
            )
            self._send("<html><body>received</body></html>")

        def log_message(self, *args):
            return

    state.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=state.server.serve_forever, daemon=True).start()
    yield state
    state.server.shutdown()
    state.server.server_close()


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


@pytest.fixture
def outside(tmp_path_factory):
    """A folder that is not the browser-session root (``tmp_empty_root`` makes the test's
    own ``tmp_path`` one, which path tools refuse), for the files a person points at."""
    return tmp_path_factory.mktemp("outside")


@pytest.fixture(autouse=True)
def vault(tmp_path, outside, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", outside / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", outside / "audit.jsonl")
    monkeypatch.setenv(LOOPBACK_ENV, "1")
    monkeypatch.setenv("STEALTH_MCP_LOG_DIR", str(tmp_path / "logs"))
    get_settings.cache_clear()
    reset()
    yield
    reset()
    get_settings.cache_clear()


@pytest.fixture
def backend_log():
    """The backend's own log handler, writing into the test's directory."""
    role = f"secret{secrets.token_hex(3)}"
    path = logging_setup.configure_logging(role)
    yield path, logging.getLogger(f"stealth.{role}")
    logger = logging.getLogger(f"stealth.{role}")
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def _secret_file(outside: Path) -> Path:
    path = outside / "pw.txt"
    path.write_text(f"{SECRET}\nthe second line is not read\n", encoding="utf-8")
    return path


async def _open(tmp_empty_root, site, query: str = "") -> str:
    spawned = await get_fn("spawn_browser")(headless=True, **sandbox_kwargs())
    iid = spawned["instance_id"]
    await navigate_and_settle(iid, site.url(f"/signin{query}"))
    return iid


def _json(value) -> str:
    return json.dumps(value, default=str)


async def _network_text(iid: str) -> tuple[str, int]:
    listing = await get_fn("list_network_requests")(instance_id=iid)
    pieces, ids = [_json(listing)], []

    def walk(node):
        if isinstance(node, dict):
            ids.extend(
                node[key]
                for key in ("request_id", "id")
                if isinstance(node.get(key), str)
            )
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(listing)
    pieces += [
        _json(await get_fn("get_request_details")(request_id=request_id))
        for request_id in dict.fromkeys(ids)
    ]
    return " ".join(pieces), len(ids)


def _leaks(label: str, text: str) -> list[str]:
    return [f"{label} holds {form!r}" for form in FORMS if form in text]


async def _everywhere_else(
    iid, tmp_path, outside, answer, backend_log, caplog
) -> list[str]:
    """Every sink a secret could land in, searched for it."""
    log_path, logger = backend_log
    runtime.debug_logger.log_info("canary", "t", f"typed {SECRET}")
    logger.warning("canary %s", SECRET)
    for handler in logger.handlers:
        handler.flush()
    exported = await get_fn("export_debug_logs")(
        filename=str(outside / "debug-export.json"), format="json", include_all=True
    )
    network, count = await _network_text(iid)
    assert count > 0, "the network capture saw nothing: the check is vacuous"
    collected = {
        "the answer": _json(answer),
        "get_debug_view": _json(await get_fn("get_debug_view")()),
        "export_debug_logs": Path(exported).read_text(encoding="utf-8"),
        "network": network,
        "backend log": log_path.read_text(encoding="utf-8"),
        "python records": caplog.text,
    }
    for file in sorted((tmp_path / "logs").rglob("*")):
        if file.is_file():
            collected[f"log dir {file.name}"] = file.read_text(
                encoding="utf-8", errors="replace"
            )
    # the canaries went in with the secret and came out masked: the search is not vacuous
    assert secret_registry.MASK in collected["get_debug_view"]
    assert secret_registry.MASK in collected["backend log"]
    return [leak for label, text in collected.items() for leak in _leaks(label, text)]


async def _submit(iid: str, site: Site, frame: str | None = None):
    """Click the button and wait until the server has the POST."""
    await get_fn("click_element")(instance_id=iid, selector="#go", frame=frame)
    for _ in range(100):
        if site.posts:
            return
        await asyncio.sleep(0.05)


async def test_a_file_secret_is_typed_and_arrives_and_is_found_nowhere_else(
    site, tmp_path, outside, tmp_empty_root, backend_log, caplog
):
    caplog.set_level(logging.DEBUG)
    iid = await _open(tmp_empty_root, site)
    try:
        answer = await get_fn("type_secret")(
            instance_id=iid, selector="#pw", source=str(_secret_file(outside))
        )

        assert answer == {"typed": True}
        # what the page holds is the secret (its length, and the POST below), and the
        # model cannot read it back: any tool's answer masks it
        assert (
            await eval_js(iid, "document.getElementById('pw').value")
            == secret_registry.MASK
        )
        assert await eval_js(iid, "document.getElementById('pw').value.length") == len(
            SECRET
        )
        await _submit(iid, site)
        await navigate_and_settle(iid, site.url("/after"))
        assert [post["password"] for post in site.posts] == [SECRET]
        assert (
            await _everywhere_else(iid, tmp_path, outside, answer, backend_log, caplog)
            == []
        )
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_vault_source_is_refused_so_no_script_can_read_a_stored_password_back(
    site, outside, tmp_empty_root
):
    """The review's scenario: a stored password typed into the agent's own tab is read
    back by ``execute_script`` in a form no masking matches (base64, reversed, split,
    all but the last character). The ``vault:`` source is therefore refused, and the
    field stays empty; ``login`` types a stored password in a tab the agent cannot reach."""
    iid = await _open(tmp_empty_root, site)
    unlocked_vault(
        {"work": password_entry(site="127.0.0.1", hosts=["127.0.0.1"], password=SECRET)}
    )
    try:
        with contextlib.suppress(ToolError):
            await get_fn("type_secret")(
                instance_id=iid, selector="#pw", source="vault:work"
            )

        raw = await eval_js(iid, "btoa(document.getElementById('pw').value)")
        assert SECRET not in base64.b64decode(raw).decode()
        assert await eval_js(iid, "document.getElementById('pw').value.length") == 0
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_page_that_takes_the_focus_is_the_type_text_refusal_and_carries_no_secret(
    site, outside, tmp_empty_root
):
    iid = await _open(tmp_empty_root, site, "?arm=focus")
    try:
        with pytest.raises(ToolError, match="did not take the page's focus") as c:
            await get_fn("type_secret")(
                instance_id=iid, selector="#pw", source=str(_secret_file(outside))
            )

        assert not _leaks("the refusal", str(c.value))
        assert "decoy" in str(c.value)
        assert await eval_js(iid, "document.getElementById('pw').value") == ""
        assert await eval_js(iid, "document.getElementById('decoy').value") == ""
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_the_vault_file_is_refused_as_a_source_and_nothing_is_typed(
    site, outside, tmp_empty_root
):
    iid = await _open(tmp_empty_root, site)
    unlocked_vault({"work": password_entry(password=SECRET)})
    try:
        with pytest.raises(ToolError, match="vault"):
            await get_fn("type_secret")(
                instance_id=iid, selector="#pw", source=str(vault_store.VAULT_PATH)
            )

        assert await eval_js(iid, "document.getElementById('pw').value") == ""
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def _open_framed(site, top_host: str, frame_host: str) -> str:
    """A page on ``top_host`` whose only sign-in form is an iframe on ``frame_host``
    (another site, so Chrome serves it from another process)."""
    spawned = await get_fn("spawn_browser")(headless=True, **sandbox_kwargs())
    iid = spawned["instance_id"]
    src = urllib.parse.quote(site.url("/signin", host=frame_host), safe="")
    await navigate_and_settle(iid, site.url(f"/framed?src={src}", host=top_host))
    return iid


async def _typed_in_the_frame(
    site, tmp_path, outside, backend_log, caplog, iid, **extra
):
    answer = await get_fn("type_secret")(
        instance_id=iid, selector="#pw", source=str(_secret_file(outside)), **extra
    )
    assert answer["typed"] is True
    await _submit(iid, site, extra.get("frame"))
    assert [post["password"] for post in site.posts] == [SECRET]
    assert (
        await _everywhere_else(iid, tmp_path, outside, answer, backend_log, caplog)
        == []
    )
    return answer


async def test_a_file_secret_is_typed_into_a_frame_of_the_same_process(
    site, tmp_path, outside, tmp_empty_root, backend_log, caplog
):
    caplog.set_level(logging.DEBUG)
    iid = await _open_framed(site, "127.0.0.1", "127.0.0.1")
    try:
        answer = await _typed_in_the_frame(
            site, tmp_path, outside, backend_log, caplog, iid
        )
        assert answer["frame_url"] == site.url("/signin")
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_file_secret_is_typed_into_a_frame_another_process_serves(
    site, tmp_path, outside, tmp_empty_root, backend_log, caplog
):
    caplog.set_level(logging.DEBUG)
    iid = await _open_framed(site, "a.localhost", "b.localhost")
    try:
        # another origin than the page: typed into only when the call names the frame
        with pytest.raises(ToolError, match="another origin") as refused:
            await get_fn("type_secret")(
                instance_id=iid, selector="#pw", source=str(_secret_file(outside))
            )
        assert not _leaks("the refusal", str(refused.value))
        answer = await _typed_in_the_frame(
            site, tmp_path, outside, backend_log, caplog, iid, frame="b.localhost"
        )
        assert answer["frame_url"] == site.url("/signin", "b.localhost")
    finally:
        await get_fn("close_instance")(instance_id=iid)
