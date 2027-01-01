"""``login_frames.holds_typed``: when a field may hold MORE characters than were typed.

Only a phone-like username (digits, spaces and ``()-+.``) may be re-grouped by a masked
field and compared by its letters and digits. Any other username keeps the exact count
rule: ``first.last@x.com`` read back as ``firstlast@x.com`` is another account's address.
A password is only ever counted. No browser: the page comparison is a fake that answers
yes to everything, so a call that reaches it is the defect.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import login_frames


class Field:
    def __init__(self):
        self.scripts = []

    async def apply(self, script):
        self.scripts.append(script)
        return True  # the page "agrees" with anything compared


@pytest.fixture
def counted(monkeypatch):
    """``holds`` (the exact count) answers no: the field holds a different count."""

    async def holds(_tab, _field, _length, _kind="password"):
        return False

    monkeypatch.setattr(login_frames, "holds", holds)


@pytest.mark.parametrize(
    "typed",
    ["first.last@x.com", "a+b@x.com", "first-last@x.com", "first_last@x.com", "alice"],
)
async def test_a_username_that_is_no_phone_number_is_held_by_count_only(counted, typed):
    field = Field()
    assert await login_frames.holds_typed(None, field, typed, "username") is False
    assert field.scripts == []


@pytest.mark.parametrize("typed", ["5195550123", "+1 (519) 555-0123", "519.555.0123"])
async def test_a_phone_number_may_be_regrouped_by_the_page(counted, typed):
    field = Field()
    assert await login_frames.holds_typed(None, field, typed, "username") is True
    assert len(field.scripts) == 1


async def test_a_password_never_reaches_the_page_comparison(counted):
    field = Field()
    assert (
        await login_frames.holds_typed(None, field, "5195550123", "password") is False
    )
    assert field.scripts == []


async def test_a_username_held_by_count_is_held(monkeypatch):
    async def holds(_tab, _field, _length, _kind="password"):
        return True

    monkeypatch.setattr(login_frames, "holds", holds)
    field = Field()
    assert await login_frames.holds_typed(None, field, "first.last@x.com", "username")
    assert field.scripts == []
