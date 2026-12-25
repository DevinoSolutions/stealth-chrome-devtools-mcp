"""An ordinary secret is refused at the door; one that is HELD is masked everywhere.

A secret equal to a fragment this server's own answers are made of (``https``,
``html``, ``json``, ``text``) or only 4-7 lowercase letters would rewrite every URL it
is a piece of, so a NEW one is refused by one sentence (``secret_registry.
protocol_word_refusal``, the one home) and a typed one is never registered. A password
the vault already stores is masked as a substring wherever it travels, whatever it is:
a leaked password is worse than a garbled answer.
"""

from __future__ import annotations

import urllib.parse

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


@pytest.mark.parametrize("word", ["Element", "Secret", "monkey", "https"])
def test_a_stored_ordinary_value_is_masked_everywhere_it_travels(word):
    """A password already in the vault is masked as a SUBSTRING, whatever it is: a leaked
    password is worse than a garbled answer. Every shape a reviewer found leaking."""
    # the server's vocabulary as a running backend holds it (tool and parameter names)
    secret_registry.note_protocol_words(["type_secret", "extract_element_styles"])
    secret_registry.register(word)  # a vault entry stored before the rule
    mask = secret_registry.MASK
    quoted = urllib.parse.quote(word, safe="")
    shapes = [
        f"password={word}&x=1",
        f'{{"password":"{word}"}}',
        f"?pw={word}",
        f'value="{word}"',
        f"%22{quoted}%22",
        f"{word}\\nnext",  # a JSON-escaped newline right after it
        f"{word}2 {word}_ x{word}x",
        f"a monkeys' {word}s wrench",
        word,
    ]
    for shape in shapes:
        out = secret_registry.redact(shape)
        assert word not in out, (shape, out)
        assert mask in out, (shape, out)
    assert secret_registry.redact_value({"k": word, "u": URL_LINE}, keys=False)[
        "k"
    ] == (mask)


def test_a_stored_https_garbles_urls_by_design_the_door_is_where_it_is_refused():
    secret_registry.register("https")

    assert secret_registry.redact(URL_LINE) != URL_LINE
    assert secret_registry.protocol_word_refusal("https", "that password")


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
