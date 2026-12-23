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
  ancestor, or "search", "query", "keyword" or ``q`` in those same words.

It is still only a text field, so ``login_discover`` takes it as a form last (``weak``
unless the page also says ``autocomplete=username``). Pinned, with the pages that must
NOT count, in ``tests/test_login_form_identifier_first.py``. No backslash is used, so
the string is the same whether Python reads it raw or not.
"""

from __future__ import annotations

JS = """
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
const identifierFirst = () => {
    if (passwords.length) return [];
    return inputs.filter((el) => {
        if (isOtp(el) || !textual(el) || !el.form || !submits(el)) return false;
        const words = wordsOf(el);
        const searchy = el.type === 'search' || SEARCHY.test(words)
            || !!el.closest('[role=search], search');
        const alone = !inputs.some((other) => other !== el && other.form === el.form
            && !isOtp(other) && textual(other));
        return alone && !searchy && IDENTIFIER.test(words);
    });
};
"""

__all__ = ["JS"]
