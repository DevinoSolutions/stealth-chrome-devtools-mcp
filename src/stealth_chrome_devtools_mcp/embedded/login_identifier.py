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
* nothing says the form is NOT a sign-in (review finding M4): the words of its submit
  control (text, ``value``, ``aria-label``, ``title``), its ``action`` and the field's
  own say subscribe, newsletter, sign up, register, forgot, reset or recover, and the
  action's path is not a registration page. Those are ``login_join``'s words and
  paths, handed to the page as they are, in the languages it reads.

It is still only a text field, so it is a WEAK username: the probe's ``username_strong``
is false for it (true for a field the page hints with ``autocomplete`` or ``type=email``
and for the one before a password field). ``login_discover`` takes a weak one as a form
last, on any page of a walk, and a ``login_url`` wait (:func:`strong_form`) ends on it
only once the page has settled, so a footer box that draws before a script-drawn
sign-in form is not the form. Pinned, with the pages that must NOT count, in
``tests/test_login_form_identifier_first.py``. The page-side text has no backslash of
its own; the two patterns are ``login_join``'s, in JSON.
"""

from __future__ import annotations

import json

from stealth_chrome_devtools_mcp.embedded import login_join

#: ``login_join``'s words and paths as page-side regular expressions.
_JOIN_JS = (
    f"const JOIN_WORDS = new RegExp({json.dumps(login_join.WORDS)}, 'i');\n"
    f"const JOIN_PATH = new RegExp({json.dumps(login_join.PATH)}, 'i');\n"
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
// What the form around ``el`` says it is for: its submit controls' words, its action
// (read as an attribute: a field named ``action`` answers for the property).
const joinsNotEnters = (el) => {
    const action = attrOf.call(el.form, 'action') || '';
    const buttons = submitters(el.form).map((b) => [textIn(b), attrOf.call(b, 'value'),
        attrOf.call(b, 'aria-label'), attrOf.call(b, 'title')].join(' '));
    return JOIN_WORDS.test([wordsOf(el), action].concat(buttons).join(' '))
        || JOIN_PATH.test(action.split(/[?#]/)[0]);
};
const identifierFirst = () => {
    if (passwords.length) return [];
    return inputs.filter((el) => {
        if (isOtp(el) || !textual(el) || !el.form || !submits(el)) return false;
        if (joinsNotEnters(el)) return false;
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
// send as a sign-in: a visible submit control in its form that is not a newsletter,
// sign-up or reset. An email box outside any form is not a form at all.
const hintedUsernames = () => inputs.filter((el) => {
    if (isOtp(el) || !textual(el) || !named(el)) return false;
    return passwords.length || says(el, 'username')
        || (!!el.form && submits(el) && !joinsNotEnters(el));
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
