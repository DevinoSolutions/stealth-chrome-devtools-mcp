"""A field another element takes the focus from while it is focused, in a REAL Chrome.

Amazon's sign-in password box (``#ap_password``) sits beside a hidden autofill hint
(``#ap-credential-autofill-hint``) that takes the page's focus on load and again when
the password box gets it. ``type_text`` focuses the field with ``DOM.focus`` and asks
whether it holds the focus: a page that hands the focus to the hint from the field's own
``focusin`` answers "no" to that first question, although the page does it ONCE and the
very next focus stays. The call failed on a field it could have filled.

The contract these pin: the call focuses the TARGET itself, confirms that the focused
element of the target's own tree is the target, and when something else holds the focus
it focuses the target again, a bounded number of times, before it fails; and the failure
names what holds the focus, so a caller can tell a decoy from a real obstacle.

The page is built by script on top of ``interactions.html`` (no server of its own), so
the only moving parts are the focus handlers below.
"""

from __future__ import annotations

import pytest

from e2e_helpers import (
    eval_js,
    get_fn,
    integration_pytestmark,
    navigate_and_settle,
    sandbox_kwargs,
    warmup_once,
)

pytestmark = integration_pytestmark()

#: Amazon's shape: a hidden hint that has the focus on load, a password box, and a
#: handler that gives the focus to the hint when the box gets it. ``__ARM__`` decides
#: how often and how.
_PAGE_JS = """(() => {
  document.body.insertAdjacentHTML('beforeend',
    '<input id="ap-credential-autofill-hint" autocomplete="off" '
    + 'style="position:absolute;left:0;top:0;width:2px;height:2px;opacity:0">'
    + '<input id="ap_password" type="password">');
  const hint = document.getElementById('ap-credential-autofill-hint');
  const field = document.getElementById('ap_password');
  window.__log = [];
  document.addEventListener('input',
    e => window.__log.push(e.target.id), true);
  hint.focus();
  __ARM__
  return document.activeElement.id;
})()"""

#: The field's own ``focusin`` hands the focus to the hint, once, before the call returns.
_ONCE_SYNC = """
  let stolen = 0;
  field.addEventListener('focusin', () => { if (stolen++ === 0) hint.focus(); });
"""

#: The hint takes it back from a timer, once, shortly after the field has it.
_ONCE_TIMER = """
  let stolen = 0;
  field.addEventListener('focusin', () => {
    if (stolen++ === 0) setTimeout(() => hint.focus(), 20);
  });
"""

#: Every time: a page that never lets the field keep the focus.
_ALWAYS = """
  field.addEventListener('focusin', () => hint.focus());
"""


@pytest.fixture(autouse=True)
async def _warmup():
    await warmup_once()
    yield


async def _page(base: str, arm: str) -> str:
    iid = (await get_fn("spawn_browser")(headless=True, **sandbox_kwargs()))[
        "instance_id"
    ]
    await navigate_and_settle(iid, f"{base}/interactions.html")
    assert (
        await eval_js(iid, _PAGE_JS.replace("__ARM__", arm))
        == "ap-credential-autofill-hint"
    ), "the hint holds the focus when the page loads"
    return iid


async def _value(iid: str, element_id: str) -> str:
    return await eval_js(iid, f"document.getElementById({element_id!r}).value")


@pytest.mark.parametrize("arm", [_ONCE_SYNC, _ONCE_TIMER], ids=["sync", "timer"])
async def test_a_field_that_loses_the_focus_once_is_focused_again_and_typed_into(
    fixture_app_server, tmp_empty_root, arm
):
    iid = await _page(fixture_app_server, arm)
    try:
        assert (
            await get_fn("type_text")(
                instance_id=iid, selector="#ap_password", text="marker-pw-1"
            )
            is True
        )

        assert await _value(iid, "ap_password") == "marker-pw-1"
        assert await _value(iid, "ap-credential-autofill-hint") == ""
        assert set(await eval_js(iid, "window.__log")) == {"ap_password"}
    finally:
        await get_fn("close_instance")(instance_id=iid)


async def test_a_field_that_never_keeps_the_focus_fails_before_typing_and_names_the_holder(
    fixture_app_server, tmp_empty_root
):
    iid = await _page(fixture_app_server, _ALWAYS)
    try:
        with pytest.raises(Exception, match="did not take the page's focus") as c:
            await get_fn("type_text")(
                instance_id=iid, selector="#ap_password", text="marker-pw-2"
            )

        message = str(c.value)
        assert "ap-credential-autofill-hint" in message, message
        assert "marker-pw-2" not in message
        assert "no key or text was sent" in message
        assert await _value(iid, "ap-credential-autofill-hint") == ""
        assert await eval_js(iid, "window.__log") == []
    finally:
        await get_fn("close_instance")(instance_id=iid)
