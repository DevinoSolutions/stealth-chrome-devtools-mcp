"""How long a secret a tool typed stays masked, which words it may not be, and what an
answer's masking leaves alone (review of ``type_secret``).

* a secret ``type_secret`` read from a file is masked for a bounded time, not for the life
  of the backend, and is forgotten by ``clear`` like the rest;
* a secret equal to a word this server's own answers use (``instance_id``, ``true``,
  ``success``, any tool's parameter name) is never registered, and the tool refuses it
  by a sentence that names no value;
* an answer's DICT KEYS are never masked: they are how a caller reads it.
"""

from __future__ import annotations

import time

import pytest

from stealth_chrome_devtools_mcp.embedded import secret_registry

MARKER = "Mk7-lifetime-marker-5d2"


@pytest.fixture(autouse=True)
def _empty_registry():
    secret_registry.clear(timed=True)
    yield
    secret_registry.clear(timed=True)


def test_a_timed_secret_is_masked_until_its_deadline_and_not_after():
    secret_registry.register_for(MARKER, 0.3)

    assert secret_registry.redact(f"a {MARKER} b") == f"a {secret_registry.MASK} b"
    time.sleep(0.6)
    assert secret_registry.redact(f"a {MARKER} b") == f"a {MARKER} b"


def test_a_timed_secret_is_masked_in_its_encoded_forms_too():
    secret_registry.register_for("pa ss&=word", 5)

    assert "pa%20ss%26%3Dword" not in secret_registry.redact("p=pa%20ss%26%3Dword")


def test_the_longer_of_two_deadlines_wins():
    secret_registry.register_for(MARKER, 5)
    secret_registry.register_for(MARKER, 0.1)
    time.sleep(0.4)

    assert secret_registry.redact(MARKER) == secret_registry.MASK


def test_a_vault_lock_leaves_a_timed_secret_masked_until_its_own_deadline():
    """A file secret typed two minutes before a lock is still in the page, in a network
    record and in a script's reach: the lock forgets the VAULT's values, not it."""
    vault_owned = "Vt9-vault-owned-value-2e8"
    secret_registry.register(vault_owned)
    secret_registry.register_for(MARKER, 60)

    secret_registry.clear()  # what vault_store.lock() calls

    assert secret_registry.redact(MARKER) == secret_registry.MASK
    assert secret_registry.redact(vault_owned) == vault_owned


def test_clear_timed_forgets_a_timed_secret_too():
    secret_registry.register_for(MARKER, 60)

    secret_registry.clear(timed=True)

    assert secret_registry.redact(MARKER) == MARKER


def test_a_timed_secret_still_expires_after_a_clear():
    secret_registry.register_for(MARKER, 0.3)
    secret_registry.clear()
    time.sleep(0.7)

    assert secret_registry.redact(MARKER) == MARKER


def test_a_timed_secret_too_short_to_mask_is_ignored():
    secret_registry.register_for("abc", 60)

    assert secret_registry.redact("abc") == "abc"


@pytest.mark.parametrize(
    "word", ["true", "FALSE", "null", "success", "error", "result", "Typed"]
)
def test_a_word_of_the_servers_answers_is_never_typed_registered_but_a_stored_one_is_masked(
    word,
):
    """The door refuses it and ``register_for`` (a typed secret) holds nothing; one that a
    vault already STORES is masked everywhere, as any stored password is."""
    secret_registry.register_for(word, 60)

    assert secret_registry.redact(f"the answer is {word}") == f"the answer is {word}"
    assert secret_registry.protocol_word_refusal(word, "that password")

    secret_registry.register(word)

    assert word not in secret_registry.redact(f"the answer is {word}")


def test_a_tool_parameter_name_is_a_protocol_word_once_a_tool_has_it():
    secret_registry.note_protocol_words(["a_parameter_name_zz"])

    refusal = secret_registry.protocol_word_refusal("a_parameter_name_zz", "the secret")

    assert refusal is not None
    assert "a_parameter_name_zz" not in refusal  # it names no value
    assert refusal.startswith("the secret ")


def test_an_ordinary_or_short_secret_is_not_refused():
    assert secret_registry.protocol_word_refusal(MARKER) is None
    assert (
        secret_registry.protocol_word_refusal("true"[:3]) is None
    )  # too short to mask
    assert secret_registry.protocol_word_refusal(None) is None


def test_a_dict_key_is_not_masked_when_keys_are_left_alone():
    secret_registry.register(MARKER)
    answer = {MARKER: {"value": MARKER}, "rows": [{MARKER: MARKER}]}

    masked = secret_registry.redact_value(answer, keys=False)

    assert masked == {
        MARKER: {"value": secret_registry.MASK},
        "rows": [{MARKER: secret_registry.MASK}],
    }


def test_a_log_entry_still_masks_its_keys():
    secret_registry.register(MARKER)

    masked = secret_registry.redact_value({MARKER: 1})

    assert masked == {secret_registry.MASK: 1}
