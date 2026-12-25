"""The identifier-first page: ONE text field in a form is the username (2026-12-23).

``login_form``'s page-side library takes a text input for the username only when it
says so (``autocomplete`` names ``username`` or ``email``, or it is ``type=email``) or
when a password field follows it. An identifier-first page shows neither yet: Best Buy
Marketplace's login (Mirakl) is a plain ``<input type=text name=username id=username
placeholder="Your login">`` in a form with a "Next" button, and the password step
appears after it. The probe said "no username", so nothing was typed and the login
ended ``needs_user`` (``no_form``) on the page it was meant to sign in on.

:data:`JS` adds ``identifierFirst()`` to the library, used by ``usernames()`` when no
password field is showing. A field counts only when ALL of these hold, because a lone
text field is far more often a search box or a postcode than a sign-in:

* it is a text-like input a person could use (``inputs``), not a one-time code;
* it is inside a ``<form>`` that has a visible submit control (a page that is not one
  has no readable action to check), and it is the form's only text-like field;
* what it says about itself (``name``, ``id``, ``placeholder``, ``aria-label``,
  ``title`` and its ``<label>``) names an identifier: user name or id, login, sign in,
  e-mail, identifier, in a few languages;
* nothing says it is a search: ``type=search``, a ``role=search`` or ``<search>``
  ancestor, or "search", "query", "keyword" or ``q`` in those same words;
* nothing says the form is NOT a sign-in (review finding M4): ``signsIn`` (below)
  reads the words of its submit controls (text, ``value``, ``aria-label``, ``title``),
  its ``action``'s PATH (never its query or fragment: ``/signin?return_to=/register``
  is a sign-in) and the field's own. A newsletter, subscription or reset word always
  says it is not. A join word (sign up, register, create an account) says it is not
  UNLESS a control also says sign in ("Log in or sign up", "Sign in or create account"),
  or, when only a button says it, goes on ("Continue" beside "Sign up"); and an action
  whose path is a registration page always says it is not. Those are ``login_join``'s
  words and paths, handed to the page as they are, in the languages it reads.

A ``type=email`` or ``autocomplete=email`` field that is in NO ``<form>`` (a script of a
single-page app sends it) is a sign-in step when the nearest ancestor that holds any
button, not climbing past another text field, has one that says sign in, log in,
continue or next (in the languages :data:`SIGNIN` and :data:`STEP` list) and the words
above do not rule it out; a stray email box with no such button (Newegg's partner home
page) is not a form. A field that says ``autocomplete=username`` is the username
wherever it is.

It is still only a text field, so it is a WEAK username: the probe's ``username_strong``
is false for it (true for a field the page hints with ``autocomplete`` or ``type=email``
and for the one before a password field). ``login_discover`` takes a weak one as a form
last, on any page of a walk, and a ``login_url`` wait (:func:`strong_form`) ends on it
only once the page has settled, so a footer box that draws before a script-drawn
sign-in form is not the form. Pinned, with the pages that must NOT count, in
``tests/test_login_form_identifier_first.py``. The page-side text has no backslash of
its own; the patterns are ``login_join``'s and this module's, in JSON.
"""

from __future__ import annotations

import json

from stealth_chrome_devtools_mcp.embedded import login_join

#: Words of a control that says it SIGNS IN (not merely goes on), whole words, in the
#: languages ``login_form`` reads. A join word beside one of these is a page that offers
#: both ("Log in or sign up"), not a registration page.
SIGNIN = (
    "(^|[^a-z])(sign[-_ ]?in|log[-_ ]?(in|on)|connexion|connecter|inicia(r)?[-_ ]sesi"
    "|iniciar|entrar|acceder|ingresar|anmelden|anmeldung|einloggen|accedi|accesso"
    "|inloggen|aanmelden)([^a-z]|$)"
)

#: Words of a control that only goes ON ("Continue", "Next"): enough for a button of a
#: page with no ``<form>`` to be a step of a sign-in, and enough to outweigh a join word
#: that only another BUTTON says (a "Sign up" beside it), never one the field or the
#: action says.
STEP = (
    "(^|[^a-z])(continue|next|continuer|suivant|continuar|siguiente|seguinte"
    "|pr.ximo|weiter|continua|continuare|avanti|doorgaan|volgende)([^a-z]|$)"
)

#: ``login_join``'s words and paths, and the two above, as page-side expressions.
_JOIN_JS = (
    f"const JOIN_ONLY = new RegExp({json.dumps(login_join.JOIN)}, 'i');\n"
    f"const LOST_ONLY = new RegExp({json.dumps(login_join.LOST)}, 'i');\n"
    f"const JOIN_PATH = new RegExp({json.dumps(login_join.PATH)}, 'i');\n"
    f"const SIGNIN = new RegExp({json.dumps(SIGNIN)}, 'i');\n"
    f"const STEP = new RegExp({json.dumps(STEP)}, 'i');\n"
)

