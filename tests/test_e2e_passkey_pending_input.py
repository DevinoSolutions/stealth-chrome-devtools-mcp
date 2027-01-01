"""Keys and clicks reach a sign-in page that has a WebAuthn request pending (item 2b).

amazon.ca's password page (2026-12-23, 2.1.80) started a passkey request itself and
the report was that no typed key arrived (the vault, ``type_text``) and no probe move
reached the page (``click_element``) while ``paste_text`` and a script's ``.click()``
worked, with the passkey sheet suspected. ``fixture_app/passkey_sign_in.html`` is that
page's shape (a focused ``#ap_password`` with ``current-password``, a Sign in button and
a "Sign in with a passkey" button) and starts, by ``?mode=``, no request (the control),
a CONDITIONAL one (what Amazon starts) or a modal one, in a HEADED Chrome.

What it measured on 2.1.82, Windows, headed, an empty profile: every trusted keydown,
keypress, input, mousemove, mousedown and click reached the page in all three modes,
so the report is NOT reproduced here. These nodes pin that, so a Chrome or a change of
ours that makes a pending request swallow input turns them red; they are evidence
about the fixture's Chrome, not a proof about amazon.ca (where the request, the
account and the passkey sheet are Amazon's and a person's).

CI on 2.1.82 (Chrome 159, first run of these nodes off Windows) read two differences:
on Linux and macOS a MODAL request's sheet takes the keyboard, so no key reaches the
page and ``type_text`` says so ("did not arrive") instead of returning True; and on
macOS the conditional request ends ``rejected:OperationError`` once the passkey button
starts a second one. The modal node therefore pins, off Windows, that the tool either
delivers the keys or refuses in those words, never a silent True with an empty field.

The fixture must be reached as ``localhost`` (an IP is not a valid WebAuthn rpId).
"""

from __future__ import annotations

import sys

import pytest

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    navigate_and_settle,
    sandbox_kwargs,
    warmup_once,
)
from stealth_chrome_devtools_mcp.embedded import display_context
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

pytestmark = [
    integration_pytestmark(),
    pytest.mark.skipif(
        not display_context.can_show_windows(),
        reason="a passkey request is a browser sheet: it needs a window",
    ),
]

SECRET = "marker-pw-1234"


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


async def _page(base: str, mode: str) -> str:
    iid = (await get_fn("spawn_browser")(headless=False, **sandbox_kwargs()))[
        "instance_id"
    ]
    url = base.replace("127.0.0.1", "localhost")
    await navigate_and_settle(iid, f"{url}/passkey_sign_in.html?mode={mode}")
    return iid


@pytest.mark.parametrize("mode", ["plain", "conditional", "modal"])
async def test_keys_and_clicks_arrive_while_a_passkey_request_is_pending(
    fixture_app_server, tmp_empty_root, mode
):
    iid = await _page(fixture_app_server, mode)
    try:
        expected = "none" if mode == "plain" else "pending"
        assert await eval_js(iid, "window.__webauthn") == expected
        try:
            typed = await get_fn("type_text")(
                instance_id=iid, selector="#ap_password", text=SECRET
            )
        except ToolError as error:
            # The sheet of a modal request holds the keyboard on Linux and macOS.
            if mode != "modal" or sys.platform == "win32":
                raise
            assert "did not arrive" in str(error)
            value = await eval_js(iid, "document.getElementById('ap_password').value")
            assert value == ""
            return
        assert typed is True
        assert (
            await eval_js(iid, "document.getElementById('ap_password').value") == SECRET
        )
        await get_fn("click_element")(instance_id=iid, selector="#passkey")
        seen = set(await eval_js(iid, "window.__events"))
        assert {
            "keydown",
            "keypress",
            "input",
            "mousemove",
            "mousedown",
            "click",
        } <= seen
        assert (
            await eval_js(iid, "window.__webauthn")
            in {
                "pending",
                "rejected:NotAllowedError",
                "rejected:OperationError",
                "resolved",
            }
            or mode == "plain"
        )
    finally:
        await get_fn("close_instance")(instance_id=iid)
