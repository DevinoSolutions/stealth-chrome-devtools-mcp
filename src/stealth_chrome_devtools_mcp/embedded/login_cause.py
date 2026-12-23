"""WHY a login ended as it did, in a small closed set of named causes, and the one
thing to do about it (T-22231).

Every outcome of ``login`` that is not a sign-in, and every refusal, is one of
:data:`CAUSES`, each with a plain sentence and, where a person or an agent can act,
the exact command (:func:`fix`). The detail text of a result may already carry its own
command (a gate refusal names the ``stealthy login edit LABEL --host ...`` that would
allow it); that one is kept, because it knows the host. The rest take the command of
their cause, so no answer ends at "was not found" and leaves the reader to guess.

The cause is read from the outcome and the sentence the login already says, in one
table (:data:`_RULES`, first match wins), not from a second set of flags beside each
``return`` in ``login_flow``: a new sentence that matches no rule is ``other``, whose
fix still tells the person where to look (``stealthy login why LABEL``). The rules are
pinned in ``tests/test_login_cause.py`` against the sentences the real flows produce.

The command is carried, never read back out of text. A command is written with
:func:`command`, which records it against the running login (:func:`login_trace.own`);
:func:`command_in` finds only those. A sentence a page chose (a title, a label) can
hold backticks and a ``stealthy ...`` of its own, but it was never recorded, so it can
never become a ``next`` a person or an agent runs (N3).

No secret and no page text; it imports only :mod:`login_trace`.
"""

from __future__ import annotations

from stealth_chrome_devtools_mcp.embedded import login_trace

#: cause -> what happened, in a plain sentence (``stealthy login why`` prints it).
CAUSES: dict[str, str] = {
    "signed_in": "the login signed in",
    "unknown_login": "no stored login has that label",
    "vault_locked": "the vault is locked, so no login can be used",
    "frozen": "this login was rejected earlier and is frozen, so it is not retried",
    "page_unreachable": "the sign-in page could not be loaded",
    "no_form": "no sign-in form was found on the page",
    "covered_by_dialog": "a dialog (a cookie or consent banner) is open over the "
    "sign-in form, so nothing was typed",
    "host_not_allowed": "the form, or where it sends what is typed, is on a host this "
    "login does not allow, so nothing was submitted (nothing was typed, or what was "
    "typed was cleared, or could not be confirmed cleared)",
    "form_unreadable": "the sign-in form could not be read to check where it sends "
    "what is typed (or the page moved the focus off the field), so nothing was "
    "submitted (nothing was typed, or what was typed was cleared, or could not be "
    "confirmed cleared)",
    "typing_failed": "a field did not take the typed text, so nothing was submitted",
    "no_password_step": "the page did not ask for a password after the username",
    "code_needed": "the site asked for a one-time code",
    "second_step": "the site may have taken the password and now asks for another step "
    "(a security question or another check), so nothing was frozen and the label is "
    "not tried again for a while",
    "password_rejected": "the site refused the password (the login is frozen)",
    "not_confirmed": "the password was submitted but the page gave no clear sign of a "
    "signed-in session",
    "timed_out": "the login ran out of its time and was stopped",
    "browser_not_ready": "the browser could not be used safely for a vault login",
    "other": "the login stopped for a reason this list does not name",
}

#: Said when no command of the detail's own and none of the cause's applies.
_WHY = "`stealthy login why {label}`"
_WATCH = "`stealthy login try {label} --watch`"

#: cause -> the command that deals with it (``{label}`` is the login's label).
_FIX: dict[str, str] = {
    "unknown_login": "`stealthy login list`",
    "vault_locked": "`stealthy login unlock`",
    "frozen": "`stealthy login edit {label}`",
    "page_unreachable": "`stealthy login edit {label} --login-url https://...`",
    "no_form": "`stealthy login edit {label} --login-url https://...`",
    "covered_by_dialog": _WATCH,
    "form_unreadable": _WATCH,
    "typing_failed": _WATCH,
    "no_password_step": _WATCH,
    "code_needed": _WATCH,
    # never a command that submits the password again: read what happened instead
    "second_step": _WHY,
    "password_rejected": "`stealthy login edit {label}`",
    "not_confirmed": _WATCH,
    "timed_out": _WATCH,
    "browser_not_ready": _WHY,
    "other": _WHY,
}

