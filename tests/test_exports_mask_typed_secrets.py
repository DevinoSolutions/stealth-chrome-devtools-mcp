"""Every file a tool writes that carries page or network content masks the secrets the
registry holds (``type_secret`` registers the one it types).

The census of the writers a tool reaches, and whether each masks:

* ``response_handler.handle_response`` (the spill file of a large answer): masked, in
  ``test_tool_return_masks_secrets``;
* ``network_interceptor.export_to_json`` (``export_network_data``, whose records hold
  ``post_data``): masked here;
* ``debug_logger`` ``_export_json`` / ``_export_pickle`` / ``_export_gzip_pickle``
  (``export_debug_logs``): masked here;
* ``file_based_element_cloner._save_to_file`` (every ``*_to_file`` extraction and
  ``clone_element_to_file``): masked here;
* ``take_screenshot`` / ``Tab.save_screenshot``: PIXELS, nothing to mask (a password
  field draws bullets); not a text file.
"""

from __future__ import annotations

import gzip
import json
import pickle
import urllib.parse
from pathlib import Path

import pytest

from fakes import FakeBrowserManager, FakeTab, call_tool
from stealth_chrome_devtools_mcp.embedded import secret_registry
from stealth_chrome_devtools_mcp.embedded.debug_logger import DebugLogger
from stealth_chrome_devtools_mcp.embedded.file_based_element_cloner import (
    FileBasedElementCloner,
)
from stealth_chrome_devtools_mcp.embedded.models import (
    NetworkRequest,
    NetworkResponse,
)
from stealth_chrome_devtools_mcp.embedded.network_interceptor import (
    NetworkInterceptor,
)

PASSWORD = "Tr0ub4dor&3-typed-by-type-secret"


@pytest.fixture(autouse=True)
def _registered():
    secret_registry.clear()
    secret_registry.register_for(PASSWORD, 300)
    yield
    secret_registry.clear()


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "home"
    root.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(root))
    return root


def _interceptor() -> NetworkInterceptor:
    interceptor = NetworkInterceptor()
    form = f"user=amin&pw={urllib.parse.quote_plus(PASSWORD)}"
    interceptor._requests["r1"] = NetworkRequest(
        request_id="r1",
        instance_id="i1",
        url="https://example.test/login",
        method="POST",
        post_data=form,
    )
    interceptor._requests["r2"] = NetworkRequest(
        request_id="r2",
        instance_id="i1",
        url="https://example.test/api",
        method="POST",
        post_data=json.dumps({"password": PASSWORD}),
    )
    interceptor._instance_requests["i1"] = ["r1", "r2"]
    interceptor._responses["r1"] = NetworkResponse(
        request_id="r1", status=200, headers={"X-Echo": PASSWORD}
    )
    return interceptor


async def test_export_network_data_masks_a_typed_secret_in_the_post_bodies(
    patched_server, home, tmp_path
):
    srv = patched_server(
        browser_manager=FakeBrowserManager(tabs={"i1": FakeTab()}),
        network_interceptor=_interceptor(),
    )
    out = tmp_path / "net.json"

    await call_tool(srv, "export_network_data", instance_id="i1", filepath=str(out))

    text = out.read_text(encoding="utf-8")
    assert PASSWORD not in text
    assert urllib.parse.quote_plus(PASSWORD) not in text
    assert json.dumps(PASSWORD)[1:-1] not in text
    records = json.loads(text)
    assert secret_registry.MASK in records["requests"][0]["post_data"]
    assert records["requests"][0]["post_data"].startswith("user=amin&pw=")
    assert records["requests"][0]["url"] == "https://example.test/login"  # untouched


def _logger() -> DebugLogger:
    log = DebugLogger()
    # recorded BEFORE the secret was registered, as a page's own request log can be
    secret_registry.clear()
    log.log_info("page", "form", f"submitted {PASSWORD}")
    log._info[-1]["data"] = {"body": PASSWORD, PASSWORD: 1}
    secret_registry.register_for(PASSWORD, 300)
    return log


@pytest.mark.parametrize("fmt", ["json", "pickle", "gzip-pickle"])
async def test_export_debug_logs_masks_a_typed_secret_in_every_format(
    patched_server, home, tmp_path, fmt
):
    srv = patched_server(debug_logger=_logger())
    out = tmp_path / "log.json"

    result = await call_tool(srv, "export_debug_logs", filename=str(out), format=fmt)

    written = Path(result["filepath"] if isinstance(result, dict) else result)
    raw = written.read_bytes()
    if fmt == "gzip-pickle":
        raw = gzip.decompress(raw)
    assert PASSWORD.encode() not in raw
    if fmt != "json":
        assert PASSWORD not in repr(pickle.loads(raw))  # noqa: S301  PERMANENT(a pickle this test wrote itself)
    else:
        assert secret_registry.MASK in raw.decode()


async def test_every_to_file_extraction_masks_a_typed_secret(tmp_path):
    cloner = FileBasedElementCloner(str(tmp_path / "clones"))

    path = cloner._save_to_file(
        {
            "html": f'<input id=pw value="{PASSWORD}">',
            "attributes": {"value": PASSWORD},
            "nested": [{"text": PASSWORD}],
        },
        "extraction.json",
    )

    text = Path(path).read_text(encoding="utf-8")
    assert PASSWORD not in text
    assert json.loads(text)["attributes"] == {"value": secret_registry.MASK}
    assert "html" in json.loads(text)  # keys are kept
