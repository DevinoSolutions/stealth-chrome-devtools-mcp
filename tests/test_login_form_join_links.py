"""A create-an-account link is never the way to a sign-in form (2026-12-23, newegg).

No browser: :func:`login_form.rank_links` is pure. Newegg's partner home page offers
only "CREATE A NEWEGG ACCOUNT" (``/register``); it scored 20 on the word "account"
alone, because the join penalty named "create account" and "create an account" and not
"create a newegg account", and the walk followed it to the register page.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import login_form, login_join


def _everything(_href):
    return True


def link(text="", href=None, index=0, **more):
    return {
        "index": index,
        "text": text,
        "label": "",
        "title": "",
        "href": href,
        **more,
    }


#: What the real page offered, measured 2026-12-23.
NEWEGG_REGISTER = link("CREATE A NEWEGG ACCOUNT", "https://partner.newegg.com/register")


def test_the_newegg_register_link_is_not_a_candidate():
    assert login_form.rank_links([NEWEGG_REGISTER], _everything) == []


@pytest.mark.parametrize(
    "text",
    [
        "Create a Newegg account", "Create your account", "Create a new account",
        "Create an account", "Create account", "Open an account", "New account",
        "Get your free account", "Join", "Join now", "Join us today", "Sign up",
        "Sign up for an account", "Register", "Register your account", "Registration",
        "Register for an account",
        "Créer un compte", "Créer mon compte", "Créer votre compte client",
        "Nouveau compte", "S'inscrire", "Inscription", "Ouvrir un compte",
        "Crear cuenta", "Crear una cuenta", "Crear mi cuenta", "Registrarse",
        "Registrar", "Abrir una cuenta", "Nueva cuenta",
        "Konto erstellen", "Neues Konto erstellen", "Konto anlegen", "Registrieren",
        "Criar conta", "Criar uma conta", "Cadastre-se", "Cadastrar", "Nova conta",
        "Crea un account", "Crea account", "Registrati", "Nuovo account",
        "Account aanmaken", "Maak een account aan", "Registreren", "Nieuw account",
    ],
)  # fmt: skip
def test_a_way_to_create_an_account_is_never_a_candidate(text):
    assert login_join.says_join(text)  # the words alone: most score 0 with no rule
    # with a target that scores on its own, so only the join rule can drop it
    account = link(text, "https://example.com/account")
    assert login_form.rank_links([account], _everything) == []


@pytest.mark.parametrize(
    "href",
    [
        "https://example.com/register",
        "https://example.com/signup",
        "https://example.com/sign-up",
        "https://example.com/join",
        "https://example.com/create-account",
        "https://example.com/account/create",
        "https://example.com/accounts/new",
        "https://example.com/customer/account/create/",
        "https://example.com/registration",
        "https://example.com/inscription",
    ],
)
def test_an_account_link_that_leads_to_a_registration_page_is_not_a_candidate(href):
    assert login_join.leads_to_join(href)  # the path alone: most score 0 with no rule
    assert login_form.rank_links([link("My account", href)], _everything) == []


def test_it_does_not_matter_which_field_says_it():
    by_label = {**link("", None), "label": "Create a Newegg account"}
    by_title = {**link("Account", None), "title": "Register"}  # "Account" scores alone
    assert login_form.rank_links([by_label, by_title], _everything) == []
    assert login_join.says_join("Create a Newegg account")
    assert login_join.says_join("Register")


@pytest.mark.parametrize(
    "text",
    [
        "Sign in or create an account", "Sign in or register", "Log in / Sign up",
        "Sign in or create a Newegg account", "Se connecter ou créer un compte",
        "Iniciar sesión o crear cuenta",
    ],
)  # fmt: skip
def test_a_link_that_also_says_sign_in_is_still_one_just_less_likely(text):
    plain = link("Sign in", "https://example.com/login", 1)
    both = link(text, "https://example.com/x", 0)
    assert [r["index"] for r in login_form.rank_links([both, plain], _everything)] == [
        1,
        0,
    ]


def test_a_real_sign_in_link_beats_a_register_link_whatever_the_order():
    register = link("CREATE A NEWEGG ACCOUNT", "https://partner.newegg.com/register", 0)
    sign_in = link("Sign in", "https://partner.newegg.com/euf/sellerportal/sign-in", 1)
    got = login_form.rank_links([register, sign_in], _everything)
    assert [r["index"] for r in got] == [1]


@pytest.mark.parametrize(
    ("text", "href"),
    [
        ("My account", "https://example.com/account"),
        ("Account", "https://example.com/accounts/home"),
        ("Mon compte", None),
        ("Your Account", "https://example.com/auth"),
    ],
)
def test_an_ordinary_account_link_is_still_a_candidate(text, href):
    assert login_form.rank_links([link(text, href)], _everything) != []


def test_a_sign_in_page_whose_url_carries_a_register_word_is_still_a_candidate():
    """Only the PATH names what a page is: a return URL in the query does not."""
    got = login_form.rank_links(
        [link("Sign in", "https://example.com/login?next=/register")], _everything
    )
    assert len(got) == 1


@pytest.mark.parametrize(
    ("text", "href", "score"),
    [
        ("Entre ou cadastre-se", "https://example.com/login", 20),
        ("My Account / Register", "https://example.com/login", 40),
        ("Mi cuenta / Registro", "https://example.com/login", 40),
        ("Registered customers", "https://example.com/login", 20),
    ],
)
def test_a_join_wording_on_a_link_to_a_sign_in_page_is_lowered_not_dropped(
    text, href, score
):
    """The page it leads to IS a sign-in page: the words say it also joins, so it is
    less likely (by 40), not hidden."""
    assert login_form.score(link(text, href)) == score
    assert login_form.rank_links([link(text, href)], _everything) != []


@pytest.mark.parametrize(
    "href",
    [
        "https://example.com/register?next=/login",
        "https://example.com/signup?return=/signin",
        "https://example.com/join?continue=/login",
    ],
)
def test_a_registration_page_that_names_a_sign_in_page_in_its_query_is_not_one(href):
    assert (
        login_form.rank_links([link("Registered customers", href)], _everything) == []
    )
    assert login_form.rank_links([link("Join now", href)], _everything) == []


@pytest.mark.parametrize(
    "text",
    [
        "Regístrate", "Regístrate gratis", "Crea tu cuenta", "Crea una cuenta nueva",
        "Créez un compte", "Créez votre compte client", "Inscrivez-vous",
        "Erstellen Sie ein Konto", "Jetzt kostenlos registrieren",
        "Registrieren Sie sich",
    ],
)  # fmt: skip
def test_the_imperative_and_accented_forms_of_a_sign_up_say_join(text):
    """The links of 2026-12-24 that the first list left out: an accented ``Regístrate``,
    the imperative of create (``Crea``, ``Créez``) and German's ``Erstellen Sie``."""
    assert login_join.says_join(text)
    account = link(text, "https://example.com/account")
    assert login_form.rank_links([account], _everything) == []


@pytest.mark.parametrize(
    "text",
    [
        "Sign in", "Log in", "My account", "Your Account", "Iniciar sesión",
        "Se connecter", "Anmelden", "Mon compte", "Mi cuenta", "Mein Konto",
        "Entrar", "Accedi", "Open account menu", "Créer ma liste",
    ],
)  # fmt: skip
def test_a_real_sign_in_or_account_link_never_says_join(text):
    assert not login_join.says_join(text)


def test_a_sign_in_link_next_to_a_register_link_is_the_one_followed_in_any_language():
    for register, sign_in in (
        ("Regístrate", "Iniciar sesión"),
        ("Créez un compte", "Se connecter"),
        ("Registrieren", "Anmelden"),
        ("Create a Newegg account", "Sign in"),
    ):
        got = login_form.rank_links(
            [
                link(register, "https://example.com/account", 0),
                link(sign_in, "https://example.com/login", 1),
            ],
            _everything,
        )
        assert [r["index"] for r in got] == [1], (register, sign_in)
