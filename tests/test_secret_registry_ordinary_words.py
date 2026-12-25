"""A secret that is ordinary text must not be masked INSIDE longer strings.

A stored or typed secret equal to a fragment this server's own answers are made of
(``https``, ``html``, ``json``, ``text``) used to be replaced wherever it occurred, so
every URL in every answer read ``[vault-secret]://a.com`` until a person changed the
password. The rule, in the one home (``secret_registry.ordinary_secret_refusal``): a secret
is refused, and never substring-registered, when it is a piece of this server's own
vocabulary (tool parameter names, URL and content-type words) or only 4-7 lowercase letters.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import secret_registry, vault_store

MARKER = "Mk7-ordinary-marker-5d2"
URL_LINE = "GET https://a.example/index.html as text/json via http, then ttps"


@pytest.fixture(autouse=True)
def _empty_registry():
    secret_registry.clear(timed=True)
    yield
    secret_registry.clear(timed=True)


@pytest.mark.parametrize("word", ["https", "http", "html", "text", "json", "Https"])
def test_a_fragment_of_the_servers_own_text_is_refused_by_one_sentence(word):
    refusal = secret_registry.protocol_word_refusal(word, "that password")

    assert refusal is not None
    assert word not in refusal  # it names no value
    assert "in its own answers" in refusal
    assert vault_store.password_problem(word) == refusal


def test_a_piece_of_a_vocabulary_word_is_refused_too():
    assert secret_registry.protocol_word_refusal("TTPS", "that password")
    assert secret_registry.protocol_word_refusal("me_ur", "that password")
    assert (
        secret_registry.protocol_word_refusal("tml", "x") is None
    )  # under 4: unmasked


@pytest.mark.parametrize("word", ["dragon", "monkey", "abcd", "qwertyu"])
def test_a_short_lowercase_word_is_refused(word):
    refusal = secret_registry.protocol_word_refusal(word, "the secret")

    assert refusal is not None
    assert refusal.startswith("the secret ")
    assert word not in refusal


@pytest.mark.parametrize(
    "value", [MARKER, "Tr0ub4dor&3", "dragonfly", "Dragon", "dragon9", "pa ss&=word"]
)
def test_an_ordinary_password_is_not_refused(value):
    assert secret_registry.protocol_word_refusal(value) is None


@pytest.mark.parametrize("word", ["https", "html", "json", "text"])
def test_a_typed_fragment_never_rewrites_a_url_or_an_answer(word):
    secret_registry.register_for(word, 60)

    assert secret_registry.redact(URL_LINE) == URL_LINE


@pytest.mark.parametrize("word", ["https", "html", "json", "text"])
def test_a_stored_fragment_masks_only_the_whole_value_not_the_text_around_it(word):
    secret_registry.register(word)  # a vault entry stored before the rule

    assert secret_registry.redact(URL_LINE) == URL_LINE
    assert secret_registry.redact(word) == secret_registry.MASK
    assert secret_registry.redact_value({"k": word, "u": URL_LINE}, keys=False) == {
        "k": secret_registry.MASK,
        "u": URL_LINE,
    }


def test_a_stored_short_word_is_masked_as_a_whole_token_only():
    secret_registry.register("monkey")

    assert secret_registry.redact("pw is monkey.") == f"pw is {secret_registry.MASK}."
    assert secret_registry.redact("a monkeys' wrench") == "a monkeys' wrench"
    assert secret_registry.redact("xmonkeyx monkey_ monkey2") == (
        "xmonkeyx monkey_ monkey2"
    )
    assert secret_registry.redact("monkey") == secret_registry.MASK


def test_a_stored_ordinary_value_keeps_the_idle_fast_path_honest():
    assert secret_registry.redact("anything") == "anything"
    secret_registry.register("monkey")
    log = "the monkey sat"
    assert secret_registry.redact(log) == f"the {secret_registry.MASK} sat"
    secret_registry.clear()
    assert secret_registry.redact(log) is log


def test_a_strong_password_is_still_masked_inside_longer_strings():
    secret_registry.register(MARKER)

    assert secret_registry.redact(f"u={MARKER}&x=1") == f"u={secret_registry.MASK}&x=1"


def test_every_tool_name_is_part_of_the_vocabulary(patched_server):
    """A tool's name is in answers and errors (``type_secret: ...``), so a secret that is
    one, or a piece of one, is refused like a parameter name is."""
    from fakes import FakeBrowserManager
    from stealth_chrome_devtools_mcp.embedded.tool_registry import SECTION_TOOLS

    patched_server(browser_manager=FakeBrowserManager())

    names = [name for section in SECTION_TOOLS.values() for name in section]

    assert names
    for name in names:
        assert secret_registry.protocol_word_refusal(name), name
        assert secret_registry.protocol_word_refusal(name.upper()), name