# Each rule: (cause, outcome or None, a phrase of the sentence or None). First wins.
_RULES: tuple[tuple[str, str | None, str | None], ...] = (
    ("signed_in", "logged_in", None),
    ("signed_in", "already_logged_in", None),
    ("signed_in", "use_provider", None),
    ("password_rejected", "rejected", None),
    ("code_needed", "needs_totp", None),
    ("second_step", "needs_user", "now showing another step"),
    ("timed_out", "timed_out", None),
    ("vault_locked", "locked", None),
    ("unknown_login", None, "no stored login named"),
    ("frozen", None, "is frozen so it is not retried"),
    ("covered_by_dialog", None, "a dialog is open over the page"),
    ("form_unreadable", None, "could not be read to check where it sends"),
    ("host_not_allowed", None, "does not allow"),
    ("host_not_allowed", None, "not on a host this login may be used on"),
    ("page_unreachable", None, "could not be loaded"),
    ("no_form", None, "no sign-in form was found"),
    ("no_form", None, "no username or password field was found"),
    ("typing_failed", None, "did not take"),
    ("typing_failed", None, "went away before it could be typed into"),
    ("no_password_step", None, "did not ask for a password"),
    ("not_confirmed", None, "a cookie was set"),
    ("not_confirmed", None, "the page left the login's hosts, but"),
    ("not_confirmed", None, "gave no sign of a session"),
    ("not_confirmed", None, "went back to its first step"),
    ("not_confirmed", None, "gave no clear answer"),
    ("browser_not_ready", "refused", "browser"),
    ("browser_not_ready", "refused", "DevTools"),
)


def command(text: str) -> str:
    """``text`` (a ``stealthy ...`` command the PRODUCT builds) in backticks, recorded
    as the product's own so :func:`command_in` finds it in a detail."""
    login_trace.own(text)
    return f"`{text}`"


#: What ``login_frames.no_field`` writes between the product's sentence and what the
#: page and its frames held: the facts after it are described, not decided.
_LOOKED_AT = " (looked at: "


def of(outcome: str, detail: str) -> str:
    """The cause of a login that ended as ``outcome`` with ``detail``. The rules read
    the product's sentence alone: the "(looked at: ...)" facts after it say what a page
    and its frames held, and an ad frame there ("a host this login does not allow")
    must not turn a page with no form into a refusal about hosts (N6)."""
    sentence = detail.split(_LOOKED_AT, 1)[0]
    for cause, wants, phrase in _RULES:
        if (wants is None or wants == outcome) and (
            phrase is None or phrase in sentence
        ):
            return cause
    return "other"


def command_in(detail: str) -> str:
    """The first command the product built (:func:`command`) that ``detail`` names,
    in backticks; never one a page's own words spell out."""
    found = [(detail.find(f"`{one}`"), one) for one in login_trace.owned()]
    found = [(at, one) for at, one in found if at >= 0]
    return f"`{min(found)[1]}`" if found else ""


def fix(cause: str, label: str, detail: str = "") -> str:
    """The command to run for ``cause``: the one the detail names, else the cause's
    own; empty for a login that signed in."""
    if cause == "signed_in":
        return ""
    return command_in(detail) or _FIX.get(cause, _WHY).format(label=label or "LABEL")


def tail(cause: str, label: str, detail: str) -> str:
    """What to add to a detail so it ends with its fix: nothing when it already names
    a command, else ``"; next: `...`"``."""
    if cause == "signed_in" or command_in(detail):
        return ""
    return f"; next: {fix(cause, label)}"


def attach(result: dict[str, object], label: str) -> None:
    """Give a ``login`` result its ``cause`` and ``next`` (and a detail that ends with
    a command when it had none). A ``signed_in`` result carries an empty ``next``."""
    outcome, detail = str(result.get("outcome", "")), str(result.get("detail", ""))
    cause = of(outcome, detail)
    result["detail"] = detail + tail(cause, label, detail)
    result["cause"] = cause
    result["next"] = fix(cause, label, detail)