JS = (
    _JOIN_JS
    + """
// An identifier-first page (login_identifier): ONE text field of a form, no password
// field yet, that says it is an identifier and does not say it is a search.
const IDENTIFIER = new RegExp(
    '(^|[^a-z])(user[-_ ]?(name|id)?|log[-_ ]?in|sign[-_ ]?in|e[-_ ]?mail|identifier'
    + '|identifiant|utilisateur|courriel|usuario|correo|benutzer|nutzer|utente'
    + '|gebruiker)([^a-z]|$)', 'i');
const SEARCHY = new RegExp('search|query|keyword|(^|[^a-z])q([^a-z]|$)', 'i');
const wordsOf = (el) => ['name', 'id', 'placeholder', 'aria-label', 'title']
    .map((attribute) => attrOf.call(el, attribute) || '')
    .concat(Array.from(el.labels || []).map(textIn)).join(' ');
const buttonWords = (b) => [textIn(b), attrOf.call(b, 'value'),
    attrOf.call(b, 'aria-label'), attrOf.call(b, 'title')].join(' ');
const pathOf = (url) => (url || '').split(/[?#]/)[0];
// The controls that would send ``el``: its form's submit controls, or, for a field in
// no form (a script sends it), the visible buttons of the nearest ancestor that has
// any, without climbing past an ancestor that holds another text field (a button of
// that field's group, not this one's).
const controlsOf = (el) => {
    if (el.form) return submitters(el.form);
    const buttons = Array.from(document.querySelectorAll(
        'button, input[type=button], input[type=submit], [role=button]'
    )).filter((b) => !b.form && visible(b));
    for (let up = parentOf.call(el); up; up = parentOf.call(up)) {
        if (inputs.some((other) => other !== el && !isOtp(other) && textual(other)
            && containsOf.call(up, other))) return [];
        const found = buttons.filter((b) => containsOf.call(up, b));
        if (found.length) return found;
    }
    return [];
};
// Whether ``el`` can be SENT AS A SIGN-IN: what its form, or the buttons beside it,
// say.
// A newsletter, subscription or reset word never is. A join word (sign up, register,
// create an account) is not either, unless the controls also say SIGN IN ("Log in or
// sign up") or, when only a button says it, go on ("Continue" beside "Sign up"); the
// action is read by its PATH (its query names where to go back to). An action that is a
// registration page is not one. A field in no form needs a control that says sign in,
// continue or next.
const signsIn = (el) => {
    const action = el.form ? pathOf(attrOf.call(el.form, 'action')) : '';
    const buttons = controlsOf(el).map(buttonWords).join(' ');
    const own = [wordsOf(el), action].join(' ');
    if (JOIN_PATH.test(action) || LOST_ONLY.test(own + ' ' + buttons)) return false;
    if (JOIN_ONLY.test(own + ' ' + buttons) && !SIGNIN.test(action + ' ' + buttons)
        && (JOIN_ONLY.test(own) || !STEP.test(buttons))) return false;
    return !!el.form || SIGNIN.test(buttons) || STEP.test(buttons);
};
const identifierFirst = () => {
    if (passwords.length) return [];
    return inputs.filter((el) => {
        if (isOtp(el) || !textual(el) || !el.form || !submits(el)) return false;
        if (!signsIn(el)) return false;
        const words = wordsOf(el);
        const searchy = el.type === 'search' || SEARCHY.test(words)
            || !!el.closest('[role=search], search');
        const alone = !inputs.some((other) => other !== el && other.form === el.form
            && !isOtp(other) && textual(other));
        return alone && !searchy && IDENTIFIER.test(words);
    });
};
// The fields the page hints are the username (``autocomplete``, ``type=email``). With a
// password field on the page that is enough. Without one, ``type=email`` only names an
// address: the username is the one the page says is (``autocomplete=username``) or can
// send as a sign-in (``signsIn``): a field of a form that is not a newsletter, sign-up
// or reset (Enter sends a lone field), or one in no form beside a button that says sign
// in, continue or next. An email box with no such button is not a form at all.
const hintedUsernames = () => inputs.filter((el) => {
    if (isOtp(el) || !textual(el) || !named(el)) return false;
    return passwords.length || says(el, 'username') || signsIn(el);
});
// The username is a guess from the field's words alone: nothing hints it (no
// ``autocomplete``, no ``type=email``) and no password field follows it.
const identifierOnly = () => !passwords.length && !hintedUsernames().length
    && identifierFirst().length > 0;
"""
)


def strong_form(state: dict[str, bool], _url: str = "") -> bool:
    """Whether a reading of the page shows a form to use AT ONCE: a password or one-time
    code, or a username the page hints. A username that is only a guess from a lone
    field's words (``username_strong`` false) waits for the page to settle, so the form
    a script draws a moment later is not passed over for it. A reading without the key
    (``username_strong``) is a strong one."""
    username = state["username"] and state.get("username_strong", True)
    return bool(username or state["password"] or state["otp"])


__all__ = ["JS", "strong_form"]
