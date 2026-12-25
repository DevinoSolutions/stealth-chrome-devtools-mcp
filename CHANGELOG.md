# Changelog

## Unreleased

### A login through a provider the browser is already signed in at stores no password

`stealthy login add X --via google` was refused unless `google` was itself a password login, so a site with a "Continue with Google" button needed the Google password in the vault. A **provider login with an account** needs none: `stealthy vault add SITE --provider google --account EMAIL` (or `add_login(site, provider="google", account=EMAIL)`; `--login-url` names the sign-in page and `--allow-consent` lets a consent screen be accepted) records the site, the provider and the account to pick, and nothing secret. It assumes the profile is already signed in at the provider, by hand. Tests: `tests/test_provider_account_entry.py`, `tests/test_cli_login_account.py` (the entry), `tests/test_login_provider_account.py` and `tests/test_login_cause.py` (the pieces), and `tests/test_e2e_login_bed.py::test_provider_account` (the flow, headed Chrome, against a fake provider on another origin: red before, green after).

- **`login(instance_id, label)` on such a login** asks the site's home page whether it already shows a session (`already_logged_in`, the provider is never visited), else opens the sign-in page (or walks to the page that shows the button: `login_discover`'s walk now takes an optional question to stop on), presses the site's "Continue with Google" button, reads each page of the provider (only when its origin is exactly the provider's), picks the account chooser's row that shows exactly the stored account and, only with `allow_consent`, presses a consent button; it ends `logged_in` only when the site's home page then shows a session. **It types nothing, anywhere, and a login of this kind is never frozen.** Every ending is `needs_user` with its own `cause` and the trace: `provider_signed_out` (the browser is not signed in at the provider, or its chooser lists the account as "Signed out"), `provider_account_missing` (says how many accounts were offered, never which), `provider_reauth` (the provider asks for its password or another check), `provider_consent`, `provider_button_missing`, `provider_stuck`, and `not_confirmed` when the provider sent the browser back to a site that still shows no session. The code is `login_provider_account.py`; what a provider's pages look like is data (`login_providers.PROVIDERS`), and the test suite registers its fake provider by putting a row there for one test, so production trusts exactly `https://accounts.google.com`.
- **A button on an identity page of another domain, and a provider in a pop-up window.** A seller portal's "Sign In" often sends the tab to an identity service (`account.vendor.com`) that holds the "Sign in with Google" button, and that button often opens Google in a pop-up window that reports back to its opener. The login now walks to such a page (`login_identity`: plain `https`, an OAuth `redirect_uri` back to the site, the first such host only, noted in the trace as `identity_host`; nothing is typed there; the site's "Sign Up" link and the page's reCAPTCHA frame are never pressed), presses a button whose words sit in a child with `pointer-events:none`, and follows the provider into a pop-up window as it does in the tab (`login_seal.keep_popups`: the tab's popups are kept sealed for the login, read only while on the provider's exact origin and all closed before it ends). A press that opens no window and moves the tab nowhere within 15 s ends `needs_user` with the new cause `provider_window_missing`. **Every press of this login is a real coordinate click** (`trusted_press.press`: `click_element`'s scroll, aim and CDP mouse input, with no `el.click()` fallback), so a button, a chooser row or a consent button that acts only for a trusted click (`event.isTrusted`) works and a pop-up gets the user activation it needs; before, they were script clicks and such a page did nothing. **A pop-up is kept only when it opens blank or on the provider's exact origin**; a pop-up of any other page is closed on arrival (a blank one sent elsewhere, once it has stayed there 2 s without ever being on the provider's) and ends the login as `provider_stuck` ("opened a window of a page that is not the provider's, which was closed unread"). The bed gained a seller portal with an identity host on a third origin (`tests/login_bed_identity.py`): redirect, pop-up that continues through `postMessage`, a pop-up that never opens, and the provider signed out in the pop-up (three were red before). The bed's hosts are all `127.0.0.1`, so the identity gate's refusals are pinned in `tests/test_login_identity.py` instead.
- **Only Google is read.** Its chooser (`[data-identifier]` rows) and consent words are the only ones looked at, so any other `--provider` is refused when the login is added. **A consent button is pressed only on the provider's consent screen** (`Provider.consent_page`, the browser's path: for Google `/signin/oauth/consent`, `/signin/oauth/id`, `/signin/oauth/legacy/consent`, not measured against the real pages) and only with `allow_consent`; a "Continue" on any other page of the provider is never pressed (`provider_stuck` after 12 s). **A provider that shows nothing to answer** (one account signed in and no chooser, or a page that passes between two polls) is a success once the tab is back on a page of the site that shows a session. A "Continue with Google" drawn only inside Google's own cross-origin frame (Google's own button) is NOT built: it ends `needs_user` with its own cause `provider_button_in_frame`, and nothing is pressed. Not measured: a real Google chooser (the fixture reproduces its markup; the owner's run against a Google-signed-in profile is the proof).

### Login bed: a late password field, and the signed-in re-entry page

- **A captcha checkbox press that ends `unsafe` bans the page's ORIGIN, and only another origin's frame counts as unsafe.** The ban was on `(type, document address, label)`, all of which the page chooses, so a relabelled box or a `pushState` was a new box and another press on a page that had already swapped something under the first. It is on `location.origin` now (every checkbox and rule box of that origin, until the backend restarts; `get_captcha_status` says so). A legitimate box whose own widget opens a dialog or a challenge frame over itself was banned as swapped; after the press only a frame whose origin differs from the page's and is not a captcha provider's (`captcha_clicker.classify`) counts, judged from the page script and from Chrome's own frame tree (`captcha_origin`). Not distinguishable: a first-party widget that loads its challenge from a third-party host `classify` does not list looks like a swapped-in frame (one press, then banned, as before), and same-origin content swapped under a box is not a finding. `tests/test_captcha_checkbox.py`, `tests/test_captcha_checkbox_integration.py`.
- **`select_option`, `upload_file` and `get_element_state` find an element again inside an out-of-process frame.** When the element re-rendered between the find and the act, the re-run searched for the frame BELOW the frame's own tab (an out-of-process frame has a tab of its own, which `Locator` kept in place of the page's) and said "no frame of this page has '...' in its URL". `Locator` now looks from the page every time and keeps the frame's tab only for the reads that follow. `tests/test_frame_scope_and_reach_hermetic.py` and, in real Chrome for all three frame kinds and all three tools (the frame's element replaced once right after it is found), `tests/test_e2e_frame_reach.py` (the three cross-site cases failed before).
- **An email-first sign-in page is the sign-in form however it is built.** A `type=email` box with no password field yet was rejected as "no form" (and the login ended `needs_user`) when its button said "Log in or sign up" / "Sign in or create account", when its form's `action` was `/signin?return_to=/register` (the QUERY was matched for join words), or when the page had no `<form>` at all (a bare input and a button in a div, as single-page sign-in pages are). A join word now rules a field out only when no control also says sign in (or, when only a button says it, goes on: "Continue" beside "Sign up"); newsletter, subscribe and reset words always do, and an action is read by its PATH only. A field in no form is a sign-in step when the nearest button beside it says sign in, log in, continue or next (English, French, Spanish, Portuguese, German, Italian, Dutch). The Newegg shape (a stray email box with no button, beside a register link) is still not a form, nor is one whose only button says Go or Subscribe. `tests/test_login_form_identifier_first.py` (20 pages), bed cases `user_first_formless`, `user_first_formless_wrong` and `user_first_formless_wrong_reload` (a wrong password on that page ends `needs_user` / `not_confirmed`, never `logged_in`, the entry is not frozen: the page cannot tell a wrong username from a wrong password).
- **`login`: a username is no longer submitted alone while the page may still be drawing its password field.** A form with a username and no password yet is either an identifier-first page or a one-form page whose script adds the password field a moment later; Enter on the second posted the username alone, the page came back, and the password was typed into a form whose username was empty. The login now waits on the condition (a password or one-time-code field showing), bounded by the 3 s the document needs to count as settled (`login_settle.late_password`); an identifier-first page costs the rest of that window once. Bed case `late_password` (was `xfail`), `tests/test_login_settle.py`.
- **Bed case `reauth` is green with no fix of its own**: its red reason (the walk's home was hard-coded `https://<host>/`, a server the loopback bed site is not) is the same cause the Newegg bed fix removes (`login_home.walk_root`). A second case, `reauth_page`, pins the password re-entry page itself (a signed-in profile sent there): the password is typed once and the login ends `logged_in`. `tests/test_login_already_signed_in.py` pins the walk's origin.

### Typing: a field in a frame, a secret typed unseen, a focus that is taken back, the shots folder

Each item has a test that failed before its fix (`tests/test_e2e_frame_reach.py`, `tests/test_frame_scope_and_reach_hermetic.py`, `tests/test_e2e_type_secret.py`, `tests/test_type_secret_source.py`, `tests/test_tool_return_masks_secrets.py`, `tests/test_e2e_type_text_focus_theft.py`, `tests/test_screenshot_shots_folder.py`).

- **`type_text`, `type_secret` and `click_element` reach a field inside a frame** (App Store Connect's `idmsa.apple.com` and Newegg's `secure.newegg.com` sign-in frames could not be typed into). The rule, which keeps every call that names no frame safe: with no `frame`, the page's own document is asked first and keeps the whole wait it always had, so a field the page draws late is waited for and a page with no frame answers as before. A frame is looked in only after the page has loaded (`readyState` `complete`) and still has no match one second later, and automatically only a frame of the page's own origin (scheme, host and port; `about:blank` frames inherit it; every frame on the way down must be too). A selector that only a frame of another origin holds is refused, naming the frame(s), and the new optional `frame` argument (a part of the frame's URL, query included) acts in any frame at once, without asking the page. A selector that matches in more than one frame it may look in is refused, naming them. A field in a frame answers `{"typed": True, "frame_url": ...}` (and `click_element`'s record gains `frame_url`) instead of `True`; the URL has no query or userinfo. `wait_for_element`, `query_elements`, `paste_text`, `select_option` and `upload_file` still resolve in the page's own document (`frame_reach.py`, `frame_scope.py`; `element_resolution.poll` is `_wait_for`'s loop made public). Two defects of the first version of this change, found by review and fixed before release: a page element that rendered late lost to any frame that already matched (`click_element("button")` right after `navigate` acted in a third party's iframe and reported success), and an XPath for one frame also matched the frames nested in it, so a field in a nested frame could be resolved while the answer named the outer frame (and was refused as ambiguous when no frame was named). Measured in real Chrome (headless; the typing and the ambiguity cases also with a visible window) with the form POST read server-side: same-origin, same-site and cross-site (out-of-process) frames, one level and two out-of-process levels down, CSS and XPath, nested XPath, a frame drawn 1.5 s late, a page field drawn 0.7 s late beside a frame that already has one. Not measured: a real third-party sign-in page. A call with a wait shorter than the one-second grace never looks in a frame by itself; `frame=` does.
- **`type_secret(instance_id, selector, source, ...)`** types a secret the caller never sees. `source` is the path of a local file (a regular file of at most 4096 bytes) whose first line is the secret. The vault, its audit log, the backend token, browser profiles and credential stores are refused as files, and so is a pipe or a device (read from `stat`, never opened: opening a named pipe waits for a writer). It is `type_text`'s own typing. Every tool answer and error masks a registered secret (`tool_registry._masking_secrets`), and so does a response too large to inline before it is written to its spill file (`response_handler.handle_response`; the file's path was handed to the caller with the secret in it, in plain text). **There is no `vault:LABEL` source.** An earlier draft typed a stored login's password into the agent's own tab; review showed that `execute_script` returns it back as `btoa(pw.value)`, reversed or split, in no form a mask matches, and that a key listener the agent installed first sees every character, so no masking and no seal of that tab can hold (a seal is sound only for a tab the agent never had script in). `vault:` is refused with a sentence pointing at `login`, which opens a fresh tab, seals it, types and closes it. What `type_secret` does give: the password is not in the model's context, an answer, an error, a log or the debug view. What it does not: a script the caller runs in that page can read the field back, a page's own script sees it, the call's duration still shows how long the secret is, and a secret shorter than four characters is not masked. The tool count is 105 (`secret_typing.py`).
- **`type_text` takes the page's focus back instead of failing on the first theft.** A page that moved the focus to a hidden sibling (Amazon's `#ap_password` and `#ap-credential-autofill-hint`) made the call fail. The field is now focused up to three times, confirmed each time, and only then fails, naming the element that holds the focus (tag, type, id, name).
- **`take_screenshot` may write under `~/.stealth-mcp/shots/`**, which the secret-location rule refused as part of the server's state. Only that folder (a real folder, not a link) is exempt; the vault, the backend token, the logs and a neighbouring `shots-x` folder are still refused.

#### Review fixes to the above, round 2 (typing side; independent security review)

Each has a test that failed before its fix (`tests/test_frame_scope_and_reach_hermetic.py`, `tests/test_e2e_frame_reach.py`, `tests/test_secret_registry_lifetime.py`, `tests/test_exports_mask_typed_secrets.py`, `tests/test_tool_return_masks_secrets.py`, `tests/test_type_secret_source.py`).

- **A blank `frame` is no frame (N1, HIGH).** `frame=""` is a substring of every URL: it named every frame, skipped the page's own document and the origin rule. Blank or whitespace now means none, in `type_text`, `type_secret` and `click_element`.
- **A call that names no frame gives the page its whole wait (N2, HIGH).** The other-origin refusal used to be raised inside the poll, ending the wait at about one second, and a same-origin frame won at one second over a page element that appears at three. The page keeps the whole wait; the frames are asked once, when it is over. (A field you know is in a frame is reached sooner with `frame=`.)
- **A frame's origin is Chrome's, not its URL's (N3).** `about:srcdoc` / `about:blank` always counted as the page's own, so a sandboxed `srcdoc` (webmail, previews) was typed into by a call that named no frame. The origin is `Frame.securityOrigin`; an opaque one is foreign.
- **`frame=` matches a host or a path, never a substring of the query (N4).** `github.com` names `login.github.com` and not `notgithub.com` or `...?next=https://github.com`; `/appleauth` or `host/path` match the frame's path.
- **A typed secret is masked in every file a tool writes (F9).** `export_network_data` (the form POST carries it), `export_debug_logs` (JSON and both pickles) and every `*_to_file` extraction masked nothing; they do now (census in `tests/test_exports_mask_typed_secrets.py`).
- **Answer masking leaves keys alone, a file secret is masked for 30 minutes, and a secret that is a word of the server's answers is refused (F8).** A secret equal to an `instance_id` used to rename that key in every answer. `type_secret` registered a file's first line for the life of the backend when no vault was open; it is now masked for 30 minutes. A secret equal to `true`, `success`, `instance_id`, a parameter name... would mask the server's own answers, so it is refused (`secret_registry.protocol_word_refusal`).

#### Review fixes to the above, round 3 (masking remainders)

Each has a test that failed before its fix (`tests/test_secret_registry_ordinary_words.py`, `tests/test_secret_registry_lifetime.py`, `tests/test_exports_mask_typed_secrets.py`).

- **An ordinary secret is refused at the door, and one that is held is always masked as a substring.** A stored or typed secret equal to a fragment of this server's own text (`https`, `html`, `json`, `text`) turned every URL in every answer into `[vault-secret]://a.com` until the password was changed. `secret_registry.protocol_word_refusal` (still the one home, reached by `add_login`, `edit_login`, the vault routes and `type_secret`) now refuses a value that is 4-7 lowercase letters, or is a word or a piece of a word of the server's vocabulary (answer keys, every tool's parameter name, URL and content-type words), by one sentence that names no value. A password already stored (before the rule) is masked as a substring everywhere it travels (`password=Element&x=1`, `{"password":"Element"}`, `%22monkey%22`, `monkey2`), exactly like any other: a leaked password is worse than a garbled answer, so there is no weaker whole-string / whole-token form for it (an earlier draft of this fix had one, and it leaked). A person typing one at `stealthy login add` / `edit` (the passphrase path, which does not go through the door) keeps it and is told once on stderr that it will be masked wherever it appears in tool answers.
- **A vault lock no longer unmasks a typed file secret.** `clear()` also dropped what `type_secret` registered for 30 minutes, so a secret typed two minutes before a lock read back in the clear. Only the vault's own values are cleared now; a timed one lives to its own deadline.
- **`export_network_data` masks a response body before base64 (and so does `get_response_content`).** A site that echoes a typed secret left it decodable in the export file, and in the base64 `get_response_content` answers for a body that is not UTF-8. The bytes are masked first (`secret_registry.redact_bytes`; `redact_value` masks `bytes` values too, which covers the stored body `get_response_details` returns).
### Every tool that takes a selector reaches a frame by one rule, and a long wait still reaches the frames

Each item has a test that failed before its fix (`tests/test_e2e_frame_reach.py`, `tests/test_frame_scope_and_reach_hermetic.py`).

- **`wait_for_element`, `query_elements`, `paste_text`, `select_option`, `upload_file` and `get_element_state` take `frame=`**, the argument `type_text`, `type_secret` and `click_element` take, through the same helper (`frame_reach`): the page keeps the whole wait, a frame of the page's own origin is used once it is over, a frame of another origin is refused by name, and `frame=` reaches any frame at once. The reading tools follow the same rule as the acting ones: what a third party's frame holds is not read by a call that did not name it. An answer from a frame carries `frame_url` (`wait_for_element` answers `{"found": true, "frame_url": ...}`, `paste_text` `{"pasted": true, ...}`, each `query_elements` row has `frame_url`); a page that has no frame answers as before. The other selector tools, the `extract_element_*`, `clone_element_*` and `*_to_file` family, are the cloner's and take no `frame`.
- **A wait of 30 s or more reached neither the frames nor the refusal.** `click_element(timeout=40000)` waited 40 s inside the 30 s whole-call limit and answered `CDP operation timed out`, never the frame's match or the "pass `frame=`" refusal; `upload_file` had the same limit. The whole-call limit is now the wait plus time for the frames (`frame_reach.call_limit`), for every tool that has a timeout (`click_element`, `upload_file`, `wait_for_element`), and the typing tools' limit cannot be less than their default wait plus that time.
- **The refusal says what to pass.** A selector that only another origin's frame has is refused naming each such frame and the exact `frame=` that names it (`frame="b.example"`, or with the path when the host alone would also name another frame, or `about:srcdoc`).
- **A sandboxed frame whose URL is on the page's own origin** (`<iframe sandbox src="/form">`) is another origin (its document's origin is opaque): pinned in real Chrome.

### An agent can set the vault up: `add_login`, `edit_login` and `stealthy login add | edit | list` need no terminal once a person has unlocked it

The owner's rule changed: an agent must be able to help set the vault up. What stays: a password is never returned to an agent and never written to a log. What goes: the rule that only a person at a terminal can put one in. The passphrase is unchanged; a person types it, once, with `stealthy login unlock`.

- **`stealthy login add` no longer hangs without a terminal.** With `--password-stdin` and a backend of this release holding the vault unlocked, `add` finishes with no prompt of any kind. Cause: with no terminal `secret_prompt.read_secret` fell to `getpass`, which on Windows reads the console and not the pipe, so the command waited for ever with no output. `read_secret` now refuses without a terminal (`NoTerminalError`) and reads nothing; `add` refuses in one sentence naming `stealthy login unlock` when the vault is locked, and names the missing `--user` or `--password-stdin` when one is not given. A walk of the site's sign-in form (which opens a browser a person watches) is skipped without a terminal; `stealthy login pin` records the hosts later.
- **`stealthy login edit` and `list` go through the unlocked backend too.** `edit` sends a change (`--password-stdin`, `--user`, `--login-url`, `--host`, `--home-url`; as before, an edit clears a frozen login) to the backend (`POST /_stealth/vault/edit`), `list` asks it for what the `list_logins` tool shows (`GET /_stealth/vault/list`). A change that would let a stored password be typed on a host the login did not allow is refused, whether or not the same call replaces the password; `--site`, `--show-username`, `list --usernames`, provider logins and `--ask-passphrase` stay on the passphrase path. `status`, `audit` and `why` never needed a passphrase and do not now.
- **Two new tools, `add_login` and `edit_login` (105 tools with `type_secret`).** Both work only while the vault is unlocked (a locked one is a `ToolError` telling a person to run `stealthy login unlock`), share the one write home (`vault_store.add_entry` / `edit_entry`, `vault_edit` for what the fields mean) with the CLI, and return the label, site, hosts and field names, never the password or the username. `edit_login(label, unfreeze=True)` clears a frozen login. The password is registered for masking before anything else touches it, and `tests/test_login_write_tools_never_leak.py` sends a unique marker through a real backend and a real MCP client (success, FastMCP validation failure, our own refusal, a taken label, a refused edit, a missing login, a locked vault) and finds it in no log, debug view, export or audit file; the audit line names the fields, never a value.
- **Docs:** README "First run: from no vault to ten logins, with an agent".

#### Review fixes to the above (F3, F8; independent security review)

Each has a test that failed before its fix (`tests/test_login_hosts_cannot_be_planted.py`, `tests/test_login_refused_write_registers_nothing.py`).

- **Hosts cannot be planted (F3, HIGH).** `edit_login` with a junk new password and `hosts=["evil.example"]` (or a `login_url` on another site) was taken: the rule for a changed host was lifted when the same call replaced the password, and a login with a `login_url` had only that URL's host judged, never `hosts`. A person restoring the real password later, or the stored one never replaced, would then be typed into `evil.example`. Now every host of a login, on add and on edit, with a sign-in page or without, must be the site, a subdomain of it, or a host a person already recorded; an edit can narrow or choose among the hosts already allowed but never add one, and a new password lifts nothing. The sentence a refusal returns says a person adds such a host with `stealthy login add` or `stealthy login edit ... --ask-passphrase` at a terminal. The add and edit answers, `list_logins`, `stealthy login list` and the CLI's add and edit output now show each login's hosts and the sign-in page's host. Checked and not holes: `site` (not editable by a tool), `home_url` (forced to the site), a provider login's `via` (a provider login takes no hosts, sign-in page or password, and `via` must name a password login).
- **Second review (F8, F3 remainders).** `add_login`, `edit_login` and the add and edit routes also refuse a password that is a word the server's own answers are made of (`instance_id`, `success`, `error`, ...): masking it would blank those answers for everyone, so it is refused with a sentence that does not repeat it (one function, `vault_store.password_problem`, marked for the shared helper). A sign-in host that is a subdomain of the site other than `www` is still taken (a site's own `accounts.` host is one), and is now pointed out: the add and edit answers and `list_logins` carry `subdomains` and a `note` to check it on a site whose users get their own subdomains (`attacker.medium.com`). The README says so.
- **A refused write leaves nothing masked (F8, MEDIUM).** `add_login` and `edit_login` registered the password for masking before the lock and validity checks, so a refused call (a locked vault, a taken label) left any four-character string a caller sent as a "password" blanked out of every later answer for as long as the backend lived. The password is now registered only for the length of the call (`secret_registry.scoped`, a new helper; `register` is unchanged) and kept only when the vault wrote it. A password under 4 or over 1024 characters is refused with a sentence that never carries it, on the tools and on `/_stealth/vault/add` and `/edit`.

### The captcha clicker clicks a site's own "I'm not a robot" checkbox, and says whether a click passed

- **Defect.** Porkbun's login page has a home-made widget, "Pork Captcha": a plain in-page `role="checkbox"` (no iframe, no provider). The clicker only found Turnstile, reCAPTCHA v2 and hCaptcha as provider iframes, so `get_captcha_status` said `active` with `clicks: []` and the widget sat there; one trusted click on its box passes it (`aria-checked="true"`, "Verified", token filled, within 6 s).
- **Added: the `checkbox` type** (`embedded/captcha_checkbox.py`; no second loop: its boxes are `CaptchaHit`s of the clicker's one scan, due-timer, hit test and press). A native `<input type=checkbox>` or `role="checkbox"` with `aria-checked` true/false, visible (8-400 x 8-120 px, not `display: none`, `visibility: hidden` or transparent) and enabled, whose accessible name (`aria-label`, `aria-labelledby`, its `<label>`, `title`, or the small text beside a bare box) matches `HUMAN_PHRASES` (whole words; straight and curly apostrophes; English, French, Spanish, German), in the page or a same-origin frame. First click once the box has been seen 0.5 s, retry after 6 s, at most 5 clicks, never on a box that reads checked. It does not know Porkbun. "Remember me", "I agree to the terms", a newsletter box, a hidden, zero-size, transparent, disabled, off-page, page-sized or already-checked box, and a box in a cross-origin frame (all a provider's frame is) are never clicked.
- **Added: `state` on every click record** of `get_captcha_status`: `pending` (not read yet), `solved` (the box reads checked; for a provider, its response token appeared), `unsolved` (still unchecked 6 s after the click, when it is clicked again), `unknown` (a provider's click until its token is read, or a box that left the page after the click). Logged as an outcome line in the backend log. A click record of a page box also carries `label`. `supported_types` gains `checkbox` and `rule`.
- **Added: `~/.stealth-mcp/captcha-rules.json`** (`embedded/captcha_rules.py`), for a widget the detector misses: a JSON list of `{"host": "example.com", "selector": "css", "note": "..."}`. On a page whose host is that host or a subdomain, the first visible element the selector matches is clicked by the same path (type `rule`); solved = it is gone, disabled or checked. A missing file is normal; an unusable file or entry is one warning naming the problem, then ignored; read again when it changes; the product never writes it.
- **Cost.** A scan of a tab now sends two more commands (`Page.createIsolatedWorld` and one `Runtime.evaluate`, in the package's isolated world of the main frame): an idle tab costs them once per safety poll, not per sweep. A page box on a tab Chrome says nothing about is found by that poll (up to 3 s).
- **Pinned** by `tests/test_captcha_checkbox_integration.py` (real Chrome: the Pork-shaped page passes only for a trusted click and is clicked once and judged `solved`; a same-origin frame is clicked, a cross-origin one never; ordinary and unusable boxes never; a native checkbox labelled "I am human"; a rules-file entry for the page's host and not for another) and `tests/test_captcha_checkbox.py` (phrases, the file, the clicker's states). Before the change the Pork-shaped node failed with "never verified: []".

#### Review fixes to the above (F5, F6; independent security review)

Each has a test that failed before its fix (`tests/test_captcha_checkbox.py`, `tests/test_captcha_checkbox_integration.py`, `tests/test_captcha_rules_file_is_not_writable_by_tools.py`). The clicker is on by default in every browser, so a page must not be able to dress something up as a human check.

- **The press must land on the box, not on what a page put there (F5, MEDIUM-HIGH).** The point check accepted any element that was a descendant of the box and descended any same-origin iframe, so a `role="checkbox"` labelled "I'm not a robot" over a victim's frame, link or submit button got a trusted click. Now the element at the click point must be the box itself or something inside it that does nothing on its own (an svg, span or img) in the box's own document; a frame, object, embed, link, button, form control, label or an element with an interactive role at the point refuses. A box that contains a frame, object, embed, link or button, sits inside a link, a button or a `<label>` that presses another control (a label wrapping a submit) is never a candidate. A rule of the user's own (`captcha-rules.json`) keeps its element as the target.
- **The phrase must BE the name, not appear in it (F6, MEDIUM).** "Require human verification for new members", `Show the "I'm not a robot" checkbox on my login form` and "I confirm I am human and agree to the terms and marketing emails" were clicked: a name counted if it contained a phrase anywhere. Now the accessible name (and the nearby-text name) is at most 60 characters, has at most two words before the phrase, and holds no word of a deny list (agree, accept, terms, marketing, newsletter, subscribe, require, enable, show, allow, settings, members, privacy, policy and their French, Spanish and German equivalents). Porkbun's "I'm not a robot - Click to verify you are human" still passes.
- **Second review, F5 and F6 remainders.** A frame or button in a shadow root (closed or open) was invisible to the page script (`querySelector` and `elementFromPoint` do not see into one), so a trusted click could land in a victim's frame. Now, for a box found in the page, `lands_on` also asks Chrome through the DevTools DOM (`DOM.describeNode` with `pierce`, `DOM.getNodeForLocation`): the box's whole subtree, every shadow root and frame document included, must hold no frame, object, embed, link, button, select, textarea, summary or submit input, and the node under the point must be in that subtree. It runs again right before the press (after the mouse has moved), so a frame the page adds in between is caught. A name now has to open with a first-person or imperative phrase (the noun phrases "human verification" and its translations are no longer phrases), may be followed only by a short tail of neutral words ("- Click to verify you are human"), and one denied word in ANY of a box's names refuses it (one honest label no longer outvotes a consent in the title). The text beside a box is read only for a box with no name of its own. A box inside a rendered task list or other user content (`.task-list-item`, `[contenteditable]`, `*markdown*`, `.ProseMirror`, `.ql-editor`, `.comment-body`, `.user-content`) is never clicked.
- **No tool writes the rules file.** `~/.stealth-mcp/captcha-rules.json` is written by a person only: `captcha_rules` never writes it, and the three tools that write to a path an agent names (`export_debug_logs`, `export_network_data`, `take_screenshot`) refuse the state directory; pinned for this file, in four spellings, by `tests/test_captcha_rules_file_is_not_writable_by_tools.py`.

#### Review fixes to the above, round 3 (pseudo-elements, the press race, the outcome of a provider's click)

- **A tick drawn by `::before` / `::after` is clickable.** Measured in real Chrome (with and without `includeUserAgentShadowDOM` and `ignorePointerEventsNone`): `DOM.getNodeForLocation` answers the PSEUDO-ELEMENT itself (`::before`, own backend id) for a press on such a tick, and `DOM.describeNode` lists it under `pseudoElements`, not `children`; the check that the node under the point is in the box's subtree never visited them, so every box drawn that way (on the box, on a child `<span>`, on an `appearance: none` `<input type=checkbox>`) was left alone. It now does; a pseudo-element of ANOTHER element laid over the box is still not in the subtree and is still refused. Tests: `tests/test_captcha_checkbox_integration.py` (`pseudo-*` pages; the four failed before the fix, `never clicked: []`) and `tests/test_captcha_checkbox.py::TestPseudoElements`.
- **A frame that comes in between the last check and the press is recorded, and is the last click on that box.** CDP cannot make the check and the press one step. The mouse still moves onto the box BEFORE the last check, so a page that brings a frame in on `mousemove`, `mouseover` or a 0 ms timer after them is seen by it and nothing is pressed (moving after the check would hide those), and right AFTER the press Chrome and the page are asked once more whether a frame or a control is where it went. If so the click's `state` is `"unsafe"` (new; `get_captcha_status`), the box is never found, so never clicked, again until the backend restarts, and a failure to ask (a navigation) is not a finding. This does not prevent that one press: measured with a victim's cross-origin frame swapped in at `pointerdown`, the victim hears no `click` and no `mousedown`, one stray `mouseup`. Tests: `tests/test_captcha_checkbox_integration.py` (`swap-*` pages; `pointerdown`, `mousedown` and `mouseup` failed before, `pending` not `unsafe`) and `tests/test_captcha_checkbox.py::TestAFrameThatComesInAtThePress`.
- **A provider's click gets an outcome too.** A Turnstile, reCAPTCHA or hCaptcha click starts `pending` (it was `unknown`) and becomes `solved` when its response token is filled or its own checkbox reads `aria-checked`, `unsolved` when neither came `RETRY_AFTER` seconds after it (or it was dropped and retried at once) unless a puzzle is on screen, which a person may still solve, and `unknown` when the widget left the page. Turnstile has no checkbox to read, so its only signal is the token. Tests: `tests/test_captcha_checkbox.py::TestTheOutcomeOfAProviderClick`.

### Vault logins: six defects from one night of four failed sign-ins (T-28747)

All four stored logins tried on 2026-12-23 failed, and one was frozen on a rejection that never happened. Each defect below has a test that failed before its fix.

- **A step after the password is not a rejection.** A password-type input on a page reached after the password was submitted (a security-answer page) read as "the login form came back": `rejected`, and the login was frozen. It is now `needs_user` with cause `second_step`, and nothing is frozen, when that page shows NO username field, is another place (host or path, `;params` and a leading `www.` ignored) and shows no new error. The full sign-in form back on any route is still `rejected` and still freezes. Because a password-only page cannot tell a second step from a rejection that moved, a label that ended in `second_step` is held in memory for 15 minutes: another `login` of it answers `needs_user` without loading the page or typing. The hold is cleared by a sign-in and by a backend restart, and writes nothing to the vault. `next` for this cause is `stealthy login why LABEL`, never a command that submits the password again. A path change inside one document is waited on for 8 s before it counts as a step (`login_step.py`).
- **A lone identifier field is the username.** A sign-in page that asks for the username first, in a `type=text` field with no autocomplete hint, had "no form". The only text-like field of a form with a visible submit, whose words name an identifier and not a search, is now the username (`login_identifier.py`). It is refused when the submit control, the form's `action` or the field's words say subscribe, newsletter, sign up, register, forgot, reset or recover, and it is a WEAK username (`username_strong` false in the probe): a walk takes it last, and a `login_url` wait ends on it only once the page has settled, so a footer box drawn before a script-drawn form is not typed into.
- **A create-account link is never the way to a sign-in form.** "CREATE A NEWEGG ACCOUNT" was followed as the sign-in link. A control whose words or target say join or register scores 0 unless its words also say sign in (`login_join.py`); join wording on a link whose path is a sign-in page lowers its score by 40 instead.
- **An email box the page cannot send is not the sign-in form.** With no password field on the page, a `type=email` box counted as the username wherever it was: a newsletter box, or one outside any form. A login whose `login_url` was a home page with such a box typed into it (`no_password_step`), and a page with only a register link and such a box had the box typed into (`tests/test_e2e_login_bed.py`: `newegg_both`, `test_a_register_link_is_never_followed_as_a_sign_in_link`; `tests/test_login_form_identifier_first.py`). Now, with no password field, `type=email` is the username only inside a form that is not a newsletter, sign-up or reset (`login_join`'s words and paths), or when the field says `autocomplete=username` (`login_identifier.py`). The join words also read `Regístrate`, `Crea tu cuenta`, `Créez un compte` and `Erstellen Sie ein Konto` (they did not). `login_home.walk_root` is the one place that says a walk starts from `https://<host>/` (no behaviour change; the login bed's loopback site replaces it with its own root). New bed case `newegg_frame`: a sign-in frame on another host, email step then password step, as the repo's notes record Newegg's.
- **A slow first frame is not typed into at once.** On a password page whose first frame took 1918 ms, the first typed key raised no input. Before the first key, a first frame slower than 250 ms now re-asserts focus emulation and waits for a quick frame, at most 3 more times and 4 s in all (`login_live.py`). The mechanism behind the lost key is not proven; the trace records `frame_ms` and `woke`.
- **A signed-in home page is `already_logged_in`.** A site-only login on a signed-in profile walked the "Hello, ... Account" link to a sign-in page and typed. Before a walk, the page is now read twice: a sign-out link on the login's own hosts (hidden menus included), no usable field, and no sign-in offer visible or hidden, on two agreeing readings, answers `already_logged_in` (`login_session.py`). An unparsable link is not a sign-out, and the read goes through the one retrying page reader.
- **The three device-bound-session flags alone do not refuse a login.** A profile whose only `chrome://flags` experiments are `enable-standard-device-bound-session-credentials`, `...-federated-sessions` and `...-google` was refused as untrusted. Those three, matched exactly with a numeric state, no longer refuse; any other experiment beside them still does (`browser_trust.py`). The backend already turns the same features off by launch switch.
- **Reviewed** once, independently (1 HIGH, 4 MEDIUM, 8 LOW, all fixed in this change: the HIGH was a rejected password escaping the freeze through the first version of the second-step rule).
- **Not covered:** a `type=email` newsletter or reset box still counts as a username, as before this change.

### `stealthy vault add` asks how the login signs in (T-28746)

- **Added.** At a terminal, `vault add` asks "how do you sign in to SITE?": password, Google, Microsoft or LinkedIn (`--with` answers it in a script). A provider answer picks that provider's account from the vault, or adds it on the spot (email and password, typed twice), and stores a "sign in with" login through it; before, only `--via LABEL` could. A new provider account is allowed on the provider's own sign-in hosts (`accounts.google.com`, `login.microsoftonline.com`, `login.live.com`), and an existing one that lacks them is used unchanged with a warning that prints the `stealthy login edit LABEL --host ...` command. `--with password --via LABEL` is refused; so is an answer cut off by end of input (`cli_login_method.py`).
- **Changed for scripts:** none. The question is not asked without a terminal or when `--via`, `--user`, `--login-url`, `--password-stdin` or `--with` is given.

### The short `stealthy` verbs no longer import the Sentry SDK at start

- **Changed.** `cli.main` called `sentry_init()` before every verb, and the SDK's integration imports were about 2 s of a 2.5 s `stealthy login list`. It now calls `sentry_init(lazy=True)` (the same function, the same opt-out `STEALTH_MCP_NO_ERROR_REPORTING`, the same options and `before_send` scrubbing), which only arms an unhandled-exception hook and an ERROR log handler; the first of either runs the real init and reports. A real `sentry_init()` (the backend's, the proxy's, both unchanged) takes the lazy triggers down first. Measured with reporting on, three runs each, lazy against the old eager start: `login status` 0.97, 1.14, 1.62 s against 3.90, 2.37, 2.25 s; `login init` 1.17, 0.75, 1.32 s against 3.79, 2.54, 2.30 s; `login list --help` 1.15, 1.12, 0.96 s against 2.62, 2.12, 2.54 s. `tests/test_cli_sentry_lazy.py` pins that `sentry_sdk` is not in `sys.modules` after those verbs, and that an unhandled exception and an ERROR record are still sent. Two things the lazy mode first got wrong, both fixed: a lifecycle event (`capture_lifecycle`, from `cli_call` and the eviction events) answered `True` and sent nothing while armed, so it now runs the real init and is sent; and the armed root handler took `logging.lastResort` away, so a CLI WARNING with no other handler ("a vault audit line could not be written") never reached stderr, so the handler now forwards such records to `lastResort` itself (and only when no other handler is on the record's path, so nothing prints twice).

### `stealthy login ...` with stdin on the null device no longer waits for a terminal

- **Defect.** On Windows `sys.stdin.isatty()` is True for `NUL` (a character device), so a command run with `stdin=subprocess.DEVNULL`, which is what an agent's subprocess tool commonly gives, believed a person was there: `login init`, `unlock`, `add` and the rest waited for ever on the console (measured: all of them ran to a 60 s limit). On POSIX `/dev/null` was never a terminal.
- **Fixed.** One function, `secret_prompt.has_terminal()`, answers "is there a terminal a person can type at": stdin is a terminal and, on Windows, a real console (`GetConsoleMode` on its handle succeeds). All ten `sys.stdin.isatty()` calls of the login commands (`cli_login`, `cli_login_edit`, `cli_login_method`, `cli_login_site`) and `read_secret` use it. `tests/test_login_devnull_stdin.py` runs six verbs against a locked vault, and `add --password-stdin` and `list` against an unlocked one, with `stdin=DEVNULL` and a hard timeout. Output streams (`cli_call.wants_json`, `cli_style.enabled`) ask a different question and are unchanged.

### Dependencies and CI

- **docutils 0.22.4 -> 0.23.2** (a locked transitive dependency through `fastmcp` -> `cyclopts` -> `rich-rst`), for CVE-2026-144963 and CVE-2026-144966 (fixed in 0.23.1). The lock changes that one package only.
- **pillow 13.0.0 stays**, with CVE-2026-137940 ignored in the security audit: no fixed release existed on 2026-12-23, and the flaw is in `ImageMath` integer divide and modulo, which this package never imports (`PIL.Image` only, for screenshot compression). The ignore is to be dropped when a fixed pillow ships.
- **CPython 3.14.11 fixed the Proactor teardown itself** (`_call_connection_lost` now guards `shutdown` with `except ConnectionError`). `proactor_teardown` already leaves a body it does not know unpatched and logs one WARNING at start; the test that expected every 3.14 to match the 3.13 reference now expects that refusal on a fixed body. On Windows with Python 3.14.11 or later the patch is therefore not installed and the WARNING is logged; not measured on such a machine.

## 2.1.80

### Two callers opening one fresh browser connection at once no longer freeze the backend (T-26669)

- **Defect.** nodriver's `Connection.aopen` checks for a socket, awaits the websocket connect, then stores the socket and starts its listener, with nothing ordering two callers. Two first sends on one new tab (a tool call and the captcha watcher meeting the same tab, for one) each opened a socket; when both connects finished in the same loop turn, both listeners read the same socket. The second `recv` raises `ConcurrencyError` without yielding, nodriver logs it and loops, and the event loop never runs again, so every browser of that backend stops answering. Seen twice in CI on 2026-12-10 (a Linux captcha test and a macOS `new_tab`, each a frozen test and about a million `cannot call recv while another coroutine is already running recv` lines); the always-on captcha watcher of this release makes a second early sender on every new tab.
- **Changed.** `connection_open.install()` (called where the other launch defaults are set, `browser_connect.install` and `cdp_attach.config_for`) runs `aopen` under a per-connection lock: the second caller waits, then finds the socket open. Only the open is ordered; sends are untouched.
- **Measured.** Two concurrent `aopen` calls on one connection, fake socket: before, 2 sockets and both listeners on the kept one; after, 1 socket and 1 listener. Not measured: how often the two callers meet on a real browser (40 `new_tab` calls with the watcher on met 0 times on Windows headless).
- **Pinned** in `tests/test_connection_open.py` (two callers, a failed connect, a cancelled waiter, a reopen after close, idempotent install).

### A gate cell's identity record says which Python and which Chrome ran, not which were asked for (CI only)

- **Defect** (Codex review). `tools/runner_identity.py --python X` wrote `X` as the cell's Python. `uv python install X` makes X available without selecting it for the project, so a cell could run pytest on another interpreter while its record, and the ledger that compares it with the declared cell, said X. And `tools/resolve_chrome.py` took the Windows Chrome version from the `Application/<version>` directories sorted as text, so `140.0.9.0` beat `140.0.10.0` whenever an update left both.
- **Changed.** `runner_identity` records the RUNNING interpreter (major.minor when a version is declared, the form the ledger compares exactly; the full version otherwise) and fails the cell when it is not the declared one. It runs under `uv run`, as pytest does in the same cell. `resolve_chrome` picks the highest version directory by number, and ignores names that are not all-number versions.
- **CI-only proof:** if a cell today runs pytest on a Python other than its label, that cell now goes red, which is the defect showing, not a new one.
- **Pinned** in `tests/test_identity_evidence.py`.

### The pre-push hook stops a stalled test at 600 s, as CI does (contributors only)

- **Defect.** `.husky/pre-push` ran plain `pytest -m "not integration"`, while the gate's unit cells pass `--timeout=600 -o faulthandler_timeout=630`. A test that stalls mid-run (the 21-minute pre-push hang `tests/conftest.py` records for `sse_starlette`'s sticky shutdown flag) held the push with no test named.
- **Changed.** The hook runs the unit suite with the unit cell's two bounds, and its setup hint says `uv sync --extra test --extra dev`, since `--timeout` is pytest-timeout's, from the `test` extra. `CONTRIBUTING.md` shows the same command. (The release-contract drift check is already in this lane: `tests/test_release_contract.py` runs it, with a diff. Codex review.)
- **Pinned** in `tests/test_release_workflows.py::test_the_pre_push_lane_is_bounded_like_the_unit_cell`, which reads the hook and the `unit-tests` job, so the two cannot drift apart again.

### Every browser is watched for a captcha from the moment it is usable, and an idle tab costs next to nothing (T-26615)

- **Defect.** The captcha monitor was started only by `enable_captcha_auto_click`. Nothing on a spawn or a re-attach started it, so after `spawn_browser` and `navigate` to a Turnstile page `get_captcha_status` said `active: false` and nothing was clicked, and a widget that showed up 30 seconds in was never seen. Detection and the click were fine; nothing started the watcher.
- **Changed.** A spawn (unnamed clone, named session, `default`, `fleet`) and a re-attach (the startup pass and a held profile) start the watcher where `BrowserManager` registers the instance (`captcha_autostart.autostart`, called from `spawn_browser` and `browser_reattach._attach_one`, the only two writers of `_instances`). `no_captcha_auto_click` (`STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK`, documented in `.env.example` and the README table) opts out, and `--disable-captcha` / `--minimal` start none. `disable_captcha_auto_click` stops it and it stays off for a named session's profile (`user_data_dir`, kept in memory, only where `browser_pid_registry.on_persistent_profile` says the directory outlives its browser; a disposable clone is off for that browser alone, because the next unnamed `spawn_browser()` can reuse the clone's directory and must be watched) until `enable_captcha_auto_click`, which also sets the interval: a health relaunch (`close_instance`, then `spawn_browser` under the same id and profile) does not switch it back on, and neither does closing the browser and spawning that profile again; a backend restart does (the browser is re-attached and watched again, because nothing persists the choice); `get_captcha_status` says `active: true` on a fresh spawn. The tool docstrings, README and NAVMAP no longer say it must be enabled; the served tool surface golden changed for those three descriptions only. Because the watcher now lives as long as the browser, it no longer scans every tab every 0.25 s: a tab that shows no widget is left alone until Chrome says a provider frame arrived (`Page.frameNavigated` on the tab, `Target.targetCreated` / `targetInfoChanged` on the browser), a tab it has not met shows up (a local list, `COLD_TICK` 0.5 s), or the safety poll comes round (`IDLE_POLL` 3 s). Events are only hints: the scan decides, so a wrong or missed event costs a scan or at most one poll. A tab that shows an unsolved widget is scanned every sweep as before, so the click timings in `captcha_clicker`'s docstring are unchanged. `Target.getTargets` (browser-wide) is sent once per sweep, not once per tab, and a tab whose answer stalls does not hold the others up. Nothing that wakes a tab or changes its throttling is sent: `Page.enable` once per tab, then `Page.getFrameTree` and `Target.getTargets`. The vault's sealed login tab is still never watched. The watcher looks an instance up with `get_instance(id, probe=False)` (a look: the default call probes the process and discards the instance on a miss, and a re-attached browser's unreadable pid counts as one), is stopped in `BrowserManager.close_instance`'s claim phase before any CDP close, and `autostart` is best effort (a failed start is logged, never fails the spawn).
- **Measured** (headless Chrome 158, Windows, an idle `about:blank` tab). Before: 462 CDP sends per idle tab per minute (`Page.getFrameTree` + `Target.getTargets` every sweep, each tab sending both), 4.5-7.4 ms per scan. After: 40 per minute with one tab, 26.7 per tab per minute with three (one frame tree per tab and one target list per 3 s poll). A widget inserted into a tab that had been quiet for 4 s, with the safety poll switched off so only the events could find it, was clicked 264 ms (Turnstile) and 298 ms (hCaptcha) after its checkbox was ready; one in a tab opened later, 554 ms (hCaptcha); the load-time nodes of `tests/test_captcha_integration.py`, now with no enable call, 262 / 260 / 346 ms (Turnstile / reCAPTCHA / hCaptcha) against their 1 s budget. Worst case to notice a widget in a quiet tab: milliseconds when Chrome sends the event (the normal case, then the provider's own first-click age), at most `IDLE_POLL` (3 s) when it does not; a tab opened later is met within `COLD_TICK` (0.5 s).
- **Parked, not hot.** A tab was hot (scanned every sweep) while any widget on it was unsolved with attempts left or any frame unmeasured, so three shapes that are never clicked cost a sweep for the page's life: an off-screen widget, a solved widget scrolled out of view (`_solved` was asked only on screen) and a frame with no box model (`display: none` or zero size: an invisible or interaction-only Turnstile). Now only a puzzle or an on-screen unsolved widget with attempts left keeps the sweep; one that cannot be clicked yet keeps it for its first `PARK_AFTER` (3 s: a widget that has just appeared is laid out within a second or two, and real Turnstile's iframe is seen before its checkbox is on screen, so parking at once failed the 1 s load-time click budget at 1047 ms), then is parked and looked at again every `PARK_POLL` (1 s: scrolling raises no CDP event, so nothing but a poll can say a widget came into view), `_solved` is asked whatever `on_screen` says, and a scan that failed (a tab mid-navigation) is retried after `PARK_POLL`, three times at most, instead of waiting for the 3 s poll. The grace is the NEWEST waiting widget's (`TabWatch.waiting`, per frame id), not the tab's: a tab that had parked an off-screen widget parked the next one at once. A widget covered by something that never goes (`aim` answers None) or that the page keeps moving from under the cursor (`PageMoved` `MAX_MOVES` = 3 times in a row holds it for `PARK_POLL`; a press that lands resets the count) is parked like an off-screen one; a page that scrolls without stopping cost about 2000 sends and 240 page-visible mouse moves a minute and now costs about 640 and 45 (one try a `PARK_POLL`, no attempt counted). A parked tab's look is a `Known` look (`Page.getLayoutMetrics` and a frame owner and box per frame, no frame tree, no target list, no `SOLVED_JS` run in the page's main world); a widget that comes into view makes it a full scan on the spot, and the 3 s poll is the full scan that asks whether a parked widget got solved. A tab with a blocked widget is looked at by full scans, since it needs the aim. Measured on the test double at the shipped constants, CDP sends per minute after the first 6 s (grace over; old = 9ebd8b87): off-screen unsolved 1410 before this series, 480 then, 285 now; solved and scrolled away 1410, 168, 168; frame with no box 1410, 360, 243; zero-size frame with a box 1410, 480, 285; covered by a banner ~2080, ~2080, 540; page that moves every click ~2770, ~2770, 636; no widget 54, 42, 42. `SOLVED_JS` in the page's main world: 60 a minute on an off-screen widget, now 21 (the poll). The floor is the poll's full scan (about 160 a minute); a lighter poll for a parked tab would need an owner-node cache and was not done. A real invisible Turnstile (Cloudflare's test key `1x00000000000000000000BB`, headless Chrome 158) renders a measurable, on-screen, already-solved iframe, so it was cold before and after (24 sends per 10 s); the display:none shape could not be produced with the test keys. A click now re-runs the hit test (`DOM.getNodeForLocation`, with the page's CURRENT scroll) once the mouse has moved and presses nothing, counting no attempt, when a scroll or layout shift in the 50 ms before the press moved the widget from under the point.
- **Not covered.** A widget that expires and unchecks in the same frame, a same-document URL change and a detached tab raise no event this watcher listens for: the 3 s poll finds them (a widget that is already in view and unsolved is hot anyway). A tab a person opens by hand in a headed window has no opener, so it is not in `browser.tabs` until something refreshes the tab list (`list_tabs`, `switch_tab`, `new_tab`): it is watched from then on, not from the moment it opens; a tab `new_tab` opens is watched within `COLD_TICK`. A page `alert()` blocks the tab's CDP answers exactly as it does without the watcher (measured, headless Chrome, a `new_tab` tab: `Runtime.evaluate` timed out behind an `alert` with the watcher on and off alike, and a `beforeunload` navigation and a popup's `alert` answered the same both ways), so `Page.enable` on a tab that never had it is not what blocks. A browser that crashed is now ended by tool calls or `browser_health`, not by the watcher (it looks without probing): until then its hot tabs fail each sweep and are retried at `PARK_POLL`. A widget nested inside another cross-origin iframe is still not clicked (only direct children of the top document are: a box model inside a frame is in that frame's coordinates, and translating it through the chain is not a small change); an event for one only costs a scan that finds nothing. `tests/test_e2e_background_tab_frames.py` is flaky on a loaded Windows machine with the watcher on and off alike (undriven tab 17-37 frames against its 15 bar in some runs of either); an in-process A/B in one browser showed the same median frame rate (6 per 2 s on a fresh background tab, 2 per 2 s on an old one) with the watcher on and off. Linux and macOS were not measured. `Page.enable` stays on a tab for as long as the watcher does. The setting is read when a browser becomes usable, so changing it affects browsers spawned after it.
- **Pinned** in `tests/test_captcha_autowatch.py` (a spawn, a startup re-attach and a held-profile re-attach through the real paths with `tests/fakes.py`; the opt-out, a disabled section, disable stays off across a relaunch, `close_instance` stops the watcher before the browser, a liveness miss during a sweep discards nothing), `tests/test_captcha_idle_watch.py` (the idle cost, a late widget by frame event, by browser target event, by the safety poll and as a new tab, the shared target list, the three parked shapes, a failed scan retried, no listener left by a cancelled arming), `tests/test_captcha_clicker.py` (a click that the page moved from under is not pressed), and with real Chrome in `tests/test_e2e_captcha_autowatch.py` (a late widget clicked with no enable call, a tab opened later, the idle cost) and `tests/test_captcha_integration.py` (now without an enable call). Each fails when the behaviour it pins is removed.

### The release gate runs each `transport` test once per cell, not twice (CI only)

- **Defect.** Every `transport`-marked test is also `integration`-marked, so the `integration` job's `-m integration` ran all of them on Linux and Windows after the `transport` job had already run them there. On run 48388043321 (`15fdc476`) that was 618 s of the Windows integration cell's 57 minutes, a cell whose cap is 60, and each duplicate was a second chance for one flake to send the whole 33-job gate round again.
- **Changed.** `integration` runs `-m "integration and not transport"` on every OS (it already did on macOS, F-773); the `transport` job is the one place those tests run, and it now carries the same `-o faulthandler_timeout=330` as the integration cell so a hang there still prints every thread.
- **Not changed.** No cell, record, MQ id or tool claim moves: the `transport` job runs on every cell where the integration job ran these tests (Linux on a PR; Linux and Windows in the full tier, which a release-cutting PR also gets), and tool claims already cite only `transport/*` cells.
- **Also `stealth` and `online`** (Codex review). `tests/test_stealth.py` marks its whole module `integration`, so the integration job also ran every offline stealth probe the `offline-stealth` job runs, on every cell, and selected its `online` live-detector test, which `pyproject.toml`'s marker says is "excluded from every default run and the release gate". The integration lane is now `-m "integration and not transport and not stealth and not online"`; `offline-stealth` runs on every cell integration runs on, and the canary keeps the live test.
- **Pinned** in `tests/test_release_workflows.py::test_a_transport_node_runs_in_one_job_per_cell` and `::test_the_integration_lane_runs_no_stealth_and_no_live_test`; `tests/test_hang_stack_watchdog.py` now counts four commands with a C-level dump.

### `execute_cdp_command` and `call_javascript_function` accept an explicit null for their optional `params` / `args`

- **Defect.** `params` was annotated `dict[str, Any] = None` and `args` `list[Any] = None`. FastMCP published the `null` default in each tool's input schema, but the annotation allowed no null, so a client that sends the schema's own default for an argument it did not set (the MCP Inspector sends `null` for every untouched field) was refused with "Input should be a valid dictionary" / "a valid list" before the tool ran. Leaving the argument out worked; an explicit `null` did not. Found in review: `spawn_browser`'s `browser_args`, `block_resources` and `extra_headers` have the same defect and are fixed on their own branch (PR #484); these are the other two in the tool surface.
- **Changed.** Both are annotated `| None`. The input schema of each now reads `anyOf` the type or `null`, default `null` (`tests/goldens/tool_surface.json`: those two properties moved and nothing else). The bodies already treated `None` as empty (`params or {}`, `args or []`).
- **Pinned** in `tests/test_cdp_functions_null_arguments.py` (no browser: the body is stopped at `_require_tab`): the schema allows `null`, a call with `null` reaches the body as an omitted one does (both fail without the change), and a value of the wrong type is still refused.

### Two vault-mode guard tests no longer wait on the profile-directory walk of `%TEMP%` (test-only)

- **Symptom.** In the full pre-push unit lanes on a heavily loaded Windows PC, `tests/test_debug_port_guard.py::test_a_vault_made_after_the_browser_pins_it_within_one_pass` failed with `never pinned` in 2 of 3 failed lanes, and `::test_a_file_page_already_open_when_the_vault_appears_is_blanked` failed with `Page.navigate never arrived: [...]` in the third. Both start the guard with no vault, then create the vault and wait for the keep loop's next pass. Run alone they passed.
- **Cause (no product defect in the keep loop).** The first pass that sees the vault runs `vault_mode.download_pin`, which runs `path_confinement.refuse_write_path` on the downloads folder, uncached until a pin is made (`_pin_cache`). Its `_profile_rule` globs four `Profile */...` patterns in every ancestor of that folder. The tests' folder is under `%TEMP%` (`tmp_path`), and on this PC that one directory is almost all of the call (measured in separate runs: `refuse_write_path` 1699, 1289, 1283, 1323 ms in one process; the `Profile */...` globs 1466.6 ms in `%TEMP%`, 12.9 ms in the home folder, 1.1 ms or less in every other ancestor). The tests' wait is 200 sleeps of 10 ms (about 3.1 s on Windows' 15.6 ms timer), so a machine about 3 times slower ran out of wait before the first pin was sent, with no `Browser.setDownloadBehavior` and no second `Target.getTargets` on the wire. The failing run's command list is the same as the one a slowed walk gives below.
- **Reproduced** by wrapping `_profile_rule` in a plugin (outside the tree) that sleeps 4 s first: both tests fail with the two messages above, the second with the identical command list `['Target.setDiscoverTargets', 'Target.setAutoAttach', 'Target.getTargets', 'Target.attachToTarget', 'Fetch.enable', 'Target.setAutoAttach']`.
- **Changed.** `tests/test_debug_port_guard.py` has a `no_profile_walk` fixture that stubs `path_confinement._profile_rule` to `None`; the two tests and `mode_on` use it. What the walk decides stays pinned in `tests/test_tool_written_files_are_not_code.py`. With the same 4 s sleep plugin both tests pass; `tests/test_debug_port_guard.py` is 303 passed.
- **Not changed.** `refuse_write_path` is unchanged: every tool that writes a path pays the same ancestor walk on each call (about 1.3 s with a path under this PC's `%TEMP%`).

### A browser that answers its websocket upgrade late is asked again, instead of being left without the Google rotation guard (T-26229)

- **Defect.** `google_rotation_guard.RotationGuard.start` opened the guard's browser-level websocket once, with a 5 s timeout, and `arm` turned any failure into one warning and a clone with no guard. On a CI Windows runner starting six Chromes at once on four vCPUs, one clone got `could not guard the clone against Google cookie rotation: TimeoutError('timed out during opening handshake')` and the fleet test failed on that warning. A clone without the guard may rotate Google's `__Secure-1PSIDTS` cookies, which can end the signed-in session every clone was copied from.
- **Changed.** At spawn, `RotationGuard.start` asks for the websocket up to `OPEN_ATTEMPTS` (3) times, each with the same 5 s `_OPEN_TIMEOUT_SECONDS`, and only a timeout is asked again. A refused connection or a bad status is an answer and is raised on the first attempt, as before. `arm` still never raises and still logs the one warning, now after the third timeout. The most this adds to a spawn is 10 s, only when the first two attempts time out, inside the 60 s post-launch phase budget. Each retry (at info level) and the final warning now say how long the attempt waited: about 5.0 s is a browser that answered late, well over 5 s is a loop that was held while the timer ran.
- **Not changed: the re-attach path.** `fleet_session.rearm_rotation_guard`, which re-arms a re-attached named session whose jar came from a live hand-off, still makes ONE attempt (`arm(..., attempts=1)`). It runs inside `browser_reattach.ATTACH_BUDGET_SECONDS` (15 s, shared with the attach itself); three attempts and the settle wait can take 20 s, and a timeout of that budget makes the startup pass reap a live persistent-session Chrome as an orphan, or makes the held-profile path refuse the spawn. A late handshake there still leaves that session unguarded with the one warning, as it always did.
- **Not established.** The CI log cannot say whether Chrome answered the upgrade late (its UI thread serves it, the busiest thread of a cold start) or this process's own loop was held for more than 5 s, which also fires the timeout with the answer already on the socket. A sweep of CI logs found the same guard warning in 9 integration logs since 2026-10-16 (7 macOS, 2 Windows). In the 2026-10-25 Windows fleet run it came with `devtools_port.confirm_ours: the browser took 15.2 s to say which process it is (floor 10 s)` and the fleet's six spawns took 54.5 s (1 lead + 5 in 4 lanes on 4 cpus): there Chrome itself was slow to answer its DevTools endpoint, which fits a late answer (it does not exclude a held loop). The 2026-12-08 run, the one this entry was written for, has no such companion line. No synchronous work of that length was found on the spawn path, so nothing was moved off the loop. On macOS the same handshake timeout also failed nodriver's own connection (`Failed to spawn browser: timed out during opening handshake`) in the same tests; that is not addressed here. One candidate was checked: `process_cleanup.track_browser_process` writes the shared pid record on the loop thread, and `browser_pid_registry._hold_lock` sleeps in 10 ms steps for up to 5 s when another handle holds the record's lock. That needs a holder that keeps the lock for seconds, and the in-process holders found are worker threads whose writes take milliseconds; a full 5 s wait would also have logged `Failed to update PID file`, which the failing run did not. It is possible but unlikely, and it would hold other spawns' handshakes, not its own.
- **Pinned** in `tests/test_google_rotation_guard.py::TestAHandshakeThatAnswersLate` (a scripted browser and a short open timeout, no Chrome): a first upgrade answered after the timeout, a loop held past the timeout right after the connect began (which produces the exact `timed out during opening handshake` warning without the change), the attempts bounded at `OPEN_ATTEMPTS` with one warning, a caller asking for one attempt making one, and a refused connection tried once. The re-attach path is pinned in `tests/test_browser_reattach.py::TestAnAdoptedInstanceTellsTheTruth::test_a_late_websocket_upgrade_does_not_cost_the_adoption`: with the budgets scaled down, a re-armed session whose upgrade is answered late is adopted (it fails with the spawn's retry in the re-arm).

## 2.1.79

### `spawn_browser` no longer fails in a container with a current Chrome: the launch stops adding `--single-process`

- **Defect.** Inside Docker (or Kubernetes, or as root) the backend added `--single-process` to Chrome's command line, from the container set in `platform_utils.get_required_sandbox_args()`. With Chromium 156 (Playwright image `v1.64.1-noble`, root, no wrapper, the PyPI 2.1.77 package) Chrome logs "Cannot use V8 Proxy resolver in single process mode" and dies with a SIGSEGV once the client is attached: `spawn_browser` answered "Failed to connect to browser" three times and gave up, and in another run it returned and Chrome's log showed the same SIGSEGV shortly after. Every container user with a current Chrome hit it.
- **Cause.** The flag was part of the container set from the first vendored copy of the file (`73749a21`), with no reason recorded in the code, a test or any doc. Nothing in a container needs it: `--no-sandbox` and `--disable-setuid-sandbox`, which stay, are what let Chrome start as root without user namespaces.
- **Changed.** `get_required_sandbox_args()` no longer returns `--single-process`. A caller-supplied `--single-process` is still stripped by `filter_stealth_args`, as before.
- **Measured** on the same image after the change, source tree installed, no wrapper: `spawn_browser` returns, `navigate` to `https://example.com` answers "Example Domain", and `take_screenshot` returns an image.
- **Not covered.** The crash was measured on Chromium 156 only; a bare launch with the flag also started on 139 and 149, so it is not known where it began to fail through the backend. Sandboxes that forbid `clone` altogether (gVisor, some serverless runtimes) were not tried, so whether one of those still wants single-process mode is not known.
- **Pinned** in `tests/test_platform_utils.py` (`TestRequiredSandboxArgs`: a container asks for no `--single-process`, and a caller's is still stripped); each pin fails without the change.

### `spawn_browser` accepts an explicit `null` for `browser_args`, `block_resources` and `extra_headers`

- **Defect.** The three arguments were annotated `list[str] = None` and `dict[str, str] = None`, so the published input schema said `"default": null` while the type allowed no null. A client that sent the schema's own default for an argument it had not set (the MCP Inspector sends `null` for every untouched field) was refused with "Input should be a valid list" / "valid dictionary". Leaving the arguments out worked; sending `null` did not.
- **Changed.** The annotations are `list[str] | None` and `dict[str, str] | None`, as `proxy`, `session` and the other optional arguments already were. `null` means "use the default", the same as leaving the argument out. A value of the wrong type is still refused. The published schema for the three now lists `null`, and `tests/goldens/tool_surface.json` was regenerated for that and for the docstring's `Optional[...]` (nothing else changed in it).
- **Pinned** in `tests/test_spawn_browser_null_arguments.py` (the schema allows null; a call with the three set to `null`, to one of them, or to values reaches the tool body just as an omitted call does; a wrong type is still refused); the schema pin and the four null cases fail without the change, the rest pin what must not move.

## 2.1.78

2.1.78 reached PyPI late (2026-12-10 00:47 UTC): its first two publish attempts failed the release gate (attempt 2: the macOS/ARM64 wheel install-smoke cell sat queued for 16 minutes without a runner and was cancelled, and the aggregate failed closed with every other cell green), and attempt 3 of the same run published it. It does not contain the changes below, which first ship in 2.1.79.

### A login tab the seal kept is dropped when Chrome closes it, instead of staying sealed until the backend restarts (T-25399)

- **Defect.** A tab the backend could not close (a login cancelled while its tab was being armed, whose stray Chrome had not closed after three tries; a login's tab that stayed open; a popup whose close failed) is kept sealed in `login_seal._unclosed`. The only remover was a popup's own close check, so such an entry outlived its tab: `any_sealing()` stayed true, every tool call paid `bind_partial` and `refuse_if_sealed`, and a tab Chrome never closed stayed hidden for the life of the backend.
- **Changed.** The guard's `targetDestroyed` handler calls `login_seal.release(target)` (the one remover; it now also drops the target's internal and WebUI marks). `process_cleanup.finalize_browser_process` calls the new `login_seal.release_instance(instance)` once `process_cleanup.browser_gone` says no process of that browser is left (no record, or no live pid and no browser on its profile). It is called by `close_instance` and by the dead-instance discard, after the kill. An instance id leaving the backend does not release anything while Chrome still runs: a kill that timed out, or a pid `browser_is_alive` could not read, leaves the profile re-attachable under the recorded id with the login's tab still open, and the seal stays. A login still running when its browser ended cannot re-add a tab it sealed (`login_seal._gone`, one `_keep_locked`, dropped when no login is in flight), and `seal_popup` now says whether it kept the popup. `login_flow._close_tab` answers "closed" at once for a browser this backend closed (`mark_closed`), and only for that. The "stays hidden" note now says until Chrome closes it or the browser is closed. The guard's own end-of-browser cleanup of internal and WebUI marks (`_Guard.run`) is unchanged: it also runs when this backend only marked the browser closed, before Chrome exits, so it must not drop kept tabs.
- **Not covered.** A browser wrongly judged dead and discarded (a pid `browser_is_alive` could not read) keeps its kept tab sealed until Chrome reports that tab destroyed; if that event is missed it stays until a backend restart (it fails closed). A stray tab found while a login was opening its tab is not sealed by id, so a report of it after its browser ended is kept; a browser that ended cannot be probed for strays, so this needs a probe that succeeds on a dead browser.
- **Pinned** in `tests/test_login_seal_release.py` (no browser; each pin fails without the change) and, with real Chrome, in `tests/test_login_flow.py::test_a_tab_kept_after_a_cancelled_arming_is_released_when_chrome_closes_it`.

### The SOCKS5 proxy path no longer waits forever on a silent upstream, and no longer sends a request to one that refuses us (T-24790)

When a browser was launched through an authenticated SOCKS5 proxy, the local forwarder that logs in to that proxy for the browser waited on the proxy with no time limit. If the proxy accepted the connection and then said nothing (measured with a stand-in proxy on this computer), the client gave up at about 5 s and the forwarder's side of that connection stayed waiting until the forwarder was closed, where it was reported as "Task was destroyed but it is pending". The HTTP proxy path already answered 504 after 5 s. Separately, a proxy that answered the greeting with "no acceptable method" was sent the connection request anyway, and so was one that answered with any other method we had not offered.

Now:

- Every read the forwarder makes while setting up a SOCKS5 connection, from the browser or from the proxy (the greeting, the proxy's answer to it, its answer to the login), waits at most 5 s, the same limit and the same constant the HTTP path uses. Dialling the proxy waits at most 30 s, also as the HTTP path does. The start of the proxy's answer to the connection request, which only comes after the proxy has reached the site, waits at most 30 s (its own setting, `UPSTREAM_TUNNEL_TIMEOUT_SECONDS`), so a slow site is not cut off at 5 s.
- When the proxy times out, refuses the login, refuses the connection (nothing listening), hangs up in the middle, answers "no acceptable method" or a method we did not offer, or sends an address type that does not exist, the browser gets a standard SOCKS5 failure reply ("general SOCKS server failure") and the connection ends. No connection request is sent to a proxy that refused. SOCKS5 has no room for text, so which step failed is in the backend's log: a wait that ran out is logged as a warning, the others (an operating-system timeout, whether dialling or reading, included, with its own text and the step named) as errors. A proxy's own failure answer to a connection request reaches the browser as the proxy sent it. A browser that goes silent before its request is complete is disconnected after 5 s, with no reply and a warning in the log.
- Closing the forwarder now ends every connection it is still serving, SOCKS5 and HTTP, including one that was accepted just before the close, instead of leaving them for the browser to drop, so nothing is left pending. Both ends of each connection are closed before either is waited for, so the browser's end is closed even if the wait for the proxy's end is cut short.

Limits: only a proxy that is silent, hangs up, refuses the login or the connection, answers 0xFF or an unoffered method, or answers with each of the three address types was tested, against stand-in proxies on this computer, on Windows; not a real SOCKS5 proxy. The HTTP path still waits only 5 s for the proxy's answer to its CONNECT and does not log a timeout; this change leaves both as they were.

### A re-resolve no longer acts on a different element when the page removed the one it resolved (T-24648)

`click_element` (T-10034) and `select_option`, `upload_file` and `get_element_state` (T-23749) resolve a selector and then use the element. When the page removes or replaces it before anything is sent, they resolve the selector again. Resolution takes the FIRST match, so when the page REMOVED that element (not replaced it) and the selector matches several, the second resolution took the NEXT match, which is another element: it was clicked, written to, given the file or read, and the call answered as success.

Measured on `3c4b4fef` (2.1.77), headless Chrome on Windows, a page of three buttons, two selects and two file inputs written by the test, the first match removed by the page right after the tool resolved it:

- `click_element(selector="button")` clicked the second button (`b2`) and returned a record with `dispatch: coordinate`; `select_option(selector="select", value="b")` changed the second select (`selected_index: 1, changed: true`); `upload_file(selector="input[type=file]")` attached the file to the second input (`attached: 1`); `get_element_state(selector="select")` returned the state of the second select. The call without the race acts on the first match, so each of these acted on an element the call did not resolve.

Now:

- **The re-run may not land on a node that was already on the page.** `element_lineage` (new) remembers, per selector (or text, for `click_element(text_match=...)`), the element each attempt resolved and the document snapshot it came from (`Element.tree`, which resolving already fetched: no extra round trip, and it is searched only after a departure). A re-run whose element is IN that snapshot, and is not the attempt's own element, is refused before anything is sent to it: "'button' no longer names the element this call resolved: it now names a different element that was already on the page; nothing was done to it. Query the elements again, or name the one you mean with a more specific selector". The tools wrap it in their usual "Failed to click element: ..." style.
- **Identity is by age, not by what the node looks like or where it sits.** The first match is also what the next one becomes when the first is removed, so its position never differs; the page replaces an element with a node it creates AFTER the resolution (`replaceWith(clone)`), however its label changed, and that node is not in the snapshot. Such a successor still lands, with one match or several.
- **The one mechanism is unchanged.** The check is a context `retry_detached` opens around its attempts (`same_element=True`) and `resolve_element` and `resolve_by_text` apply, so all four tools and `text_match` get it and no tool has a second path. `type_text` passes `same_element=False`: it gates its successor itself (`known` nodes and `look`).
- **One document, as far as it can be told.** Backend node ids restart in a new renderer process, so after a cross-process navigation a node of the new page could carry an id the old snapshot holds. The snapshot therefore carries an identity (the root node's backend id and the origin of its URL, fields of the `Node` already fetched, so no round trip; origin and not URL, so a `pushState` route change is still one document), and the old snapshot is NOT searched for an element of a document of another origin, or of a new document whose root differs in the same process. Not told apart: a same-origin process swap (a COOP change, a reload after the renderer was killed) whose root id collides, and opaque URLs (`about:`, `data:`); there the old snapshot is still searched and a call can be refused wrongly (never acted on wrongly). A collision was NOT observed in real Chrome (about a dozen runs across `127.0.0.1` -> `localhost`, several layouts); the guard is pinned hermetically.
- **Pinned** in `tests/test_reresolve_identity.py` (hermetic: each tool and the text path refuse the next match and land on a successor the page created; an element the page took out and put back is itself; no snapshot passes; the check ends with its run; opting out; another document, and a route change of one) and `tests/test_e2e_reresolve_identity.py` (real Chrome: removed with several matches refused for all four tools and for `text_match`; replaced by a clone landing for click, `text_match`, select_option, upload_file and get_element_state; a changed label and a single match; a cross-origin navigation between resolution and re-run; and the known limit below).

Changed for callers: a re-resolve that used to succeed is now refused when it would land on a node that was already on the page when the first attempt resolved, which includes a selector that matched ONE element and now names a hidden node the page showed after removing the first (`.on` moving from one button to another). The call fails with the sentence above instead of acting; naming the element more specifically fixes it.

What is left, and not hidden: **a page that removes the element by re-rendering the list (an `innerHTML` / `outerHTML` swap, a keyed remount, virtualized rows unmounting during a click's scroll and settle) creates the next match as a NEW node too, so it is not in the snapshot, looks like a successor, and the tool still acts on a different element, every time.** That is a known limit, pinned as one in `tests/test_e2e_reresolve_identity.py`; telling it apart would take a look-alike test, which would refuse the legitimate replacement whose label changed, so it is not done. Also not caught: a node the page creates between the resolution and the departure, and a successor in another frame. `type_text` and the sealed login keep their own gates (not re-measured for this defect). Only Windows and headless were run.

### The readiness wait no longer starts a proof on the last few milliseconds of its deadline, which named a connection the listener reset "too slow to prove itself" (T-26229)

- **Defect.** `backend_probe.await_ready` gave each poll `min(10 s, time left)` as the proof's whole budget. The poll that began just before the deadline could get a few milliseconds, less than a loopback exchange takes on a loaded machine, so it timed out whatever the listener was; `backend_trust.vouch` recorded "answered too slowly to prove itself (the proof did not finish in 0.0118611 s)" as a refusal (`_refuse` also clears the drop the earlier polls had seen). That refusal is what the stdio proxy answers a client's queued calls with after a failed heal (`proxy_selfheal`, `refusal_for`), what `cli_call` raises, and what the wait logged, and a later drop does not clear it. Seen as a flake of `test_the_proxy_keeps_a_queued_call_waiting_when_the_listener_resets` on Windows CI and in a pre-push lane on 2026-12-08 (inferred, not reproduced under load: the 0.0118611 s of the CI message is what the poll cadence leaves when each attempt takes about 34 ms, which the pin uses).
- **Changed.** (1) A poll after the first is not started with less than `_POLL_MIN_ATTEMPT_SECONDS` (0.25 s) left; the wait ends on what it saw, at its deadline and not before it. The first poll always runs, with the whole of a short deadline. (2) A poll whose budget its deadline cut below `backend_token.PROOF_SECONDS` passes `cut_short` through `avouch`/`vouch_url`/`vouch`: if the proof times out in it and a drop was already seen for that listener, `vouch` re-raises as before and records nothing, so the drop stays what `seen_for` says and no refusal is made. Every other timeout, including a short budget a probe chose itself, is recorded as before.
- **Pinned** in `tests/test_squatter_verdict.py` (a clock and sleeps the test owns, no load needed; the `vouch` pin uses a real loopback listener): the floor pin (one budget at 0.0118611 s) and the `vouch` pin fail without the change, the short-deadline guard passes either way, and the queued-call test now also asserts no "too slowly" reaches the client.

### The proxy forwarder no longer logs a browser that hangs up as an error, waits as long for an HTTP proxy's answer to CONNECT as for a SOCKS5 one, and refuses a SOCKS5 peer that is not speaking SOCKS5 (T-26241)

Measured on Windows against stand-in proxies on this computer, with fake credentials. A browser that opened a connection to the local SOCKS5 forwarder and closed it before its connection request, or in the middle of it, was logged as an error ("0 bytes read on a total of 4 expected bytes"). Error lines reach Sentry, and a browser does this by itself with the spare connections it opens ahead of use. The HTTP path logged nothing for the same hang-ups, but a request cut off after its first line was sent on to the upstream proxy as if it were whole. The HTTP path also gave the upstream's answer to CONNECT, which only comes after the proxy has reached the site, the 5 s read limit, answered 504 and logged nothing, where the SOCKS5 path (T-24790) waits 30 s and logs a warning. Three SOCKS5 leftovers: a proxy whose answer to the greeting was not version 5 was spoken to anyway; a connection request with an address type that does not exist got a bare disconnect; and the version byte of the browser's own greeting and request was never checked (a greeting for another version was answered as if it were SOCKS5).

Now:

- A browser that hangs up before its request is complete (nothing sent, part of the greeting, no request after the greeting, part of the request, on either listener, as a close or as a reset), or that connects and says nothing for 5 s, is one debug line, which the default log level drops, and not an error: a browser leaves spare connections idle and drops them. The HTTP path still answers a silent browser 504 and the SOCKS5 path still just closes. Only silence before the browser's FIRST read (the greeting, the request line) is treated so; a browser that stops later in its request (after the greeting, inside its headers) is still a warning naming the step, since that is a parser of ours waiting for bytes it never owed. An upstream wait that runs out stays a warning. An answer written to a browser that is already gone is a debug line too. Only the browser's side is treated this way: an upstream that fails while the browser is gone is still logged as the error it is. On the HTTP path a request that stops before its blank line is no longer forwarded; a whole request followed by the browser closing its sending side still is.
- The HTTP path waits at most 30 s (the same `UPSTREAM_TUNNEL_TIMEOUT_SECONDS`) for the first line of the upstream's answer to CONNECT, and a wait that runs out is a warning naming the step and the limit ("HTTP CONNECT reply from upstream: nothing within 30s"), through the same helpers the SOCKS5 path uses. What the browser receives is unchanged and kept on purpose: a 504 and the connection closed. The headers behind that first line, the dialling of the proxy and the browser's own silence are named the same way and are warnings too; before, they were a 504 with no log line. An operating-system timeout there is an error, as on the SOCKS5 path.
- SOCKS5: an upstream whose answer to the greeting is not version 5 is refused like the other malformed answers (the browser gets the failure reply, and no credentials or request are sent to it); an address type RFC 1928 does not define is answered with REP 8 ("address type not supported") before the connection ends; a greeting whose version is not 5 ends the connection with no reply, because RFC 1928 has none to give to it; a request whose version is not 5, after a good greeting, gets the failure reply (REP 1). Those faults of the browser's side are logged as warnings, not errors (anything on this computer can send bytes to the local port); an upstream's protocol faults stay errors.

- The head of a request is bounded. Before, a client (or an upstream answering CONNECT) that kept sending well-formed header lines made the forwarder hold every one of them: each line was limited to 8 KiB and 5 s, the total was not. Now a request (a CONNECT, or a plain-HTTP request such as `GET http://...`, which goes through the same loop) with more than 100 header lines, or more than 64 KiB in its request line and headers together, is answered `431 Request Header Fields Too Large` (the same answer as an over-long line) at the line that passes the cap, and nothing is sent to the upstream; exactly 100 lines or exactly 64 KiB is still forwarded. 100 is Apache's own default count and 64 KiB is far above what a browser's CONNECT carries (a few hundred bytes) and above a plain request's usual head (a few KiB, mostly cookies). An upstream's answer to CONNECT with more than 100 header lines (or 64 KiB) is answered to the browser as `502 Bad Gateway`. The loop that reads the head also ends, unconditionally, on an end of stream.

- A tunnel whose stream had failed with a timeout of its own (an operating-system timeout, ETIMEDOUT or WinError 10060, after the upstream vanished; or asyncio's "SSL shutdown timed out") was relayed by a loop that took any timeout for its own 1 s wait and tried again at once, for ever, without yielding: it would have held a CPU core and stopped every other connection (read from CPython's stream and SSL code, not reproduced). The relay now asks its own wait whether it expired: only then does it continue; any other timeout ends it and is logged as an error.

Limits: only closes and resets of a loopback connection were exercised with real sockets, on Windows, where a reset reads as an end of stream; the platforms that report a reset as an exception from the read (Linux, macOS) were only simulated with fake streams, as was a write to a browser that had gone. Not tested: a real SOCKS5 or HTTP proxy, real Chrome, macOS, Linux, Python 3.11 or 3.12 (3.13 here). The upstream's answer to the greeting is checked for version 5 only; the version bytes of its login answer (RFC 1929) and of its answer to the connection request are still not checked, and a command other than CONNECT from the browser is still passed to the upstream. A reply to a request with an undefined address type may be lost on a platform that resets a connection closed with unread bytes (not measured).

### A backend that bound in the last seconds of a heal is no longer answered to the client's queued calls as "too slow ... `stealthy restart`" (T-26254)

- **Defect (found by reading; NOT reproduced under load or against a real backend).** For most of a 45 s heal nothing listens (`_require_a_listener` clears both maps meanwhile). If the backend binds in the last seconds, its proof runs on a budget the wait's deadline cut below `backend_token.PROOF_SECONDS` and times out, and `vouch` recorded "answered too slowly to prove itself" as a refusal (`_refused`) for a listener that was only LATE: it never had a whole proof budget. `proxy_selfheal` answers every queued client call with `refusal_for` ("... `stealthy restart` ...") for the whole retry delay, and `cli_call.await_ready` raises it. The defect was established on the T-26229 branch with a real loopback listener that never answers: after a `cut_short` timeout and no earlier drop `refusal_for` returned the "too slowly" sentence, the queued `tools/call` was answered "was not run: the listener ... answered too slowly ...", and the CLI raised the same sentence.
- **Changed.** In `backend_trust.vouch`, the one place that records, a proof timeout on a `cut_short` budget is no longer put in `_refused`. When nothing was seen at that listener yet it is logged and kept for `seen_for` only ("did not finish proving itself in the N s its caller's deadline left for it ... may only have started listening late; nothing was sent to it"), so the wait still ends by saying what it saw and `refusal_for` stays `None`; when a drop or a refusal was already seen it is left as it was (T-26229 did this for a drop; it now holds for a refusal too, so a later cut-short poll does not write its own number over a full-budget "too slowly"). The proxy then keeps the queued call waiting for its next heal, whose first poll gets a whole proof budget when its deadline is at least `PROOF_SECONDS` (the production waits are 45 s for a heal and 120 s for startup and the CLI) and either finds the backend up or records the listener's own "too slowly"; the CLI says "did not become ready". A timeout on a budget nobody cut short (a poll with its whole budget, a heartbeat or `probe(url, 0.4)` that chose its own) records "too slowly" exactly as before.
- **Pins changed on purpose.** `test_the_readiness_wait_names_a_listener_that_never_answers` (a 3 s wait is a cut-short budget by definition: it now asserts the "did not finish proving itself" sentence; the "too slowly" ending is pinned with a whole budget in a new test) and `test_the_cold_start_poll_is_capped_at_its_deadline_and_says_why_it_failed` (`refusal_for` is `None` and `seen_for` names the listener).
- **Pinned** in `tests/test_squatter_verdict.py` with real loopback listeners: `refusal_for`/`seen_for` after a cut-short timeout, a full-budget and a caller-chosen short budget still refusing, a cut-short timeout leaving a drop or a refusal as it was, the wait's ending sentence, the CLI's error and the proxy's queued call. Not verified: a real backend binding late, real load, macOS/Linux.

## 2.1.77

### The sealed login's Enter and its submit are judged where they happen, not by a check made just before them (T-24787)

Since T-24770 the sealed login focused the checked field with `DOM.focus` and read the form's action and the focus in one script right before Enter, and Enter was dispatched as the next message. A script on the allowed page that moved the focus to a submit button of the same form, one that posts to another host, between that read and the key still got the key, and the username or password went to the other host.

Measured on 2.1.76 (`cbfe8fd6`), headless Chrome on Windows, one machine, fake credentials, two loopback hosts, sealed logins run one after another:

- 9 of 50 posted to the other host on the 20 ms timer page of T-24770 (the timer starts when the field is focused again), and 7 of 50 on a page whose 20 ms timer is armed by typing and has no focus handler.
- **The mechanism is late timers, not a fixed gap.** In 7 of 7 leaked runs that were timed on one clock (page and test), the focus reached the other host's button 0.3 to 1.6 ms before the `keydown`, which was addressed to that button, and after the read script of `before_enter` had run. The page's timers were late: 96% of its 20 ms timers ran 30 ms or more after they were due (up to about 1 s), in bursts that run when the next command reaches the tab, so one lands in the few hundred microseconds between the read's reply and the key. The reads of the leaked runs took 7 to 12 ms, against a median of 3 to 4 ms for the others, as the burst ran ahead of them. Why the tab's timers run late was not established (the page reports `visible`).
- **The first fix judged only the focus, and the review found the rest.** A late timer that sets the form's `action`, the default button's `formaction`, prepends a `<button formaction=other>`, or re-owns the field with `form="otherForm"` left the focus on the checked field and still reached the other host (3 of 3 deterministic pages, in real Chrome, on the first fix `0bdc9b15`). The same fix also refused honest pages: a username field whose own `keydown` handler for Enter focuses the password field, and a single-page app that posts in its `keydown` and then blurs (that one with a sentence that said "nothing was submitted" while the page had posted).

Now:

- **One watch, three listeners.** `login_frames.before_enter` arms the existing key watch (`element_focus`, the one T-24804 added; `element_focus.armed(guard)` is its one arming script, so there is one watch to arm and one to dispose) with the Enter guard of `login_form_action` (`enter_script`, `watch(enter=True, action=...)`), in the isolated world, in a capturing listener on the `window`: (1) a trusted `keydown` Enter that is not addressed to the field, or arrives while the field is not the focused element of its tree, is cancelled and counted; (2) the `keypress` that follows (it is what presses a button) is cancelled, and not counted, only when its target is neither the field nor inside the form that owned the field when the watch was armed (a field in no form keeps its own Enter: a page whose `keypress` handler signs in still does, and a `keydown` handler that moves the focus to a button outside any form presses nothing), so a handler that moves the focus inside that form, or a page that posts in its `keydown` and blurs, is not refused; (3) any `submit` event is cancelled and counted unless it is of the form that owned the field at arm time AND goes to the origin the login checked (the submitter's `formaction` when it has one, else the form's `action`, read through the interface), so a changed `action`, a changed or prepended `formaction`, and a changed form owner are caught at the submit itself, whichever key or click raised it. The destination the login read just before is the one compared (`read_form`'s answer is passed to the watch), and `_DESTINATION_JS` is the one spelling of "where a submit goes", used by the check and by the guard. **The guard compares the origin (scheme, host, port), not the exact URL, because that is what the host gate compares** (`login_frames.origin_allowed`; the gate has no rule about paths or queries): a page that appends `?next=` or a token to its own action in its `keydown` handler is not refused, and one that points it at another origin is. It is stricter than the gate only for a second allowed host, never looser. The text tools do not arm the guard.
- **Arming and disposal are one owned scope.** An arm that fails or is cancelled while it is in flight (the script may already have run in the page) disposes what it armed (`login_frames._arm_enter`); once armed, `press_enter` disposes it on every exit. `login_frames.press_enter` sends the key, reads the count and clears what was typed in its `finally`, so a key whose `keyUp` send raises after a cancelled `keyDown` still clears the field before its own error is raised, and, when the guard cancelled something, refuses with the cause `form_unreadable`.
- **The refusal says what the login knows.** "the page changed where Enter would go after the check (the focus, or where the form sends), so the login cancelled its Enter before it submitted, and the password was cleared (the page can put it back)". It no longer says "nothing was submitted": a cancelled key or submit is all it saw, and the page's own script may have sent something.
- `login_flow.py` stays within its cap: its two Enter presses call `login_frames.press_enter` (`_after_username` takes the field), and the `text_entry` import it no longer uses is gone. It is 1000 of 1000 lines.
- **After** (this tree, same harness and machine, 50 sealed logins one after another per page): **0 of 50 posted to the other host on each of the two pages** (0 of 100 in all). Outcomes, `/plain`: 15 refused by the Enter guard, 12 refused before the key (the earlier focus or key checks of the typing, as on the first fix), 23 `needs_user`; `/gap`: 14 refused by the guard, 25 refused before the key, 11 `needs_user`. Every raised outcome is a refusal with the cause `form_unreadable`; an earlier run of the same harness counted 3 and 13 of them as "tool error" only because its classifier looked for the old sentence "nothing was submitted", which the guard's refusal no longer contains (a harness artifact, found by recording the raised text: 0 unclassified errors in these runs). An honest page (Enter in the field, the form posts to its own host) still posts exactly once.
- **Pinned** in `tests/test_login_enter_target.py` (real Chrome, no timer to wait for: the page is changed from the test in its own world after every check and immediately before the key, and from the page's own `keydown` handler) and `tests/test_login_press_enter.py` (no browser). On `0bdc9b15` the form-change tests (a changed `action`, a changed `formaction`, a changed form owner, and a page that changes its `action` in its own `keydown` handler) post the password to the other host; the three honest pages (a username step whose `keydown` handler focuses its own button, one that reveals and focuses the password field, a single-page app that posts in its `keydown` and blurs) are refused falsely there and pass now; the guard and the sentence are pinned with a fake tab, including a cancelled arm and a failing `keyUp`. The second review found that the guard cancelled every `keypress` of a field in NO form, including the one aimed at the field, so a page whose own `keypress` handler signs in stopped signing in (no request, no refusal; fixed, pinned by a formless page that posts to its own host and logs in, which fails on `cc548898`), and that the exact-URL comparison refused an honest same-host change of the action (fixed as above, pinned by a page that appends a query: fails on `cc548898`); a formless page whose `keydown` handler moves the focus to a button outside any form that posts to another host is pinned too (nothing is pressed, nothing is posted, the login ends `needs_user`; it fails when the formless check is removed).

What is left, and not hidden: **`form.submit()` called by the page's own script fires no `submit` event**, so the login does not see it, and **a page's own `onsubmit` handler that changes the form's `action` is not seen either** (the guard listens first, in capture, and Chrome reads `action` after the event: `f.onsubmit = () => { f.action = 'https://other/' }` passes); both are the allowed host's own script, which can read the typed text anyway. **`submit` is not composed**, so a form inside a shadow root is never heard by the window's listener; unreachable today (discovery reads `document.querySelectorAll('input')`, noted at that line), and shadow-DOM support must revisit the guard. A page script that stops the key's or the submit's events ahead of the guard (a capturing listener on the same `window`, registered earlier, that calls `stopImmediatePropagation`) still gets them, and so does a script of the allowed host. A page that navigates before the guard can be read after the key reads as "nothing cancelled" (a submit that was not cancelled went where the login checked). A page that sends the typed text from its own `keydown` handler (a `fetch` of its own) is the allowed page acting as itself, and is not refused. A typed character that lands in the same instant still reaches the element that took the focus (the watch reports it after at most one character; a button takes no text). A cancellation between `before_enter` and `press_enter` would leave the guard armed in a tab the login closes; the two callers await nothing between them.

### A test that runs past 240 s prints every thread's stack before the C-level dump can start (T-26082)

- **Test infrastructure only; no product code changed.** On 2026-12-07 a Linux CI integration job ended with exit 139 and no pytest summary. `test_the_monitor_clicks_the_widget_fast[recaptcha-v2]` had run for 240 s, pytest's C-level `faulthandler_timeout=240` fired ("Timeout (0:04:00)!"), and the faulthandler watchdog thread, which walks the other threads' frames without the GIL while they run, crashed the interpreter mid-dump (the output stops at `  File `). The job's result and the place the test hung were both lost.
- **Changed.** `tests/hang_stack_watchdog.py` (registered by `tests/conftest.py`) arms a daemon timer per test; a test still running after 240 s gets its node id and every thread's stack written to the real stderr from Python. It does not fail or end the test, and the timer is cancelled when the test ends.
- **`faulthandler_timeout` is now each cell's `--timeout` plus 30**: 330 in the integration cell of `release-gate.yml` (`--timeout=300`, was 240), 630 in its unit and coverage cells (`--timeout=600`, was 300), and `--timeout` + 30 in `tools/flake_sweep.py` (was 240). The C-level dump therefore starts only when pytest-timeout's handler could not run (the GIL is held) or the teardown after a timeout runs over 30 s.
- **Pinned** in `tests/test_hang_stack_watchdog.py` (no browser): a body that sleeps past a 0.3 s threshold produces the header with its node id and a stack naming the sleeping function; a fast body prints nothing and leaves no timer thread; a child pytest under the default fd capture shows the dump on its real stderr; and every `faulthandler_timeout` in the workflow and the sweep is above both 240 s and the `--timeout` of the same command. The workflow change has not been run by CI.

### `type_text` waits for a field the page blurred to have the focus back, instead of refusing it (T-25326)

Since T-24641 and T-24632 (2.1.75) `type_text` asks before each key whether the field holds the focus. A page that blurs the field on `input` and gives the focus back with `setTimeout(0)` was refused ("no longer held the focus after 2 of 5 key press(es)") whenever the question came before the timer ran, which `delay_ms=0` makes the normal case; it happened once at key 2 of 5 on the 2.1.75 macOS gate (`test_an_honest_page_is_not_refused[refocus-timer-type_text]`, which has typed with 250 ms since 876892d1).

Measured on `692df9ba` (the 50 before) and on this change (the 50 after), headless Chrome on Windows, one unloaded machine, a page that blurs on `input` and refocuses in a 0 ms timer, 18 keys, `delay_ms=0`, one browser per call, run one after another:

- **Before:** 0 of 50 calls succeeded: 26 refused at key 1 and 24 at key 2.
- **After:** 50 of 50 returned `True` with the whole text in the field. The page's timer ran 9 ms after the key at the median, 15 ms at the 95th percentile and 17.8 ms at the most (856 timers); the wait took 11 ms at the median and 27 ms at the most (778 waits, all ended by the focus coming back). A call of 18 keys took 565 ms at the median and 606 ms at the most.

Now:

- **A field the page blurred gets up to 2 s (`element_focus.RETURN_SECONDS`) to have the focus back before the key is refused.** The wait is for a focus that went NOWHERE only: the document's focused element is its body (what a plain `blur()` leaves; measured on the refocus-timer page in 20 of 20 runs: `BODY`). `element_focus.returns` only reads (every 5 ms, and at least once): no key and no `DOM.focus` is sent while it waits, and only THIS node holding the focus ends it. A focus that stays nowhere is refused after the bound with the sentence it always had: a call costs at most 2 s more, once, because it is refused there. A page that gives the focus back late after EVERY key costs up to 2 s at every key (5 keys, up to 10 s; with a 0.5 s timer 4 waits of about 0.5 s, asserted at 1.5 s or more). After the focus returns the read that follows must find it held (the last key's check too), and it also reports an edit at another element, so that is still refused.
- **Refused at once, without waiting, as before the wait: a focus on ANOTHER ELEMENT, and a key whose text the watch (T-24804) saw arrive at another element.** `element_focus.Reading.elsewhere` is answered by the same read as the held question (no second round trip): the document's focused element is neither its body nor its document element, so an input, a button, an editing host or an iframe holds it. `returns` also stops at the first poll that reads it. This restores main's behaviour only for a focus that STAYS on another element: it keeps a page that hides its events from the watch, or moves the focus into an iframe the watch is not armed in, from being typed into after the focus comes back within the bound. An editable body (`contenteditable` or `designMode`) takes keys, so it counts as another element (`test_an_editable_body_is_not_nowhere_and_refuses_at_once`: refused after key 1 of 5, `h` in the field). On a same-origin `srcdoc` iframe whose input a `keydown` handler focuses and gives back 100 ms later: refused at key 1 of 5 in under 1 s, nothing in the field, the other field or the iframe's input (Chrome drops a key whose `keydown` or `keypress` moves the focus into another frame; no text was seen to land in a frame; a cross-site frame was not tried). A round-1 version waited for these too, and the page below was `True` with it.
- **No cost where the field holds the focus.** The wait starts only after a read that says it does not.
- **Pinned.** 8 hermetic tests (nowhere and back with no key and no `DOM.focus` in between; never back, refused after the whole bound; text elsewhere refused at once; back with an edit elsewhere still refused; another element refused with zero reads and one that takes the focus while waiting ends the wait at that poll; the last key's wait, with the focus away again after it; one read even with no time to wait) and, in real Chrome, the `refocus-timer` page at `delay_ms=0` (20 more serial runs: 20 of 20; timers 9.1 ms at the median and 18.3 ms at the most, 320 waits 10.9 ms at the median and 26.2 ms at the most), a page that refocuses after 4 s (refused after the 2 s bound), one that refocuses after 0.5 s at every key (`True`, about 2 s), that a plain `blur()` leaves `BODY`, the iframe page, and the page below. With `RETURN_SECONDS = 0` the `refocus-timer` case fails; with the elsewhere check removed 2 hermetic tests, the iframe page and the page below fail. All 20 `test_an_honest_page_is_not_refused` ids ran, 18 passed and 2 are skipped by design (a paste has no keydown); the only honest pages that move the focus to another element and back (`keydown-sync`, `keydown-microtask`) do it inside one key's events, before any check.
- **Limits.** The 2 s is not a promise about a loaded machine: the late timers of T-24787 reached about 1 s, macOS and a loaded machine were not measured, and a page whose timer is later than 2 s is refused. **What the wait lets through that main refused:** a page that drops the focus to NOWHERE (`blur()`) on a key and gives it back to the field within 2 s. Keys are sent only while the field holds the focus and none while it waits, so what remains is what the page does with its own field in between, without any key of ours. The page that moves the focus to ANOTHER element and back (with the events hidden from the watch) is refused again, as on main: round 1 let it through and this round turned its pin back into a refusal (`h` in the other field, nothing in this one, after key 1 of 5). **Still waited for:** a page that hides its events from the watch, moves the focus to E, lets the text land there, calls `E.blur()` and refocuses the field from a timer (the focus went nowhere when it was read); main has the same hole when the page refocuses synchronously, so it is not a regression. A field inside a same-origin iframe whose focus moves to the PARENT document: measured, the iframe's document then answers `BODY` as its focused element (`hasFocus()` false), which reads as nowhere, so it is waited for; whether the document has the focus is not asked (it would also be false for a window nobody focused, which was not measured), and a cross-origin frame was not measured. A page that blurs the field on Enter, or one that moves the focus on the last key without a trusted `input` at the field, was refused before and still is, after 2 s instead of at once when the focus went nowhere. Not measured on macOS, nor on a loaded machine. The sealed login keeps its own check (`login_form_action`) and is unchanged.

## 2.1.76

### The step times of a sealed login no longer tell how long its username and password are (T-25002)

The backend types a vault entry's username and password key by key, about 46 ms a character, and the `login` tool's `trace` gives each step the time it began (`ms`). The step after "typing the password" therefore began later by exactly the typing time, so a caller could read the password's length from the trace, and from the audit line (`stealthy login audit`, `stealthy login why`) that holds the same steps. T-24804 had taken the length out of every sentence; the times still carried it. Measured in a real headless Chrome on Windows, on one machine, on a loopback page that rejects the fake secrets: the "typing the username" step and the step after it were 275 to 285 ms apart for a 6-character username and 1850 to 1861 ms apart for a 40-character one (the password step the same), in the result and in the audit line.

Now:

- **The clock stands still while a secret is typed.** `embedded/secret_clock.py` is the one clock that the trace's `ms` and its "read N s after it loaded" fact read; `login_frames.type_checked` runs on a stopped clock. The "typing the username" step and the step after it carry the same `ms`, or `ms` one apart (a few unhidden microseconds cut to whole milliseconds), and no step of a login carries a time that depends on the length of what was typed, in the result and in the audit line. A deadline or a timeout still reads the real clock.
- **Each login has a clock of its own** (`login_trace.start` installs it and `login_trace.end` releases it), so one login's typing never shortens another login's times, and a login run without a tool wrapper is covered too.
- **Pinned** in `tests/test_login_trace_timing.py` (no browser: the typing is stubbed to cost 46 ms a character on a clock the test advances, 6 against 40 characters, no wall-clock tolerance, and the pins fail when the clock is left running) and in a real Chrome in `tests/test_login_flow.py`.

What is left, and not hidden: a caller that times the whole `login` call from outside still sees the typing in it (in the real-Chrome run above the typing alone took about 0.3 s for 6 characters and about 1.9 s for 40). The backend log's `tool login start` and `tool login end (N ms)` lines, and the error-report breadcrumbs they become, give the whole call's duration too: the same limit, since each log line has a millisecond timestamp. Only padding the call could stop either, and no padding was added. The keys are still sent at the same pace (a 30 ms delay between them), so a page script that times its own key events still sees the length, which a page on an allowed host can read from the field anyway.

### The cancelled-login seal test waited for the clock, not for the login (T-25003)

`test_a_cancelled_login_never_has_its_tab_open_while_the_seal_is_down` failed on its last assertion (`not login_seal.is_sealed(iid, sealed)`) in some full-file runs of `tests/test_login_flow.py` and passed in others. Tests only; no product code changed.

- **Cause.** The test cancelled the login 0.3 s after its tab first showed as sealed. The tab is sealed BEFORE the login arms it (`login_flow._open_sealed_tab`: focus emulation, then the service-worker bypass), and the focus emulation was still in flight at the 0.3 s mark in the failing runs (it started 0.35 s before the cancel in 9 of 9 logged failures). The cancel therefore landed in the OPEN, not in the login's work, which is the path of `_discard_strays`: it closes the tab, but Chrome took about 1 s to close a tab with that command cut off, the stray task looked after 0.6 s, found it still listed, and kept it sealed for good (`login_seal.keep`). The tab was gone about 0.5 s after the test's own check (0.26 to 0.52 s in 9 of 9 logged failures). The seal never dropped while the tab was open and nothing was ever listed or scriptable (`exposed == []` held in every run), so the product did what its comment says; the test was not testing the path it names.
- **Before.** The single test alone: 18 of 65 runs failed (6 of 20, 2 of 20, 1 of 20, 9 of 25, the runs carrying logging wrappers around the calls and no change to their order); full file: 2 of 5 runs failed at the same line.
- **Now.** The cancel waits for the login to be inside its work (the stubbed `_sealed_login` reports the tab it was handed through a future), so the order no longer depends on how fast Chrome answers. The single test alone: 30 of 30 runs pass. Full file (real Chrome, 55 tests): 5 consecutive green runs (7 to 9 minutes each); one earlier run of the file failed 5 other tests (the 12 s and 120 s login budgets) while it took 1072 s instead of 430 to 520 s, on a loaded machine, and passed this one.
- **Not changed.** A cancel that lands while the open is still arming the tab leaves the tab sealed for good if Chrome has not closed it after the stray task's 3 scans (about 0.6 s), even when Chrome closes it a moment later (measured above). That is the documented keep-sealed-on-doubt rule and is left as it is.

## 2.1.75

2.1.75 was tagged but never published: its release gate failed on one Windows test (fixed in 2.1.76). Everything listed here first ships in 2.1.76.

### A typed key is judged by where its text landed, not by who holds the focus (T-24804)

`type_text`, `paste_text` and the sealed login asked, before every key, whether the field held the focus (T-24641, T-24632). Chrome delivers a key's text to whatever holds the focus AFTER `keydown`, so a page whose `keydown` focuses another field and whose `keyup` or `input` gives the focus back passed every one of those questions while the characters went to the other field. Measured in a real headless Chrome on Windows, on one machine, against `b18acc1b` (a `git archive` export, `PYTHONPATH` at its `src`):

- **The sealed login** (an 18-character fake password, a page that takes the focus to a field of its own on `keydown` after the third character and gives it back on `keyup`): 15 of the 18 characters reached the other field in 3 of 3 logins, and the same page with the form in an iframe of the same host did the same (15 of 18 in 3 of 3 logins, 6 of 6 in all); each ended `needs_user` / `typing_failed` (the answer, not a raise), with nothing posted. The page that gives the focus back from a microtask of the other field's `input` fails the new pin on `b18acc1b` too (not counted).
- **`type_text`** (`s3cret-XY`, `delay_ms=0`): all 9 characters in the other field and the call raised "did not arrive in the field and may have gone to another element" only because nothing had changed; with one key moving the focus (`h` of `hello`) the call returned `True` with `h` in the other field and `ello` in this one; with a page that mirrors the other field into this one on `keyup`, a single key returned `True` with the text in both. `paste_text`, when the page takes the focus on the `beforeinput` of the insert: the whole text in the other field, and with the same mirror `True`.

Now:

- **The login stops after ONE character.** The same pages: 1 character in the other field, nothing posted, what was typed cleared, and a refusal with the cause `form_unreadable` whose sentence says the page took a typed key to another element than the password field, after N typed (or, when it was the last key, "after the last character": the sentence, the trace and the audit detail never say how long the password is, and never what it is; a pin reads all three for `of <len>` and `<len> characters`). The single-character exposure is the key whose `keydown` took the focus; the next one is not sent.
- **The login needs the field itself to hear every key.** In the same read, for every key after the first, the field must have heard a trusted `beforeinput` AND a trusted `input` for the one before (and after the last one), or the typing stops with its own refusal ("a typed key raised no input at the password field", cause `form_unreadable`, again without the length). That closes what the first version of the watch believed: a capturing listener of the page's own `window`, registered before the watch, that stops the other field's events (measured on `9139be48`, the first commit of this change: 15 of 18 characters in the other field in 3 of 3 logins, `needs_user` / `typing_failed`, nothing posted); a field whose `beforeinput` the page cancels and whose text it puts into another field by script (15 of 18, 3 of 3); and an `input` inside a `contenteditable` element whose `keydown` takes the focus to the element (15 of 18, 3 of 3). Now each leaks at most 1 character (the pins read the other element's length at every `keyup`) and ends as the refusal, nothing posted. The price, measured: a page that stops EVERY `beforeinput` / `input` event ahead of the watch (so that its own input handlers never run either) logged in on `9139be48` (one post, nothing elsewhere) and is refused at the second key now, with 0 characters elsewhere. No honest page was refused (below).
- **An `input` is not typed into through an editing host around it.** The watch took ANY `contenteditable` ancestor of the field for the field. For an `input` or a `textarea` that is wrong (its text only ever lands in itself), so the editing host counts as the field only when the field is itself editable content, and the held-focus question's editing-host rule follows the same line. On `9139be48`, `<div contenteditable>x<input id=tb></div>` with a `keydown` that takes the focus to the div and a `keyup` that gives it back: all five keys of `hello` went to the div (`ollehx`) and `type_text` raised only the "did not arrive" sentence after sending them; with only `h` moved: `hx` in the div, `ello` in the field. Now both stop after the first key, with the div holding at most that one character.
- **`type_text` and `paste_text` stop after one key too.** `'#tb'` is named, the sentence says how many key presses had been sent, that number N is in another field, and that the other K were not sent; a single key that went elsewhere is no longer `True`, whether or not the field changed.

How: one watch, in `element_focus` (the home of the focus question), armed before the first key and read in the SAME script as the held-focus question, so there is no gap between them. `arm` puts a capturing `beforeinput` and `input` listener on the `window` of the field's frame, in the isolated world (a page's replaced prototypes, `Symbol` and `Object` do not exist there), and counts the events with `isTrusted` (an own property of the event: a page's `dispatchEvent` cannot forge it) whose real target, `composedPath()[0]`, is not where the text belongs: the field itself, a host whose closed shadow root contains it, or the editing host that contains it. `read` answers `Reading(held, outside, inside)` and drains the counters; `holds` peeks. Both `text_entry.Entry` and the login (`login_form_action.watch` / `unwatch` / `holds_focus` / `landed`, called from `login_frames.type_checked`) use it, so the two paths are one mechanism.

- **The watch is removed whatever ends the typing.** The sealed login removed it only after the refusals it catches, so a cancellation (the login's time limit) or a protocol error during the keys left it armed. It is now in a `finally`, and `login_form_action.unwatch` is bounded (2 s), never raises (so it cannot replace the refusal or cancellation it runs beside; it logs) and is shielded: a cancelled task waits out the disposal for that bound and re-raises. Hermetic pins: a raise of any kind, a cancellation, a failing and a hanging disposal.
- **A dropped key now ends as a refusal.** A key that raised no input at the field cannot be told from one the page took elsewhere, so `test_a_dropped_key_is_needs_user_and_never_a_wrong_submit_or_a_freeze` (a fault injection: the first `Input.dispatchKeyEvent` never goes out) became `test_a_dropped_key_is_refused_and_never_a_wrong_submit_or_a_freeze`: the typing stops at the next key with the new refusal (`form_unreadable`, the sentence above) instead of ending `needs_user` at the read-back; nothing is posted, the typed text is cleared, the entry is not frozen and the seal is released, as before. It is the one existing test whose expected outcome changed.
- **Two more pages the login now refuses (measured in the review of `cf775b81`).** A field whose script cancels `beforeinput` and sets the value itself (some input masks) is refused after the first character, and a password field whose `maxlength` is shorter than the secret is refused at the first key the field drops, where the read-back used to end it as `needs_user` / `typing_failed`; both are `form_unreadable` with the "raised no input" sentence, nothing is posted, and the rule applies to the username field as well. Whether the mask page logged in before this change was not measured.
- **Keys with no input event.** A cancelled `keydown`, a full or read-only field, Enter in an input, a key that is not a character raise no `beforeinput` or `input`; for those only an event at ANOTHER target counts as a failure, and not-held with no event is judged as before (T-24641). After the LAST key only, a field that no longer holds the focus but took the events (`inside > 0`, `outside == 0`) is a success: a one-time-code box that advances to the next box when its digit is typed. Before this change that page was refused on `b18acc1b` ("no longer held the focus after 1 of 1").
- **Measured after.** The pages above, in the pinning tests: at most 1 character in the other field, and no call answers `True`.
- **Honest pages are not refused, and the per-key requirement of the login caused no false refusal on any of them.** Real Chrome, `type_text` and the sealed login (the whole login posts the whole secret to the allowed host): a controlled input, blur and refocus of the field in the same task, in a microtask and in a timer (the login's 30 ms delay: at 0 ms the old check can come before the timer, on `b18acc1b` as well), a focus moved away and back inside one `keydown`, a suggestion list, a value mirrored with an event of the page's own; for `type_text` and `paste_text` also an input mask, keys the page cancels, a full or read-only field, Enter in an input, a one-time-code box that advances, a field in an open or closed shadow root, in a same-origin iframe, in an editing host, and a two-step login whose second field appears later (`tests/test_login_flow.py`, unchanged). The login cannot be typed into by a mask: `login_form.holds` requires the field to hold exactly the typed length, so a mask fails the login on every version, and that is unchanged. `tests/test_login_flow.py` and `tests/test_login_form.py` (every honest login in them, including the two-step one) pass with the per-key requirement. The tests of T-24641 (successor rule) pass unchanged.
- **Cost.** One more listener on the frame's window and two counters in the read that already ran: on one machine, in one session, run back to back with no delay (slope between 100- and 500-character calls, median of 7, three rounds): 5.49, 4.91, 4.93 ms/char on `b18acc1b` and 5.26, 4.91, 5.12 here (the spread between rounds of the same code is about 0.5). At `delay_ms=50` (slope between 20- and 80-character calls, median of 5): 61.54, 61.43, 61.35 on `b18acc1b` and 61.40, 61.55, 61.55 here, where the timer dominates. No change is claimed beyond that spread. Measured on the first commit of this change; the review's additions are two counters and a flag in the same read (no further message per key), and were not re-measured.
- **Tests.** `tests/test_e2e_key_target.py` (new, real Chrome): 45 cases, 43 pass and 2 skip by design (a paste raises no `keydown`); of the 42 of the first commit 16 fail on `b18acc1b` (the defect pages for `type_text`, a paste, Enter and the last key, the code box that was refused, the shadow, iframe and tampered-prototype pages, and the watch's own mechanism test), and the honest-page cases pass on both. `tests/test_login_typing_host_check.py`: 33 pass; of the 29 of the first commit 4 fail on `b18acc1b` (the keyup, microtask and iframe pages end `needs_user` / `typing_failed` instead of a refusal, and the page that takes the focus and keeps it). The review's pins, all RED on `9139be48` (the pages that hide where a key went, 4 of 4: 15 of 18 characters elsewhere in 3 of 3 logins for three of them, the fourth logged in; the editing host around an `input`, 2 of 2 for `type_text`) and green here, and the hermetic ones (the sentence of the unseen key, the question asked of every key after the first, the disposal in a `finally` for a raise, a protocol error and a cancellation, `unwatch` itself) which need the new API. The two known-limit tests of T-24641 in `tests/test_e2e_text_entry_replaced_field.py` (now 53 cases) and the one in the login file are gone: what they stated (the text goes elsewhere, the call can answer `True`) is not true now; one new known-limit test states the last-key case. Hermetic pins in `tests/test_text_entry_replaced_field.py` and `tests/test_login_type_checked.py` (the fake field in `tests/fakes_elements.py` counts events inside and outside).
- **Does not stop.** The login's outcome and the text tools' differ, and are stated apart.
  1. **`type_text` / `paste_text`: a page script that stops the event ahead of the watch.** A capturing listener on the page's own `window`, registered before the watch, that calls `stopImmediatePropagation` on `beforeinput` and `input` blinds it (measured: nothing is counted). The call then has what it had before: the held-focus question and the read-back. When every key moved the field away and back the field is unchanged and the read-back raises "did not arrive in the field and may have gone to another element"; when only SOME keys did, the field changes by the others and `type_text` still returns `True` with those keys' text elsewhere (pinned as a known limit). The text tools keep it because a key with no event is legitimate there (Enter in an input, a full or read-only field, a key the page cancels). The sealed login does not keep it: it is refused at the first key nobody at the field heard (above).
  2. **`type_text`: the last key.** A page that cancels `beforeinput` on the LAST key, puts the character into another element by script and moves the focus there gets `True` (measured: `hello` with `o` in the other field, `hell` in this one; pinned as a known limit). The field heard its `beforeinput` and no trusted event reached another element, which is what a one-time-code box that advances to the next box looks like (the last-key rule above), and an input mask that rewrites the last character itself; nothing tells them apart. The sealed login refuses the same page (no `input` at the field; a pin).
  3. **A decoy inside the same closed shadow root as the field.** A closed root retargets every event to its host, so an event at the decoy and one at the field are the same event to a listener outside it (by construction; no test measures it).
  4. **A page timer that fires between the check and the key (T-24787).** Unchanged.
  5. **A handler that moves the focus into an iframe of another host** gets no key and no input (3 of 3 logins on `b18acc1b`, and in the pinning test now), so the watch sees nothing and nothing was exposed; the next focus question stops the typing as before.

### The stdio proxy no longer blocks on an unread stderr, and exits 0 when its client leaves, however it leaves (T-24809)

Measured on Windows, Python 3.13, on the real `server.main()` -> `run_stdio_proxy` -> `singleton._bridge` with the real `stdio_server` and `quiet_when_reader_gone` over real pipes (only `ensure_server_running` and `_proxy_streams` replaced, so no backend starts). Every defect below was there before this release.

- **A client alive but not draining stderr stopped the proxy.** The proxy's own logger writes to `proxy-<pid>.log`, but `mcp`, `httpx` and `anyio` pass WARNING and above to the ROOT logger, which had no handler, so `logging.lastResort` wrote them to stderr. A Windows anonymous pipe holds 4096 bytes: with 256 KiB of WARNING logged and the pipe unread, the proxy was still blocked inside `logging` at the 30 s bound (killed there). Now `configure_logging("proxy")` also attaches its file handler to the root logger: the same 256 KiB takes 1.4 s, the proxy exits 0 in 0.1 s once its stdin ends, stderr holds 0 bytes, and all 256 lines are in `proxy-<pid>.log` once each. The backend's root is unchanged (its stderr is `backend-boot.log`).
- **A client that left made the proxy exit 120, not 0, if anything was written to stderr afterwards.** A client that exits closes every pipe it held, and a write to the dead stderr (a `warnings` text, a `print`, an `atexit` handler) fails at the write and stays in the buffer, so the interpreter's final flush fails. 1 KB written to it exits 120 in both orders the client can leave in. When the stdout writer meets EPIPE first (the proxy was writing): 120 in 2.1 to 2.3 s before, 0 in 2.5 to 3.3 s after. When stdin ends first and stdout is never written, the usual way an idle client leaves (`warnings.warn`, a `print` that catches its own error, a write during teardown): 120 in 0.6 to 1.1 s before, 0 in 0.8 to 3.5 s after. A bare `print` to the dead stderr, with nothing catching the error, raises `OSError` at the call and the process exits 1, its own honest code and not a flush failure: 120 in 0.7 s before, 1 in 1.4 s after (pinned). The fix is one rule for both: `reader_gone.quiet_stderr()` is the proxy's first act and registers `abandon_stderr_if_dead` with `atexit`, which flushes stderr and only if that fails points fd 2 at the null device. A flush is tried rather than a pipe probed because it is exactly what would fail at exit, it needs no platform test (Windows `OSError(EINVAL)`, POSIX `BrokenPipeError`), and a stderr somebody still reads flushes and is left alone. `quiet_when_reader_gone` no longer touches stderr; the CLI still abandons stdout alone, because its stderr is a terminal that outlives a `| head` pipe. Not covered: a write to a dead stderr made AFTER that guard has run (an `atexit` handler registered before it, the interpreter's own teardown) still exits 120.
- **A log directory that cannot be created, or a log file that cannot be opened, brought stderr back.** With no handler on root, `lastResort` wrote the WARNINGs again; with `delay=True` a file that fails to open at the first record made `Handler.handleError` print a multi-KB "Logging error" per record. Both blocked the proxy at the 30 s bound with 256 KiB of WARNING. `quiet_stderr` sets `logging.lastResort = None` and `logging.raiseExceptions = False` in the proxy process only: now exit 0 in 0.1 s with an empty stderr in both cases. The cost: those records are dropped, not printed.
- **What a person still sees on stderr.** Everything before `quiet_stderr` runs (argument errors), and an uncaught traceback (pinned: a `RuntimeError` out of the proxy's startup, and one raised after the proxy loop ended, both still reach a live stderr and exit non-zero). Third-party WARNINGs and `stealth.backend` records raised in the proxy (`debug_logger`) are now in `proxy-<pid>.log` only. `sys.excepthook` is not replaced: a traceback longer than the pipe's free room (4096 bytes on Windows, with stderr otherwise empty now) still blocks if the client never reads, and that is not fixed.
- **Not fixed, measured.** A client that closes stdout and keeps stdin open leaves the proxy waiting: `stdio_server`'s stdin read is a worker thread anyio cannot cancel, so the group's exit waits for it. It was still running at 30 s, and exits 0 in 0.08 s once stdin closes, which a client that exits does. A fix would replace the SDK's stdin reader, which is not small.
- **The proxy does not hand its stderr to the backend.** Every spawn rung gives the backend the boot-log file (or the null device) for stdout and stderr (`backend_launch._popen`, the scheduler intermediary), so an unread proxy pipe cannot reach it.
- **Two tests had the same latent pattern as T-24808.** `test_stealthy_cli_e2e.py`'s closed-pipe test read a child's stderr pipe only after `wait`: a child printing 64 KiB (more than 4 KiB) showed as a bare `TimeoutExpired` (150 characters, no stderr); stderr now goes to a file and the failure names the leg and carries the child's last 3000 characters (3098). `test_backend_escapes_client_job.py`'s reader stopped at the pid line, so a helper logging 64 KiB after it was still blocked at 8 s with 5 characters kept; the reader now drains to the end and is joined (the helper exits, 65556 characters kept).

### `type_text` and `paste_text` no longer type into whatever has the focus after the page replaced the field (T-24641)

Both tools resolved the field once and then focused it with `element.focus()`, which runs in the page's world, before every key. A field the page had replaced (re-rendered, swapped, removed) was not caught before the first key, and a page that replaced it later left the rest of the text to whatever held the focus. Measured in a real headless Chrome on Windows, on one machine (a local page on `127.0.0.1`, `type_text` of `hello` with no delay, one run per shape; the page keeps a second field `other` holding `keep-me`; "main" is 253b15b7):

- **A page that moved the focus to another field when the field was first focused:** on main `hellokeep-me` was in `other`, the field kept `old`, and the call raised "entered 5 character(s) ... but the element did not change". Now the field is focused natively, found not to hold the focus, and nothing is sent: `other` stays `keep-me`.
- **A page that replaced the field with a new one after the second key:** on main the call returned `True` with the successor holding `llohe` (or `llo` in `other`, or `llo` lost). Now it stops after the second key and raises `'#tb' was replaced by the page after 2 of 5 key presses`, with `llo` sent nowhere and the selector never resolved again.
- **A page that replaced the field on `keydown`:** on main all of `hello` went to `other` (`hellokeep-me`) and the call raised "did not change". Now it raises the "replaced after 1 of 5" sentence.
- **A page that replaces the field after every key (a re-rendering framework input):** on main the call returned `True` and the successor held `olleh` (every key landed at the front of a new node). This is the changed behaviour: it now stops on the second key with the "replaced by the page after 1 of N" sentence and the field holds the one character that went to it. A call that used to type by accident now fails; the CHANGELOG line above says so, and a caller that must type into such a field should type into a stable parent, set the value with `execute_script`, or `paste_text` once the field has settled.
- **A page that replaced the `focus` method:** on main the text went to the other field and the call raised; now it returns `True` with `hello` in the field and `keep-me` in `other` (the focus is Chrome's `DOM.focus`, which a page cannot replace).
- **Enter and later lines:** a page that replaced the field on the Enter key, or between two lines, used to type the next line into the successor (`cdab`); now it stops after the keys that went out (`'#tb' was replaced by the page after 3 of 5`) and nothing is sent twice.

What changed in the code:

- **One hook, one home.** `text_entry.Entry.before_key` is passed as `type_characters(..., before_key=...)`, the hook T-24632 gave the sealed login, with its signature unchanged. Before EVERY key (a character, an Enter, the one `Input.insertText` of `paste_text`) it runs `DOM.focus` and then a native read of the held focus (`element_focus`, new): `element_focus.focus` / `element_focus.holds` are used by the login too, whose private copies of the held-focus script and of the `DOM.focus` call are gone (its sentences and behaviour are unchanged). A contenteditable child inside the focused editing host counts as held, because Chrome answers `DOM.focus` of such a child "Element is not focusable" and the host keeps the focus, but only while the caret is inside that child: with the caret in a sibling the keys would land there (measured: `#b` became `bbX` when `#a` was named), so the call refuses with the "did not take the page's focus" sentence instead. `type_characters` can no longer be called without a hook (its page-world `element.focus()` branch is gone) and `element_resolution.read_current` lost its unused `focus=` parameter.
- **Re-resolve only before the first key.** A field that left the page before any key went out is re-resolved by the caller's original selector (`element_resolution.retry_detached`, the bounded retry) and is focused, checked and only then cleared and typed into. The old node is never cleared. The rule for a successor is exactly this: it must be a NEW node (the backend node ids of every element the selector matched when the call began are recorded, and none of them can be a successor: a re-mounted field is a new node, a field that was already on the page is not) AND look like the field it replaces (same tag, `type`, `name` and `id`, read natively). `type_text(".f")` on two inputs, where the page removes the first and the selector then names the second, used to type into the second (`two == "pw"`, `True`), and still did when the two had one look (a fingerprint cannot tell identical fields apart); both now raise the "left the page, or the page replaced it" sentence. Once any key is out, nothing is typed into anything re-resolved: a departure raises. The one re-resolve after the last key only reads (below).
- **Two truthful sentences.** "left the page, or the page replaced it" (`ElementDisconnected`) and "did not take the page's focus (another element ...)" (`NotHeldError`; for a control Chrome refuses to focus, such as a disabled one, it adds Chrome's own reason and says it may be disabled or hidden). Neither carries the typed text. The old behaviour for a disabled field was to send every key to the page and report that the text "did not change".
- **The key that moved the focus, and the last key.** The hook used to focus the field first and then ask, so the focus a key's own handler had taken was handed back and the loss was hidden: with `keydown` moving the focus to another field, `type_text("#tb", "s3cret")` put `s3cret` into the other field and reported a read-only or disabled control; with the handler on `h` only it returned `True` with `other == "hkeep-me"`, `tb == "ello"`; on the last `o` it returned `True` with `other == "okeep-me"`; an Enter that moved the focus returned `True` with `other == "
"`. Now, once a key is out, the node is asked BEFORE it is focused again, and once more after the last key of every text step and Enter (and after the one insert of `paste_text`): at most ONE key's text can be elsewhere in a call (a page that moves the focus away and gives it back within one key is found from where the text went: T-24804, the entry above this one, which also names the pages that still hide it), then the call stops and says "no longer held the focus after N of M ... number N may have reached another element" (the sentence no longer claims the field holds what was sent). A field replaced by the LAST key now raises "replaced by the page after N of N" instead of being read back through its successor and answering `True`, unless the selector's current match is a new node (the rule above) that looks like the field, holds the focus, and holds EXACTLY the baseline plus the text: a framework re-mount that keeps the focus and carries the value over (STEALTH-CHROME-DEVTOOLS-MCP-FQ) is still read back through the successor, for `type_text` and `paste_text` alike. A clone focused on the last key that holds `ohell` or `hell` for `hello` (it took the key at the wrong place, or the key was cancelled) used to answer `True`, as did another matching field that was already on the page and was focused (`search == "o"`); both raise now. After an Enter a node that is gone is a submit when nothing that takes typed text holds the focus (no element, the body, a heading, a link, any element that is not an input, a textarea, a select, a frame, an object, an embed or editable content, read natively in the isolated world through open shadow roots) or when the selector names such a new node that holds it. The first version of this rule accepted only the body or no element, and a single-page-app submit that removes the form and focuses an `<h1 tabindex="-1">` or an `<a>` raised "replaced by the page after 6 of 6 ... may have reached another field" after exactly one submit (a caller retries and submits twice); both answer `True` now with one submit. A textarea whose Enter replaced it and focused ANOTHER textarea used to answer `True` with `other == "\n"` and still raises. The sealed login's own hook (`login_frames.before_key`) is unchanged here: it still focuses first and asks second, and the login keeps that open path (T-24804).
- **Cost.** Two native reads and one `DOM.focus` per key after the first, instead of one read: on one machine, in one session, run back to back, with no delay (slope between 100- and 500-character calls, median of 7): 1.91 ms/char on main 253b15b7, 5.61 on the previous version of this fix (1fde75c6) and 4.97 now (the run-to-run spread between runs of the same code is about 0.5 ms/char; earlier sessions measured main at 1.70 and 1.89). At `delay_ms=50` (slope between 20- and 80-character calls, median of 5): 61.48 on main, 61.51 on 1fde75c6 and 61.52 now, where the timer dominates.
- **Tests.** 55 real-Chrome cases (`tests/test_e2e_text_entry_replaced_field.py`; 53 since T-24804 retired the two known-limit ones) and 15 hermetic ones (`tests/test_text_entry_replaced_field.py`). The 4 added for the third review (19403301): the submit that focuses a heading and the one that focuses a link fail on 19403301 ("replaced by the page after 6 of 6") and answer `True` with one submit here, the same submit that leaves the focus on the body is the control (passes on both), and the masked field re-mounted on the last key fails on 19403301 on the old sentence and here on its own; the Enter that replaces the field and focuses another textarea (already in the file) still raises. The 8 added for the second review (1fde75c6): 9 of the 12 cases about it fail on 1fde75c6 (the caret sentence, the other form's field, two clones, the identical fields, the Enter that replaces and focuses another, the every-key known limit) and all pass here; the 3 that pass there are controls (a child holding the caret, for `type_text` and `paste_text`, and the one-key known limit). The first 27 real-Chrome cases: 24 fail on main 253b15b7 and all pass here (the 3 that pass on main are two ordinary fields and the contenteditable guard). The 16 added for the review of 3a97aca2: 9 fail on 3a97aca2 and all pass here (the 7 that pass on it are controls: a submitting Enter, a successor that looks the same, the editing host and a child holding the caret). In `tests/test_type_text_verification.py` a field replaced by the last key is read back through its successor only when the successor holds the focus; with an unfocused successor, or none, the tests now expect the raise.
- **Known limits of the successor rule.** (1) A masked field the page re-mounts on the LAST key fails safe: with a phone mask that re-mounts after the fifth digit, `type_text("#ph", "51455")` leaves the successor holding `(514) 55`, which is not the baseline plus the text, so the call raises "replaced by the page after 5 of 5 ... the field that replaced it holds the focus but its content could not be confirmed as the text that was sent" (on the previous commit the sentence said the text "may have reached another field", which was not true of this case; it is its own sentence now, and the call still raises). A caller should read the field back, or type into it once it has settled. (2) A page-built replacement that is a new node, looks like the field, holds the focus and holds exactly the typed text is accepted: nothing tells it from a framework re-mount that carried the value over, so a page that builds a decoy with the text already in it is read as that re-mount.
- **What the check after an Enter does not see.** (1) It looks at what holds the focus once the field is gone. A page script that moves the focus during the Enter's own `keydown` to a `<button>` gets that button clicked by the Enter, and to an input inside a CLOSED shadow root gets that input's form submitted; both return `True` and neither is detected. A button is deliberately not treated as an editor, because a submit that opens a dialog and focuses its button is ordinary, and a closed root hides its focused element. A page can do either itself. (2) After a real submit (one submit) the call still fails with the "replaced ... may have reached another field" sentence when the page's handler focuses another textarea or input, reveals and focuses an iframe, or turns on `designMode`: it is the same ambiguity as an Enter that went elsewhere, so it fails safe. A caller should check the page before retrying a submit. (3) An element with `role=textbox` and no `contenteditable` is not counted as an editor, because nothing can be typed into it.
- **Does not stop.** A page timer that fires between the check and the key (T-24787). A page that moves the focus away on `keydown` and gives it back before the next check is no longer in this list: T-24804 (the entry above) found it from where the text went.

### Two integration nodes failed on the 2.1.74 macOS gate: both were the test, neither the product (T-24920)

`integration (macOS/ARM64)` failed 2 of 597 on attempt 1 and passed on the same tree before and after. No product file changed.

- **`test_a_dropped_click_is_clicked_again_at_once[recaptcha-v2]`: test.** The three presses were 544.952, 545.469 and 552.101 s (`time.monotonic()`), so 0.517 s and 6.632 s apart, not milliseconds: the dropped first click, the one quick retry, and then the retry timer's click `RETRY_AFTER` (6 s) after the retry, because Google's verdict had not come by then (the same run's speed node saw a token 6417 ms after the checkbox was ready, about 5.5 s after its click, under `RETRY_AFTER`; the dropped-click node records no verdict time, so a late verdict is the most likely cause here, not a measured one: a state read running past `STATE_WAIT` would also let the retry timer click). That is the monitor doing what it is for, and it never clicks twice within one `DROPPED_AFTER` (a mutation that lets the quick retry repeat is caught by the new unit pin: 3 presses 0.12 s apart). The node counted `len(pressed) == 2`, which held the provider to a verdict inside 6 s. It now asserts what it is about, through `tests/captcha_timeline.assert_one_quick_retry`: the retry within 1.5 s of the drop and no further click sooner than `RETRY_AFTER` after the one before. Pinned without a browser in `test_captcha_clicker.py` (a fake tab whose busy mark ends before the verdict) and `test_captcha_timeline.py` (the gate's own three times accepted, a second quick click refused). Not reproduced on Windows in 25 runs of the old node (25 passed, 0 failed); reproduced once the verdict was made late (real Chrome, `RETRY_AFTER` 1 s, state reads failing after the retry): 3 of 3 runs clicked a third time, which the old count fails and the new assertion accepts.
- **`test_a_page_cannot_load_the_endpoint_by_itself`: test.** The test's script created an iframe at the DevTools port and then called `window.open` of it in the same `execute_script`; the guard blanks the page holding the blocked frame (`debug_port_guard._leave_endpoint`), and when that lands before the script returns, Chrome answers "Inspected target navigated or closed" and the tool reports `NAVIGATED_UNDER_SCRIPT`. The tool is right (the page did navigate while the script ran, and it says so); the test asked a page to navigate itself and read in the same breath. Reproduced on Windows: the old script failed 5 of 30 in isolation, the old test file 4 of 30 as run (the gate saw 1 of 1). The test now starts the iframe and popup from a timer like its navigation case, waits for the page to be `about:blank` instead of sleeping 1.5 s, and re-reads (pure reads only) across a navigation the guard is still making. The same assertions, plus one: the page must be blanked within 10 s (with `_leave_endpoint` disabled the old test passed and the new one fails "never blanked"). With the timer alone the test still failed 2 of 57 runs (the fixed 1.5 s sleep's read landed inside the guard's own navigation); with the waiting too: 0 of 60 runs, and 7 of 7 whole-file runs green.
- **The 2.1.75 gate's macOS integration job then failed the same way twice more, one node per run, both the test (T-24920).** `test_a_shared_session_that_exits_is_relaunched_under_the_same_id` found no "exited unexpectedly" line: it waited for the pid to vanish, while `check_once` discards by the asyncio process's `returncode`, which a loop callback sets after it (inferred from the log; on Windows a modelled lag reproduces the failure on the old test, 1 of 1, and the new wait passes 3 of 3), so the relaunch came a round later; it now also waits for `process_exit.browser_is_alive` to be False. `test_the_monitor_clicks_the_widget_fast[turnstile]` counted a retry: the first click (220 ms after ready, 1.1 px from the one that passed, 14 ms of page hold) did nothing and the 1.5 s retry timer's click came at 1813 ms. A Turnstile whose first click is lost is now held to its first click under the 1 s budget and its retry to 1.5 s plus two sweeps (measured 1594 ms; a 3 s timer or a mis-aimed retry still fails, unit-pinned in `test_captcha_timeline.py`); other kinds keep the old rule.

### The sealed login keeps checking the field while it types the secret (T-24632)

`type_gate` judged the page once, before the first character, and the typing then focused the field with `element.focus()` before each character and asked nothing else. Measured in a real headless Chrome on Windows, on one machine (the login's own 30 ms key delay, an 18-character fake password, a page that acts after the third character, 6 sealed logins per page, a local server on `127.0.0.1` and `localhost` that records what each page saw):

- **A page that replaced the field's `focus` method got the rest of the secret.** After the third character `field.focus = () => other.focus()`: all 15 characters after it reached `other`, in 6 of 6 logins, whether `other` was a field in an iframe on another host or a field of the page itself. The login ended `needs_user` / `typing_failed`, after the characters had gone. The refocus was nodriver's `element.focus()`, which runs in the page's world.
- **A page that took the focus when it was given back did the same.** With the field blurred after each character and a `focus` handler that moves the focus to an iframe field on another host, 15 characters reached it in 5 of 6 logins; with a timer 0 ms later, in 3 of 6; to a field of the page itself by timer, 4 characters in 3 of 6.
- **A page that moved on sent nothing, and the login ended as an error.** A navigation of the page to another host (with or without a focused field there), to another page of the same host with a focused field, or of the field's own frame to another host: in 24 of 24 logins no character reached the new page (the refocus raised), but the raise was a raw protocol error, so the login ended as `error`, with no cause and no next step.

Now every character is typed after `DOM.focus` (the browser's own command, which no script of the page can replace) and a native read that the field is still connected and the focused element of its tree. Any doubt (a field the page replaced or removed, a field whose document is gone, a read that fails, a focus the page took) stops the typing before the next key and ends the login as a refusal with the cause `form_unreadable` and the next step `stealthy login try LABEL --watch`. What was typed is cleared first: the field typed into is emptied natively in its own world (whatever the page did to its `type` or defined as its `value`; the username used to be cleared in the page's world, and a page with a `value` of its own kept it), then every password field. The sentence says what is known and no more, in the typing and at Enter alike: `what had been typed of the password was cleared (the page can put it back) and nothing was submitted` when the field is still in its page and read back empty, or the page that held it is gone, and `what had been typed of the password could not be confirmed cleared, and nothing was submitted` otherwise, which includes a field the page replaced (the native clear empties the detached original, and its replacement may hold the characters: measured, a replaced `type=text` password field and a replaced username field each held 3 characters after the refusal). The refusal at Enter used to say `the password was cleared and nothing was submitted` whatever happened: on a page that re-fills the field every millisecond and sends to another host, 18 of 18 characters were back right after it. A refusal then reads `the sign-in form could not be read to check where it sends what is typed, so what had been typed of the password was cleared (the page can put it back) and nothing was submitted; try again, or watch it`. A focus the page took says `the page moved the focus off the password field` instead, and a field the page replaced (a framework's re-render with a clone) or removed says `the page replaced or removed the password field`. The read-back of what was typed ends the same way for a field the page left.

With the same pages (same machine, 6 logins each): the replaced `focus` types the whole password into its own field in 6 of 6 logins and nothing reaches the other field; the page that takes the focus in its `focus` event stops after 3 characters in 6 of 6, and nothing reaches the other field; the 24 navigations end `refused` / `form_unreadable` in 24 of 24, with the same 3 characters typed (the others never sent); the timer pages sent nothing to the other host or field in 12 logins, though a timer that fires between the check and the key is not stopped. None of this is claimed for pages other than those measured.

- **Cost.** One more native read per character: 3.1 to 4.3 ms per character with no delay (a 60-character field, median of 5), and no change at the login's 30 ms delay (45.9 and 45.7 ms per character, timer granularity).
- **What it does not stop.** A page timer that fires between the check and the key (the same limit as before Enter, T-24787). A `keydown` handler on the field that moves the focus to another field of the SAME page was the second open path when this was written (T-24804: Chrome delivers the key's text to whatever holds the focus after `keydown`, and the next `DOM.focus` gives it back, so every check passed; measured then: 15 of the 18 characters landed in the page's own other field in 3 of 3 logins, which ended `needs_user` / `typing_failed`); it is closed by the T-24804 entry above, which judges each character by where its text landed. A handler that moved the focus into an iframe of another host got no key and no input (3 of 3 logins, and in the pinning test), and nothing was posted to another host. A script of the allowed host can read the field anyway. The host is not read again per character: `type_gate` judged it once, and the check right before Enter reads the form from the field's current document.
- **Unchanged.** `text_entry.type_characters` takes a `before_key` hook that the sealed login passed first; since T-24641 `type_text` and `paste_text` pass theirs through the same parameter (`type_characters` can no longer be called without one).

## 2.1.74

### The closed-pipe test hung on Windows Python 3.13.18 because the test never drained its child's stderr (T-24808)

The release gate's `unit-tests (Windows/X64 py3.13)` cell failed twice (run 47533380410, attempts 1 and 2; Python 3.13.18) on `test_a_real_closed_pipe_ends_the_child_with_exit_0_and_a_silent_stderr`: `TimeoutExpired` after 60 s, the only failure of 10086 tests. The Python 3.11 cells of ordinary PRs passed it. The test, not the proxy, was what hung: it ran its child with `stderr=subprocess.PIPE` and read the pipe only after `wait`, and a Windows pipe holds 4096 bytes. The unwrapped ("loud") child's traceback is 3672 bytes on 3.11.14 and 4074 on 3.13.18 here (the length also follows the install paths), so on the runner it was longer than the pipe and the child blocked inside `traceback.print` for ever. Reproduced with Python 3.13.18 and the locked dependencies by installing the project under a longer directory: the old test fails the same way (`wait` at line 283), the new one passes.

- **Test-only fix; no product code changed.** The child's stderr now goes to a file, the wait stays bounded at 60 s, and a child still running then is killed and reported by name with its threads (`faulthandler`, written by the child 5 s earlier). A second test pins the volume (64 KiB of stderr before the traceback).
- **The product was measured and is not affected.** The real stdio proxy, started with an isolated state directory on a port of its own, whose client closes its stdout and then its stdin, exits 0 with nothing on stderr on 3.11.14, 3.13.11 and 3.13.18 (3 runs each; the write failing on the closed pipe was observed in every run).

### A program on the backend's port is named, and the proxy moves to a new port (T-24097)

Since 2.1.72 a client sends the bearer token only to a listener that has proved itself, but the readiness probe and the heartbeat ignored a refused proof and asked the listener, without the token, whether it was ready. A program on the recorded port that answered 200 to everything was therefore reported alive: the proxy settled into refusing it and backing off on that port, for ever, instead of starting a backend elsewhere. One that spoke garbage or reset the connection made the start wait run its whole deadline and end with a bare "did not become ready". No token went to any of them.

- **A listener that answered the proof with something that is not this user's proof is a stranger.** That means a body that is not the proof, or an encoded or oversized one, from a listener that is not our backend refusing us either. A probe or heartbeat now reports it as `stranger` (not alive, not reusable) and the reuse gate stops waiting for it, so the proxy picks a new port and starts a backend there. A listener that sends bytes that are not HTTP is not named `stranger` by a probe or a heartbeat: the second request they make fails before a verdict is judged, so both still report it `dead`; only the readiness wait names it, after its 5 s grace, as "answered with bytes that are not HTTP". Our backend's own 401 still means alive and refusing us (a token rotated under it), a backend from before the proof route is judged as before, and a program that mimics one is not told apart (it is never sent the token).
- **A slow answer is never a stranger.** A proof that does not finish, a listener that never answers, resets, or closes the connection is no verdict about whose it is (a backend at full CPU and a dying one look like these): nothing is condemned or evicted for it. The wait now ends naming what it saw: "answered too slowly", "dropped the connection without answering", or "answered with bytes that are not HTTP" (that one ends after the 5 s grace, not at the deadline), each with the port and `stealthy restart`, which starts a backend on a free port. A dropped connection is no refusal: the proxy's queued calls keep waiting through the heal retry delay as before, and only the readiness wait's ending names it.
- **Nothing is terminated for it.** The only kill acts on a process identified as one of our backends, so a stranger is left serving; the registry entry for its port is replaced like a dead backend's, unless that backend still owns live browsers.
- **Eviction says what it did.** `evicting the backend on port N: it is not reusable...` was logged even when nothing listened there (a first start in an empty state directory) and nothing was terminated. It is now `asked the backend on port N to stop` (warning) only when a backend of ours was found and sent the stop (a refusal by the OS is then logged as `could not stop our backend pid P on port N`), else `nothing to evict on port N` (info).
- **Not done:** `stealthy status` still shows such a port as "wedged" (no new status word; `stealthy doctor` already says "held by a NON-stealth process"), and a program that mimics a backend from before the proof route is still reported alive.
- **Pinned** in `tests/test_squatter_verdict.py` against real loopback listeners (answers 200 to everything, garbage, reset, silent, a backend that proves itself, a slow one, a rotated one, two older shapes).

### A proof ticket is good only for the listener it was made for (T-24164)

`backend_trust.vouch` returns a ticket to the caller that proved a listener, and `token_headers(url, ticket)` turns it into the bearer token for that caller's request. The documentation said a ticket cannot go to another listener, but that held only because every client passes the ticket with the URL it proved: a review ran a ticket proved for listener A with a request for listener B and got the token. No client does this, so nothing was sent anywhere it should not have been; the guarantee now lives in the ticket.

- **A ticket gives the token only to a request for its own listener.** The listener is its host and port: the host name in lower case, and the port, which is the scheme's default (80 for `http`, 443 for `https`) when none is written; nothing else is compared. `127.0.0.1`, `localhost` and `[::1]` are therefore three listeners, because a name can resolve to several addresses and the proof (and the process it named) was for the one that was dialled; a request that spells the listener another way proves it again. A request for another listener, for a URL with no address, or from a ticket made for none gets no token. A refused use does not spend a single-use ticket.
- **A proof covers one request, and any same-origin redirect of it, never another origin.** A readiness probe sends an `initialize` and then a `DELETE` that ends the throwaway session it made; on a machine where the OS cannot name the listener's process (an older backend on macOS) both used to ride on one proof, though the documentation said one proof is for one request. The `DELETE` now proves the listener again before it carries the token (one more loopback round trip there; where a process is remembered it is one more look at that process).
- **Not changed:** `stealthy`'s session client proves the listener once before it connects, and its first request then proves again where nothing can be remembered, so that client makes one proof more than it needs on those machines; handing the proof to its first request means changing the transport function the tests replace, which is not worth the one round trip.
- **Pinned** in `tests/test_ticket_binding.py` (the other-listener case against two real loopback listeners, the spellings case by case, the unspent ticket, the probe's two requests) and by the changed expectation in `tests/test_backend_trust.py`.

### A client leaving no longer reports "Error in standalone SSE writer" to Sentry (T-23931)

When a client's session ended (a client's DELETE such as the stdio proxy exiting, or the backend shutting down), the MCP SDK logged `Error in standalone SSE writer` at ERROR with an `anyio.ClosedResourceError` because the stream it was writing had just been closed. Nothing had failed, but each one became a Sentry event (about 1,650 on 2.1.68 to 2.1.70). That one record, matched by logger, message and exception type, is no longer sent; the SDK still writes it to the backend's stderr as before, and every other error from the same logger still is.

### A disposable clone whose browser no longer answers its DevTools port is closed, not probed and reported for hours (T-23932)

The health loop probes every disposable clone. A clone whose DevTools port refused the connection was probed every 120 seconds with `ConnectionRefusedError at connect` and re-reported as `FrozenCloneError ... still unresponsive` every 30 minutes with no end, while the backend kept listing it and never removed it: Sentry issue STEALTH-CHROME-DEVTOOLS-MCP-GA shows clones at 1544 minutes and 695 rounds on 2.1.68 (Chrome does not close its DevTools port while it runs).

- **A disposable clone is now closed** (the same way the `close_instance` tool closes it, which also removes its clone directory) in either of two cases, each over probes that ALL had their connection refused: at least 3 probed rounds, once its recorded pid is no longer running or is no longer the process that was started; or at least 3 probed rounds whose first and latest are 20 minutes or more apart, whatever its recorded pid says, but only if the backend's own connection to that browser also fails (a browser it can still talk to stays open). Time in which no probe ran counts toward the 20 minutes. It is then not probed or reported again. A pass, or any failure that is not that exact refusal (a connect timeout, another connect error), restarts the count.
- **Unchanged:** a clone that times out (frozen, port open) keeps the capture and the repeating `still unresponsive` line; a pid that cannot be asked about is not treated as gone. A named session, `default`, `fleet`, a clone with a legacy pid record and one with no record are never closed by this.

### The stdio proxy exits quietly when its client has gone (T-23933)

When Claude Code (or any client) exited, the proxy's last write to it failed with `BrokenPipeError: [Errno 32] Broken pipe`, and the failure left the proxy as an `ExceptionGroup` that nothing caught. A person who ran the proxy in a terminal saw a traceback and exit code 1; the proxy also reported it to Sentry as an error (626 events on 2.1.68, STEALTH-CHROME-DEVTOOLS-MCP-FA).

- **The client leaving is now a normal end.** The proxy ends with exit code 0, no traceback and nothing on stderr, and reports nothing.
- **Only that one event is quiet.** The test is the error AND where it came from: a `BrokenPipeError` out of the proxy's own stdout writer. A broken pipe from anywhere else, a `ConnectionResetError`, and a group that holds the broken pipe together with any other failure still surface as before.
- **On Windows** the same event is a bare `OSError` with `EINVAL` (measured on a real closed pipe), and is handled the same way there only.
- **Internal.** `embedded/reader_gone.py` is now the one definition of "the reader of stdout left" and of pointing stdout at the null device afterwards; `stealthy`'s exit 141 path uses it too, so the CLI and the proxy cannot disagree.

### One tab whose scan never answers no longer holds the captcha auto-click back by more than a sweep (T-24024)

The captcha monitor scans each tab in a task of its own, but a sweep waited for ALL the scans it had started, up to `SWEEP_WAIT` (1 s), and the loop then slept a whole interval (0.25 s) on top. So when one tab's scan did not answer (a tab Chrome was creating or closing), every other tab went unscanned for 1.25 s: a widget that appeared on the healthy tab right after that sweep began was not even seen until 1.25 s later, then waited its first-click age (0.15 s for hCaptcha, 0.3 s for reCAPTCHA) and the press. The module's own docstring said a stuck tab "holds up no other tab"; it did, for a second. A sweep now waits at most ONE interval for its scans (`SWEEP_WAIT` still caps it for intervals above 1 s), and the loop counts that wait as its sleep, so a stuck scan costs the other tabs nothing beyond the interval they would have waited anyway. `interval_seconds` now means what the tool says, the time from one sweep's start to the next: a sweep that waited the whole interval for a slow scan is followed at once, not an interval later. Two things follow from the same change, both pinned: a scan that ends after its sweep stopped waiting is taken off the books by the next sweep before it starts new ones, so a slow but healthy tab is rescanned at `ceil(scan time / interval) * interval`, which is never later than the old `scan time + interval` (arithmetic; measured 0.8 s against 1.0 s for a 0.6 s scan at a 0.4 s interval); the dropped-click check the scan sets while it is still running now wakes the loop, which used to sleep through it when the scan outlived its sweep's wait. The press, the first-click ages and the retry timers are unchanged.

- **Seen in CI:** the Linux integration job's `test_the_monitor_clicks_the_widget_fast[hcaptcha]` failed at 1083 ms (publish run 47073770481 attempt 1, v2.1.71) and 1032 ms (PR 441) against its 1 s budget, with 0 ms of page hold; both timelines show one scan "raised CancelledError after 1251-1252 ms" in the sweep before the widget appeared, and the next sweep's scan 1.25 s after the previous one began. The same job passed on the PR run of the same commit. With a tab whose scan never answers listed for the first 1.3 s (run on Windows, 6 runs each): before 797-1027 ms from ready to click, after 98-368 ms. Not reproduced: why that tab's scan hung on Linux. Not changed: the 1 s budget.
- **Pinned** by tests in `tests/test_captcha_clicker.py::TestMonitor`, at the real `SWEEP_WAIT` (the older stuck-tab test shrinks it to 50 ms, which hid this): a healthy tab's widget is seen one sweep after a stuck scan began (0.52 s at a 0.5 s interval; 1.03 s if the sleep still follows the wait, 1.5 s before); a scan of 0.6 s at a 0.4 s interval is rescanned after 0.8 s (1.0 s before, 1.24 s with the wait alone shortened); the dropped-click retry on a page whose mouse events take 0.15 s comes 0.55 s after the first press (0.56 s before, 1.03 s with the wait alone shortened). On a page answering every call in 20 ms the retry measured 0.71-0.72 s here against 0.78-0.79 s before, but another machine measured 0.785 s median and 0.843 s worst for an earlier revision of the same code: the retry is not later than before within measurement noise, not by a guarantee. Also pinned: the loop wakes for a dropped-click check noted by a scan that outlived its sweep; a widget a newer scan of the same tab has just recorded is not forgotten on an older scan's answer (two Turnstiles on one tab with slow mouse events are pressed once each); a monitor stopped under one event loop runs under the next.

### Finding a sign-in form no longer presses a form's "Sign in" submit button (T-24029)

Looking for a sign-in form from a site's home page follows the likeliest "sign in" link or button. A page that showed a form of required fields with a "Sign in" submit button, and no recognised sign-in form, had that submit button pressed as if it were a menu button: the page then showed Chrome's "Please fill out this field" bubble on its empty field and could not be walked on. Measured on a local page in a real Chrome (an `invalid` event on the empty required field).

- **A submit control is no longer pressed when it would submit a form that holds a password field or an empty required field.** Those are the forms where the press sends what a person was to fill in, or that the browser turns back with its bubble. The press is judged by the control the browser would activate: the element itself when it is a form control (a submit input inside a label is judged as itself), else the nearest enclosing `<button>`, else the control a `<label>` points at (so a `<span>` inside a submit button, or inside a label of a submit input, counts). That control is refused when it is a `<button>` of type submit (the default, which an unknown type is too) or an `<input type=submit>` or `type=image`, in a form by nesting or by `form=`. One definition of a submit control now serves this rule, the choice of the likelier password field and the form's action.
- **Unchanged.** Links with an http(s) target are navigated to, never clicked, and a link inside a submit button or label is followed as any link (the browser activates the link, not the button around it). A `javascript:` link is still pressed, whatever surrounds it, and if its script submits a form that is not stopped. A button of type `button`, a menu button outside any form, and a submit control of a form with no password field and no empty required field (Rails' `button_to`, an ASP.NET page whose one form holds only optional boxes) are pressed as before.
- **A stated trade-off.** A form whose only fields are optional (an email box that is not required, for example) is pressed through its "Sign in" submit as before: it sends an empty email and Chrome shows no bubble for it. A required email box is refused, as the empty required field it is.
- **A page that offers "Sign in" only through a refused control still counts as offering to sign in** when the walk asks whether a sign-in worked, so it is not mistaken for a signed-in page.
- **This does not explain github.com.** There, discovery follows one link (a navigation) to `/login` and presses nothing. The page's own script already checks the validity of its autofocused, empty username field as it loads (an `invalid` event with no click, key or submit, seen with a plain navigation and no discovery at all), so what showed the bubble on `https://github.com/login` is not established.

### Two documents no longer name a stale tool count (T-24029)

`CLAUDE.md` told a contributor to update "the `100` in the docs" and `CONTRIBUTING.md` to move "the `97` in the root docs" while the registry serves 102 tools in 14 sections (every other document already said so). No test saw them: the count tests look for "N tools", "N sections" and a few fixed phrasings, and neither sentence has those words. Both sentences now name no number, and a new test reads a backticked number before "in the docs" and a number word before "modules" against the registry.

### The sealed login checks, before typing and again before Enter, where the first request goes (T-24770)

Before typing a password, and again right before Enter, the sealed login asks where the form around the field submits to, and refuses when that is not a host the login allows. It covers the FIRST request only (see "What this does not stop" below). It named the wrong destination for two page shapes, so a password could be typed into a form whose Enter sent it to a host the login does not allow, and a field named like a member of the form made it answer nothing at all. Measured in a real Chrome against a local server that records where each request went.

- **A form's default button can sit outside it.** A submit button outside the form and tied to it with `form=` is the form's own, and when it is the first one in the page Enter clicks it. The check read only the buttons written inside the form, so it named the form's own `action` while Chrome sent the request to that button's `formaction`. It now reads the buttons the form owns.
- **A button written inside a form can belong to another.** A nested `<button form=other>` (or one whose `form=` names no form) is not the form's button. The check took it for the form's first button and named its `formaction`, while Chrome used the form's own button. It now ignores buttons the form does not own.
- **Same answer for the choice of the likelier password field.** A page with several password fields now prefers the one whose form has a visible submit button of its own (one outside the form, tied by `form=`, counts; one that another form owns does not). It is the same single definition of a submit control and of the form's controls.
- **Where Chrome sends nothing.** When the default button is disabled, Chrome's Enter posts nothing; the check names that button's destination anyway, since a page that enables it later would send there, and never a later button's.
- **A field named like a member of its form hid the form's action.** A form is an object whose members a field of the same name shadows: with `<input name=action>` in it (or `id=action`, or tied to it from outside by `form=`) the page's `form.action` was that field, the check read no destination and took it for "no form", and allowed typing while Enter sent the password to the form's real action. The action is now read through the browser's own definition, which also follows an absent or empty `action` (the page's own address) and a `<base href>`.
- **A destination that cannot be read is refused.** The check answered "no form" for a script that failed, a frame with nothing to read, a field that had gone and an answer that was not a URL. Only the page saying the field is in no form means that now; anything else refuses, with "the form's action could not be read".
- **A field named `parentElement` froze the page.** The search for a usable field climbs from it to the top of the page and read each ancestor's `parentElement`; for a form with such a field that was the field, whose parent is the form, and the climb never ended. Fields named `getAttribute`, `inert` or `getBoundingClientRect` made the script throw so that the form read as absent. The climb and the form's `elements` are now read through the browser's own definitions. The check moved to its own module, `login_form_action.py`.
- **The check judges the field that is typed into.** It used to pick "the first password field" again from scratch, so on a page whose fields change order between the two picks (a button that blinks) the gate could judge a form that sends to an allowed host while the keys went to a form that did not (measured in review: 10, 2 and 1 times in 120 at three blink speeds, outside the sealed tab). It now reads the very field the search returned.
- **Asked again right before Enter, on the same field, at both steps.** A script that adds a default button on the first typed character (a form that was fine when it was checked) sent the typed password where the first check never looked; the username of a first step, whose Enter was not checked at all, went the same way. The checked field is now focused again (Enter goes to whatever has focus, so a script that handed the focus to a button of another form used to get the key), with the browser's own focus command rather than the field's `focus()` method, which a page can replace, and the form is read again. In the same read the checked field is asked whether it still holds the focus; if the page moved it (from a focus handler, a microtask or a timer that fired in time), the login refuses as below, cause `form_unreadable`, and clears what was typed. If the page has gone (the field no longer belongs to a document), that is an unreadable form too, not an error with no cause. If it no longer sends to a host the login allows, what was typed is cleared (every password field, or the username field), nothing is submitted, and the login stops with the same refusal as before typing, saying `the password was cleared and nothing was submitted` (`the username ...` at the first step).
- **A refusal at Enter no longer says nothing was typed.** The explanations of the causes `host_not_allowed` and `form_unreadable` ended "so nothing was typed", which is false when the refusal comes right before Enter (the text was typed, then cleared). They now say `so nothing was submitted (nothing was typed, or what was typed was cleared)`, and the trace note of a refusal at Enter reads `cleared, not submitted: ...` instead of `not typed: ...`.
- **An unreadable form is not "the wrong host".** A refusal because the form could not be read to check its destination is its own cause, `form_unreadable` (next step: `stealthy login try LABEL --watch`), no longer filed under `host_not_allowed`.
- **An alert that is a form no longer blinds the probe.** A `[role=alert]` element can be a form whose fields are named like members the script read off it (`getClientRects`, `getAttribute`, `innerText`...); the script threw and the probe answered "no sign-in form" for the whole page. Those reads, and the bounding box and the label and title of a listed control, now go through the browser's own definitions.
- **What this does not stop.** The check covers the first request only: a `307` or `308` redirect from an allowed host to another host makes Chrome post the body again there, and it is not read. A script running on an allowed page can read what is typed, and can change the form after the check; the check before Enter closes only the window between the typing and the key, not a page that waits for the key itself, and not the allowed host's own code. The field is focused natively and checked to still hold the focus right before the key, but the check and the key are two separate messages to the browser: a page script (a timer, for one) can still move the focus in the instant between them, and Enter then goes to wherever it moved. That is the same class of script that can read the typed text anyway. The focus-to-key time was measured at about 3 ms; a page whose timer lands in it (a 20 ms timer re-armed at every focus, which the typing's last refocus leaves pending, does so most of the time) still sent the password to the other host in 4 to 8 of 12 sealed logins across four batches (6 of 12 before this change), 3 to 4 were refused and the rest submitted to the right place. Those rates were measured once, on Windows with a headless Chrome, on one machine; they are not a general rate and other machines will differ. `tests/test_login_flow.py` prints the counts and pins only what does not depend on timing: a login that was refused never sent anything to the other host, and none ends in an error.
- **Unchanged.** A button's `formmethod` and `formtarget` do not change where the request goes, and the check never read them. A password field tied to a form from outside it with `form=` is judged by that form.

### A proxy's username and password are percent-decoded once, then sent (T-24630)

A proxy URL carries its username and password percent-encoded, and a value with `@`, `:`, `/` or `%` in it can only be written that way. The forwarder that signs in to the upstream proxy sent the text as written, so `us%40er` reached the proxy as `us%40er` and the sign-in failed with a string nobody typed. Found by reading the code; measured now against loopback stand-in proxies built from sockets (what each received is what the tests assert). No real proxy was used.

- **Both paths decode.** The HTTP Basic header and the SOCKS5 username/password message (RFC 1929) carry the decoded text: `us%40er` goes upstream as `us@er` and `p%3Aa%2Fss%25` as `p:a/ss%`. The decode is `urllib.parse.unquote`, once, in `proxy_utils.decode_userinfo`: a `+` stays a `+`, `%2540` becomes `%40` (never `@`), a `%` that starts no escape (`100%zz`) stays as written, and credentials with no escapes are sent unchanged. **A literal `%` followed by two hex digits must now be written `%25`**: a password written as `ab%41` used to be sent as `ab%41` and is now sent as `abA`.
- **Lengths count bytes.** Credentials go upstream UTF-8 encoded, as Basic always did. The SOCKS5 message wrote the number of characters, not bytes, in front of each field, so a credential with a non-ASCII character reached the proxy truncated with a wrong length byte; it now counts bytes.
- **Refused, naming the rule and never the value** (at spawn as a caller error, before any profile exists, and by the forwarder if built directly): a decoded value that is not UTF-8 (`%ff`; it is not replaced with U+FFFD); a SOCKS5 username or password that is not 1 to 255 bytes once decoded (before, a longer one failed with `'B' format requires 0 <= number <= 255` in the backend log when the first connection was made, after the browser had started); an HTTP username that contains `:` once decoded (Basic joins the two with a colon and a proxy splits at the first, so it would sign in as another name).
- **Parsed config.** `ProxyConfig.username` and `.password` are the decoded values too. Nothing sends them: the forwarder parses the URL itself, and the launch path reads only whether they are set.
- **No log line carries a credential.** A run through both forwarders, including an upstream that refuses the login, was captured at DEBUG: neither the encoded nor the decoded value appears in any record or in the debug logger's memory.
- **Documented** in the `proxy` argument of `spawn_browser`, which is the tool's schema: a username or password containing `/`, `?` or `#` is written percent-encoded, a literal `%` as `%25`; `@` and `:` in a password work either way, a `:` in a username must be `%3A` (measured with `urlsplit`).
- **Pinned** in `tests/test_proxy_forwarder_credentials.py` against `FakeHttpProxyUpstream` and `FakeSocks5Upstream` (`tests/fakes_proxy.py`): 32 cases, 25 of them failing on the previous code.

### One unreadable browser process no longer holds a whole cleanup sweep back in silence (T-24672)

On macOS (arm64) one CI run in seven that were checked failed `TestOverCapSweepPreservesLiveAndLegacyProfiles::test_sweep_spares_running_clone_and_legacy_profile`: the idle disposable clone was still there after the cap sweep. **The cause of that failure is not confirmed**: no log of it names a process, and it has not been reproduced. The mechanism found by reading the code is that the check "may a browser hold this directory" also asks whether ANY browser-named process on the machine has a command line that cannot be read (`psutil.AccessDenied`: another user's or an elevated Chrome, or a helper in the middle of starting or exiting), and then answers "maybe" for EVERY directory, so the cap sweep, the stale-clone reaper and the trash re-check each skipped their victim without a word. Whether that is what happened on that runner is not known. The change below is made regardless, because the behaviour it fixes is real.

- **A refusal is read a second time.** When the question is about one directory, a browser process whose command line was refused is read once more after 0.1 s. If it is gone by then (a zombie counts as gone), or it can be read and names another `--user-data-dir`, it no longer holds that directory back. **Everything else still keeps the directory:** a process that is still refused, one that answers an empty command line (a live Chrome does while its launcher `exec`s), one that fails in any other way, and one that can now be read and has THIS directory open. Nothing is assumed safe because the process belongs to the same user: an elevated or protected process of your own stays unreadable for good.
- **The reason is visible.** One INFO line per process and verdict per sweep (so at most two: cleared for one directory, kept for another) names the pid, the process name and the directory it held back (or no longer holds back), and never a command line: `kept idle-clone: browser process pid 7001 (Google Chrome Helper) still cannot be read, so it is not ruled out as the holder`, or `browser process pid 7001 (Google Chrome Helper) is gone on a second read, so it no longer holds back idle-clone`. If a CI run fails the same way again, the log says which.
- **What a sweep waits is bounded.** The storage sweep (`run_storage_sweep`, and the cap sweep on its own) pays at most ONE 0.1 s pause, however many directories and processes there are; a profile cleanup on close is one scope whatever its retries (its five attempts pay one pause and write one line per verdict, not five), and a failed spawn's clone, which asks once, pays at most one. Closing a browser and then finalizing it are two cleanups, so that pair can pay two pauses. With no browser process refused, nothing is waited and nothing is logged.
- **Not changed:** which directories are disposable. `master`, `master-snapshot`, `default`, `fleet`, every named session and every directory a browser holds are never taken, in any case, and the reap paths are untouched. Every other place that asked the question gets the same answer: the stale-clone reaper, the trash re-check, a failed spawn's clone, a closing browser's profile, the startup recovery and its stale temp-profile sweep, the deferred-delete retry, `kill-orphans`' profile cleanup and `stealthy cleanup --apply`; the recovery loop, the temp-profile sweep, the deferred retry and each profile cleanup's retry loop open one scope each, so each pays one pause. `profile_lock`'s own per-profile check of a directory's process tree and the seed copy do not ask it and are not changed.
- **Pinned** in `tests/test_unreadable_browser_sweep.py` over a faked process table built from psutil's own exceptions: gone and readable-elsewhere reclaim the clone with one line, still-refused / empty argv / other failure / readable-on-the-directory keep it, one pause per sweep, one line per pid, the trash re-check, the reaper and the close path, and the held clone, the seeds, `fleet` and a named session byte-identical afterwards. Nothing was run on macOS.

## 2.1.73

### A proxy scheme is checked at the tool call, not per connection (T-23747)

`spawn_browser(proxy=...)` used to accept any scheme (`ftp://`, `bogus://`). With credentials, an unknown scheme failed on the first request, and `socks4://` with credentials failed on every connection, because the local forwarder that carries credentials speaks SOCKS5 only. Both are now refused at the tool call.

- **Accepted:** `http://`, `https://`, `socks4://` (without credentials), `socks5://`, `socks://` and `socks5h://`; a bare `host:port` is `http://`. `socks://` and `socks5h://` reach Chrome as `socks5://` (Chrome has no `socks5h` scheme, and its `socks` is SOCKS5), both direct and through the credential forwarder.
- **Refused:** `socks4a://` and any other scheme: `Unsupported proxy scheme bogus:// - accepted schemes are http://, https://, socks4://, socks5://, socks://, socks5h://`. `socks4://user:pass@host:port`: `socks4:// proxy with a username and password is not supported: the local forwarder that carries credentials speaks SOCKS5 only. Use socks5:// for an authenticated SOCKS proxy, or socks4:// without credentials`. A URL with an `@` past the host part (`http://user:pw/x@host:80`, which used to turn the username and password into a host and port) is refused too.
- **A bad proxy is a caller error** (`CallerError`), raised before any profile clone is created and without the spawn failure hint.
- **Error text no longer contains the proxy's credentials**; the missing-port and half-credential messages used to echo the whole URL.

### A login that names only its site is typed on the hosts a person recorded, not on any subdomain it lands on (T-23723)

2.1.71 let a site-only login (`stealthy vault add amazon.ca`) be typed on a subdomain the tab reached by a redirect from the site. That rule cannot see an open redirector on the site whose target is opaque (a token the site resolves server-side): `amazon.ca/redirect?t=<opaque>` could send the tab to `anything.amazon.ca`, and a password would be typed there, on a subdomain that belongs to someone else on a shared-hosting site. The rule is removed. A password is now typed only on the site, `www.<site>` and the hosts a PERSON recorded for the login; no host joins while a login runs, including a login an agent triggers.

- **`stealthy vault add SITE` looks at the sign-in once, with you there, and writes down what it used.** With the vault unlocked in a backend of this release, the backend opens a browser, walks from `https://SITE/` to the sign-in form (the same walk a login makes, three steps at most; it follows a sign-in link to any host of the site, which a login does not) and types NOTHING. The browser is a copy of your signed-in profile, so for a site you are already signed in to it may show no form: when the site's own pages offered no form, link or button, `add` says that this can be the reason, and stores the site and `www.<site>`. When the page went to another domain's host (`en.wikipedia.org` signs in on `auth.wikimedia.org`) it names that host and says a login for the site needs its sign-in page given with `--login-url`; for any other reason (a search that timed out) it says nothing more. Before it asks for the username and password the CLI prints what that sign-in used, for example `sign-in hosts of amazon.ca: amazon.ca, www.amazon.ca, accounts.amazon.ca (its form is on accounts.amazon.ca)`; once the entry is written it prints `added amazon` and then `it may be typed on https://amazon.ca/, https://www.amazon.ca/, https://accounts.amazon.ca/ only`. A host that is not the site or `www.` gets a warning to check that the site itself runs it; a form that is shown or posts to another domain is named and NOT recorded, and so is a host name an entry cannot hold (Chrome keeps `_` in one), which `add` says it saw. The CLI checks every host again before it shows them and before it asks for the username, so nothing that would make the write refuse the entry is first met after you typed the password. The hosts are stored in the entry (`hosts`), so what you were shown is what is enforced. With no unlocked backend, no terminal (the passphrase route) or no form found, the login is stored with the site and `www.<site>` and `add` says which commands record more. The walk is a new backend route, `POST /_stealth/vault/discover`, behind the bearer token and not an MCP tool (no MCP tool is added), so an agent cannot cause a host to be recorded. The route that adds a login without the passphrase also refuses a recorded host that is not of the site.
- **`stealthy login pin LABEL`** does the same walk for a login that already exists and ADDS what it found to the entry's hosts (it never removes one). A terminal, the passphrase and an unlocked backend are needed. `stealthy login edit LABEL --host HOST` sets hosts by hand for a login that names only its site (the site and `www.` always stay; `--site` forgets the hosts of the old site; `--login-url` makes it an exact-host login as before). `--host` REPLACES the recorded hosts, so every command the product prints for it names all the current hosts and then the new one (`stealthy login edit amazon --host amazon.ca --host www.amazon.ca --host HOST`), one function builds them all.
- **A login whose sign-in lands on a host nobody recorded stops and says which.** Nothing is typed. The result is `needs_user`, cause `host_not_allowed`, and `next` is the one command a person runs: `the sign-in is on accounts.amazon.ca, which this login does not allow (it may be typed on amazon.ca, www.amazon.ca only), so nothing was typed; if that is this site's own sign-in host, a person can run `stealthy login edit amazon --host amazon.ca --host www.amazon.ca --host accounts.amazon.ca``. The command names every current host because `--host` replaces the list. A sign-in LINK to a host of the site that is not recorded is reported the same way instead of ending `no sign-in form was found`, and so is a two-step sign-in whose PASSWORD step is on a host that is not allowed (it used to end `the page did not ask for a password after the username`): `the password step is on accounts.amazon.ca, which this login does not allow (...), so no password was typed; ...`. The walk types nothing, so it cannot record the host of a second step: a person adds it with `stealthy login edit`. A host of ANOTHER domain than a site-only login's (a form framed from, or a password step on, `login.other.test`) gets no ready-made command: the sentence says it is not a host of the site, that allowing it is a decision for a person, and shows the form of the command with `--host HOST` to fill in; `next` is then `stealthy login why LABEL`.
- **Existing site-only logins keep working and are upgraded on the next write.** An entry with no `hosts` is read as the site and `www.<site>`, exactly the gate it always started from, so it works as before when its sign-in is on `www.`; `stealthy login list` shows `hosts amazon.ca,www.amazon.ca` for it, and the first write to the vault (any `add`, `edit` or `remove`, or the backend's own write) stores those two explicitly. A login whose sign-in is on another host (`accounts.<site>`, which used to be admitted by the redirect rule) now ends `needs_user` with the command above; `stealthy login pin LABEL` records it. Logins with a sign-in page (`login_url`) are untouched. **There is no new vault format version**: `hosts` on a site-only entry is an optional key, as `login_url` and `hosts` already were, and the container's `v` is unchanged. Mixed releases, exactly: after any write by this release, a 2.1.72 CLI refuses `edit` and `remove` for every entry (naming the entry whose `hosts` it does not know) until it is upgraded; a 2.1.72 backend opens and lists the entry but ignores `hosts`, so its `login` of a site-only entry keeps the old automatic subdomain rule; and a 2.1.72 backend's `add` still writes (it validates only the entry it adds). Upgrade every release you run before relying on this.
- **A site is judged without its `www.`.** `www.github.io` and `www.co.uk` passed the public-suffix check although the gate drops `www.` and so would have admitted every `*.github.io` host; `vault_site.site_problem` now drops `www.` first, so the entry check, the add route, the discover route and the CLI all refuse them.
- **Internal.** `vault_site.SiteHosts`, `watch` and the redirect-chain reading are deleted (about 600 lines of tests with them); `vault_site.allow_command` (moved from `login_frames`, so the CLI can build the same command without importing the browser code) is the one builder of the edit command; `login_flow.ops`, `url_in` and `land` are public (the person's walk uses them); `login_flow.sealed` is the one place a sealed tab is begun, guarded and cleaned up (a login and the walk both use it); the launch guard moved to `login_launch.py` and the walk to `login_pin.py` for the 1000-line cap; `cli_login_try.reach` is the one way a CLI verb reaches a proved backend.

### The captcha speed test excuses the page's hold on a scan that was already running when the checkbox became ready (T-23748)

Test-only; no product code changed. The 2026-11-30 canary's macOS/ARM64 integration job failed 1 of 442 tests, `test_the_monitor_clicks_the_widget_fast[turnstile]`: the click came 1289 ms after the checkbox was ready against the 1 s budget (monitor scan 492 ms, then the page held a CDP read 500 ms). One failure in the canaries since 11-15; the next canary passed. `Timeline.held_ms` summed only calls that STARTED after the scan that found the widget ended, so the scan that was in flight at ready (the one the click waits on) was charged in full although it was the page's hold. It now takes `(ready_ms, until_ms)` and counts every call ending in that window, with a straddling call counted only for its part after ready and never above its excess over 25 ms. `first_seen_ms` is gone. The budget stays 1 s; a monitor that is slow outside CDP (age gate, interval, sleep) is still charged in full: a turnstile first-click age of 2 s run out of tree goes red (2172 ms, 0 ms excused). Not reproduced: the macOS runner load was not available; the 1289 ms shape is pinned in `tests/test_captcha_timeline.py` from the figures above.

### `select_option`, `upload_file` and `get_element_state` follow a control the page re-renders (T-23749)

`click_element` already re-resolves an element the page replaces between finding it and acting on it. These three did not, and the common outcome was worse than an error: when a framework re-renders a `<select>` or a file input, Chrome keeps answering for the removed node and takes the write on it, so `select_option` answered `selected_index: 2` and `upload_file` answered `attached: 1` while the select and the input the page actually showed were untouched. `get_element_state` answered `left the page after it was resolved` for an element that was still there under the same selector.

- **Each tool asks the page whether the element is still in the document before it writes, and finds the current one if it is not.** The re-resolve has the same bound and settle as `click_element`'s. If the element keeps leaving, the error says it left before anything was selected, attached or read (it used to be Chrome's raw `No node with given id found`). An element that was removed and not replaced is waited for until the deadline (10 s by default) and then reported as not found, the same wait `click_element` gives. Measured in real Chrome on `#select-fidelity` (an id that matches one element), removed by the page after the tool resolved it: `click_element` 10.36 s, `Failed to click element: Element not found: #select-fidelity`; `select_option` 10.37 s, `Failed to select option: Select element not found: #select-fidelity`; `get_element_state` 10.30 s, `Failed to get element state: Element not found: #select-fidelity`. (`upload_file` takes the same path and says `File input not found: <selector>`; that wording was not measured.)
- **`select_option` asks and writes in one step, and never writes twice.** The page script that selects the option first checks that the control is still in the document and, if it is not, answers so without writing; only then is the control looked up again. Once the write has been made it is never repeated: when the page's own `change` handler replaces the control (a list that re-sorts on change, an action select that re-renders at its placeholder, a dependent dropdown re-rendered with other options, a control re-rendered with its value kept), the answer is what the write read back, and the page's handler ran once.
- **`upload_file` never attaches twice, and tells a page that took the files from one that did not.** It re-resolves only until the files have gone in. Chrome fires a trusted `input` and `change` on the input when they land; a listener the tool arms on `window` for them (the click path's probe) hears them only if the input was in a document. So an input that the page's own `change` handler replaces after taking the files (the usual component shape, with an empty input put back or with the files carried over) is answered as the upload that worked: `attached` and `multiple` are what the input held when the page heard it (never what was asked, so two files to an input without `multiple` still fail with `sent 2 file(s) ... holds 1`), the record says `replaced: true` and `total_bytes` is `null`. `replaced` is always present (`false` when the input was read normally). If the files landed on an input the page had already replaced, nothing heard them and the call fails with `the element left the page after the files had been sent to it ... the send was not repeated`: listeners on that input may have heard them, so they are not sent again, and the tool does not report them as attached. Under a page that re-renders the input every 40 ms, a share of uploads end in that refusal (the page heard none of them); across four runs of 100 the split varied (93/7, 87/13, 88/12 attached/refused) and no run produced a false answer. The probe is disposed on every path, including a send Chrome refuses, a read of it that finds the node dropped and a cancellation, through the frame's world rather than the node.
- **`get_element_state` re-reads an element the page replaced while its box was being read.** The box read failing now asks whether the element is still in the document: a departure is read again on the successor, and a connected element is read once more (its layout can lag a fresh insertion: 13 of 900 reads under churn failed once and worked at once) before "no layout box" is reported. Under the same churn some reads are refused with `left the page after it was resolved` (three re-resolves, all replaced again); the splits measured were 91/9 and 100/0 per 100, and none answered for the wrong element. Only a departure replaces the box error: a connectivity read that itself fails leaves the original `no layout box` answer.
- `type_text`, `paste_text` and `wait_for_element` are unchanged: typed text is never sent again, and `wait_for_element` already polls for the element anew.

## 2.1.72

### A cloner aspect that cannot find its element now fails instead of returning an error record (T-19644)

`extract_element_structure`, `extract_element_events` and `extract_element_assets` (and their `_to_file` forms) used to answer a selector that matched nothing with a normal result, `{"error": "Element not found"}`, and the `_to_file` tools wrote that record to disk and reported a save. They now raise a tool error, `Element not found: <selector>`, and `extract_element_styles` now names the selector too, so all five aspects raise `Element not found: <selector>`, as the DOM tools do. `extract_element_animations` raised already; its message now names the selector too (`Element not found: #hero`, was `Element not found`).

- A caller that tested the result for an `error` key must catch the tool error instead. The complete-clone tools still embed one failing aspect as `{"error": "..."}` under its own key and keep the other aspects; that record's shape is unchanged, and its text now ends with the selector (`Element not found: #hero`).
- `extract_related_files` takes no selector and its script has no not-found guard, so it is unchanged in practice; it reads its answer through the same code and would raise on an error record.

### The bearer token goes only to a backend that has proved itself (T-23694)

- **Every client proves the listener before its first token-carrying request.** The vault key and passwords were already sent only after the HMAC listener proof, but the bearer token (full MCP and vault-route access) went to a RECORDED port before any proof: the readiness probes, the heartbeat, the stdio proxy's bridge, `stealthy call`, and the call and poll connections of `stealthy login try`. A local process that bound a dead recorded port collected it from the first probe. Now `embedded/backend_trust.py` runs `backend_token.prove` (the one decision, which the vault paths still call before every request) and remembers which PROCESS the listener was; the token goes out only while that process still has the port open for listening on the address dialled, asked of the process at every use (a backend closes its socket well before its process exits, so a live pid is not enough, and a recycled pid or an OS error withholds it). A proof that does not verify, and a listener with no proof route (HTTP 404: from before 2.1.71, or not ours), is refused with the proof's sentence (port, what it answered, `stealthy restart`) and nothing is sent. The stdio proxy answers the client's queued calls with that sentence as an MCP error, `stealthy call` exits 3, and the cold-start poll gives up on a listener that keeps refusing after 5 s.
- **The backend says which process it is, inside the proof.** A backend from 2.1.72 adds its pid to the proof response, signed under the proof secret for the port and the nonce, so the client asks THAT process whether it listens (works for an account's own processes on Linux, macOS and Windows) and does not depend on the machine-wide table, which macOS denies to an account that is not root. A backend from before it says no pid: then the table must name exactly one listener on the dialled address, and where it cannot (macOS) every use is proved first, and the proof is a single-use `Ticket` returned to the caller that made it (stored nowhere, so a request that is cancelled or fails before it is sent takes its grant with it). Nothing is sent on an earlier proof, and a backend that proves itself is never refused for the OS's silence. At each use the check asks the one remembered process whether it still listens on the dialled address; it does not look for other listeners then.
- **Only a listener that can receive our connection counts.** A process bound to `[::1]:P` beside the backend on `127.0.0.1:P` made every proof a refusal (and, after 120 s, the 401 rule evicted a healthy backend). Only the dialled IP and the wildcard count now; one on the dialled address that the OS will not name is refused.
- **A port nobody listens on is waited for, not refused.** The first version refused a cold start: the proof answers "no secret" before any network when the state directory has no `backend.proof` yet, and that sentence ended the stdio proxy's readiness wait at once (on Linux CI: 218 refusals, every real-backend test red). Nobody listening is now a connection that cannot be made, which the wait retries; and the readiness wait gives a refusal a 5 s grace (a registry record or a replaced backend settling) before giving up on the listener, caps each proof at what is left of its deadline, and says so when the listener was too slow to prove itself. Nothing is sent to it meanwhile, and a refusal inside the grace no longer drops the record of the backend the proxy launched, so that backend's early exit is still heard when the refusing listener goes away.
- **The proof has one total deadline** (5 s over connect, headers and every byte): a listener that dribbled one byte at a time used to hold a caller for up to 257 reads times the read timeout. Every backend client now ignores proxy settings in the environment, as the proof request already did.
- **A connection dropped mid-request keeps the launch record.** A listener that took the readiness poll's connection and reset it before answering was read as someone else's backend answering, which dropped the record of the backend this process launched, so the wait for a dead child ran to its deadline instead of ending at once.
- **Not fixed:** a stranger that takes the port between the OS check and a new connection can still receive that request; an old client talking to a new backend still sends its token unproven (DESIGN §2.10).

## 2.1.71

### `stealthy vault add amazon.ca`: a login by its site (T-22231)

- **A bare `add` asks one question.** `stealthy login add` with nothing given still ran the old flow (label, site, a sign-in page, and for an empty page "label of the login to sign in through"), and an owner who left the page empty and typed free text got `via must name a password entry` after the passphrase. It now asks ONE question, "site or sign-in page (amazon.ca or https://...)", read by the same rule as the first word on the command line; the label is made from the site as before and asked for only when it is taken (at a terminal, after the passphrase; a given `--label` that is taken, or no terminal, still refuses) or when no site can be made from the answer. There is no question about a sign-in page (discovery is the default; `--login-url` gives one) and none about another login: `--via` is the only way to a login that signs in through another. It is checked as far as the file allows before the passphrase (a label, not itself), and once the vault is open a login that does not exist says so with the ones that do: `no login named X; logins: a, b` (the password logins, the only ones `--via` can name). Order unchanged: refusals that need no secret, the passphrase, the username, the password. Without a terminal a bare `add` names what it needs (`SITE`, `--user`).

- **A site-only login that signed in no longer ends `needs_user`.** Found live on amazon.ca: the sign-in worked, and `login` still said the login page "does not show a signed-in session", because after a new session cookie it revisits the page the form was found on, and a sign-in link found by walking carries one-time parameters and shows its form (or an error) again even for a signed-in person. A form found by walking (a site-only login, or a login URL that showed no form and was walked from its host) is now confirmed on the page the walk STARTED from, `https://<site>/`: it is read as the walk read it, and `logged_in` needs the page to hold some controls, to show no sign-in form, and to offer no "sign in" in any wording ("sign in with Google" included; only a sign-out control is not an offer) for two seconds, so a header still being drawn is not taken for a signed-in one. A form or a sign-in offer still there, a page that left the site, one that never settled, or a blank one is `needs_user`: never a guessed `logged_in`. An entry whose own `login_url` shows the form is confirmed as before, by revisiting that URL; the same false negative could apply to a login URL with one-time parameters, which `stealthy login edit --login-url` can replace with the plain sign-in page.

- **`login` works in a plain `spawn_browser()` clone when the owner's profile has chrome://flags experiments on.** The gate refuses a vault login in a profile whose `Local State` lists `browser.enabled_labs_experiments` (they are command-line switches by another name), and a clone is copied from the seed, so an owner who had left three DBSC experiments on in the shared profile saw EVERY clone refuse. While a vault exists, a DISPOSABLE clone (an unnamed spawn) is now made without them: `browser.enabled_labs_experiments` and `browser.enabled_labs_experiments_origin_lists` are removed from the clone's copied `Local State` before Chrome starts (`profile_flags.drop_experiments`, called from the one place the clone is copied), so the browser really launches without them, and the spawn answer names what was dropped in `spawn_diagnostics.profile_selection.flags_dropped`. Without a vault nothing changes. The shared `default`, the seed, `fleet` and every NAMED session are never modified, and the gate still refuses them (and a clone, if Chrome writes the list back); its message now says the experiments are set in that profile itself and that a plain clone drops them while a vault exists. Tested against a seed on disk with the real selection code and the real gate.

- **`unlock`, `status`, `lock` and the re-key reach every backend.** `stealthy login unlock` used to hand the key to the ONE backend the client resolves, which on a desktop running several (an older release never stopped, one per build) could be a release the agent's session does not use. It now hands the key to every backend the registry records (the census `lock`, `destroy` and the caller-Python gate already use) and prints one line each: release, port, `unlocked` / `refused` / `unreachable`. A backend that refuses, is too old to have the vault routes or does not answer never stops the others; a dead one is not reported. The exit code is 0 only when a backend of this CLI's own release was unlocked (1 when only older ones took the key or none did; 3 when no backend is registered). The re-key after `add`, `edit` or `remove` goes to every backend that is currently unlocked, keeping each one's remaining time, and names any that did not take it. `status` lists every backend's lock state, and `lock` locks every backend. The caller-Python gate before the passphrase is unchanged: a backend that cannot vouch for itself still stops `unlock` (restart it).

- **`stealthy vault add` does not ask for the passphrase while the vault is unlocked.** At a terminal, when a backend of the CLI's own release holds the vault unlocked, a NEW login is sent to that backend over the existing authenticated local vault routes (`POST /_stealth/vault/add`), and the backend, which holds the key, writes the file; the CLI asks only for the username and the password and says so in one dim line (`vault is unlocked, no passphrase needed`). `--ask-passphrase` forces the old path. The route is add-only and holds to what a person with only the unlock may do: a label that exists is refused (never an overwrite), only a plain password login with the fields the CLI builds is taken (no provider, no `frozen`, no key), a locked, expired or tainted backend refuses, at most 256 logins, the reply carries no entry content and nothing sent is echoed, the password is masked from the moment it arrives, and the add is audited as made through the unlocked backend. The backend writes the vault file through ONE function that `freeze` and the add now share. `edit`, `remove`, `export`, `bind`, `destroy`, `init` and `add --via` still need the passphrase. With no terminal, no unlocked backend of this release, or any refusal, `add` asks for the passphrase exactly as before. A backend of another release is never asked.

- **Calm, coloured `stealthy vault` / `stealthy login` output.** Every verb prints its result in one line and at most one next-step line: `added amazon (amazon.ca)`, `unlocked 3 backends (1 login) until it exits` (one line per backend only when they differ, so a refused or unreachable one is still named), `created PATH` with one `next:` line. A failure is one red `error:` line and one line saying what to do, not a paragraph; every fact needed to act is kept, the explanation of the mechanism is not. `status` is a compact block (vault path, `vault mode: ON (some tools restricted; --verbose lists them)`, the second factor, one line per backend); the list of what vault mode restricts moved behind `status --verbose`, and a clean backend census no longer prints a line of its own (a problem still does). Colour goes through one module (`cli_style`): green for a result, red for `error:`, yellow for a warning or a refusal that needs an action, dim for detail, bold for a label, and only when the stream is a terminal, with `NO_COLOR` (any non-empty value) and `TERM=dumb` switching it off and, on Windows, virtual-terminal processing switched on first (plain text if the console refuses). Piped output is byte-identical to before apart from the wording. `NO_COLOR` and `TERM` are read through `Settings`, the one env home, and listed in `.env.example`. There is no `FORCE_COLOR`. The text of a backend's tool errors is unchanged.

- **Prompts echo `*`, passphrase first.** A secret typed at a terminal (the vault passphrase, its confirmation, a login's password) now shows one `*` per character, Backspace takes one back, and a paste is one `*` per character; the characters are never written. It is ONE helper (`secret_prompt.read_secret`, behind `cli_login._hidden`): `msvcrt.getwch` on Windows, termios raw mode restored in a `finally` elsewhere; arrow and function keys are dropped whole; Ctrl+C and Ctrl+D end as `getpass` did. Without a terminal (a pipe, `--password-stdin`) it is `getpass` exactly as before. `add` now asks for the vault passphrase FIRST and opens the vault with it, then asks for the username, then the password: a wrong passphrase or a taken label fails before anything else is typed, and every refusal that needs no secret (a bad site, a public suffix, a bad `--label`) comes before the passphrase prompt. `edit` already opened the vault before its password prompt and keeps that order.

- **A sign-in form inside an iframe is found, typed into, or explained.** Found live on a seller portal: `login` said `no username or password field was found on the page`, though the page's one iframe (another host) held the form. Reproduced with a two-host local page. A frame Chrome serves from another process is not in the tab's frame tree: any cross-site iframe is one (`--disable-features=IsolateOrigins,site-per-process` does not prevent it, measured on Chrome 158), and so is a sandboxed one without `allow-same-origin`, so the login read it as absent. Such a frame is now listed from the browser's targets (a direct child of the page only), attached to once, and read, focused (`DOM.focus`: the field's own `focus()` does not take in a sandboxed frame) and read back through its own session; the session is detached when the login ends. The type-time gate is unchanged and now applies to it: the frame's host, the page around it and the form's action must all be allowed. When the only form is in a frame whose host is NOT allowed the outcome is `needs_user` saying `the sign-in form is in a frame on HOST, which this login does not allow, so nothing was typed` with the exact command (`stealthy login edit LABEL --host <every current host> --host HOST`, or with `--login-url` for a login that names only its site: `--host` REPLACES the list, so the command names them all); nothing is widened automatically. The confirmation revisit probes the frames too, and a login page that stays put now says when it has frames that show no form. A form added to a frame late was already waited for (the existing wait polls every frame); that is now pinned.

- **A bot-trap input is never a field, and "no form found" says what was there.** A seller-portal sign-in document holds, beside its real email-first form, inputs a fraud vendor plants (`#_bcn_username`, `#_bcn_password`, `#_bcn_email`, off the screen). The old test for "visible" was a non-zero box, display and visibility, so a password box at `left:-9999px` was THE password field: reproduced, the login typed the email into the real field, found the (trap) password field already there, and typed the real password into it, then pressed Enter. An input now counts only when a person could use it: a box of at least 8 px, no `display:none`, `visibility`, `opacity` under 5 %, `aria-hidden` or `inert` on it or any ancestor, not `tabindex=-1`, not scrolled off the page or clipped out by a parent or by `clip` / `clip-path`, and the element at its centre is it, a part of it or its label. Of several password fields the `current-password` one, then the one whose form has a visible submit button, comes first. When nothing usable is found the `needs_user` detail ends `(looked at: the page on HOST: N input(s); a frame on HOST: N input(s); usable: 1 username; not usable: 2 offscreen)` (hosts and counts only, never a value, name or id; a frame whose host is not allowed is marked, a frame that could not be read says so). Pinned with pages for off-screen, opacity 0, a zero clip, 1 px, a zero-size wrapper, `aria-hidden`, `tabindex=-1` and a covered trap, and end to end in a real Chrome with the seller-portal shape in same-site, cross-site and sandboxed frames.

- **`stealthy login try LABEL --watch` signs a login in, in a window you can see, and keeps what it found.** For the times a login "just says needs_user". A terminal only, and the vault must already be unlocked (`stealthy login unlock` asks for the passphrase; this verb never does, and never sees the password). It spawns its own disposable headed browser, runs the ordinary `login` tool in it and prints each step as it happens, read from a new bearer-authenticated route `GET /_stealth/vault/trace?label=` (the scrubbed steps of the newest running login of that label, which its result carries anyway). On anything but a sign-in the window is LEFT OPEN on the last page the login reached (a fresh load of its scheme, host and path) and the verb prints how to close it; after a sign-in the browser is closed. It writes a debug bundle under `<state dir>/login-debug/<label>-<time>/` (owner-only): `trace.json` (outcome, cause, next, the sentence, every step) holds no secret and may be handed to an agent. With `--share` it also saves `first-page.jpg` and `last-page.jpg`: screenshots of a FRESH load, in the person's own tab, of the first and last page of the trace; nothing was typed there, and the sealed tab (where the credentials are typed) cannot be photographed by any tool, so a screenshot cannot carry a typed secret or a one-time code. Without `--share` no screenshot is written. Narration lines are the trace's own (`login_trace.head_of` / `facts_of`), one line per frame.

- **Every `login` answer names one cause and one command, and `stealthy login why` explains the last attempt.** `login` now returns `cause` (one of a closed set in `login_cause.CAUSES`: `no_form`, `host_not_allowed`, `page_unreachable`, `typing_failed`, `no_password_step`, `code_needed`, `password_rejected`, `not_confirmed`, `timed_out`, `frozen`, `unknown_login`, `vault_locked`, `browser_not_ready`, `signed_in`, `other`) and `next` (the one command to run; empty after a sign-in). A detail or a refusal that names no command ends with `; next: `...``; one that already names a command (the gate's `stealthy login edit LABEL --host ...`, which knows the host) keeps it. This replaces the old tail "`trace` lists each step ...". The cause comes from ONE table of rules over the outcome and the sentence (`login_cause._RULES`), pinned in `tests/test_login_cause.py` against the sentences the flows really say, so a reworded sentence that matches no rule is `other` (whose command is `stealthy login why LABEL`) and fails the test. The audit line keeps `cause`, `next` and the sentence (cut to 600 characters) beside the trace. New verb `stealthy login why [LABEL]`: no passphrase, no backend, no browser; it reads the audit log and prints the newest attempt (of LABEL, or any) as the outcome, the cause in words, what it said, the next command and every step the sealed tab took. The `login` tool's description and the tool_surface golden change with it, deliberately.

- **A sign-in page that shows an error on a clean profile's first visit is loaded a second time.** Measured on the real Newegg seller sign-in (`partner.newegg.com/euf/sellerportal/sign-in`): in a clean profile the FIRST load of the page is an error page (title `Error - EUF IDP`, no inputs, no frame) that sets the cookie the page needs, and the SECOND load of the same URL shows the real form (a frame on `secure.newegg.com`). It was not the sealed tab: an ordinary tab, a tab opened in front, one opened behind and the sealed one all got the error page first, and Page.navigate and Page.reload both got the form the second time. A login whose page shows no form and has not sent the browser on now loads the login URL once more (`RELOAD_WAIT_S`, 8 s) before it looks any further, so a new user's first sign-in no longer ends `no form found`; the trace says `loading the login page again`. A page that sent the browser elsewhere is not loaded again. The second load no longer waits for the first wait to run out (15 s, once, for every new user): when the page has been the current document for 3 s with no form and no frame (`login_settle.empty`, read from the browser's frame tree, generic: no site, no URL) it is loaded again at once and the trace says why (`reload: the first page had settled with no form and no frame after N ms ...`). A page with a frame keeps the whole wait, and the second wait is what is left of the first one's budget (never under `RELOAD_WAIT_S`), so a slow page that showed its form inside the old wait still does.

- **"No form found" says, per document, where it looked and when.** Each document in `(looked at: ...)` now carries its URL (scheme, host and path, never a query or fragment), its title (page text: scrubbed of the username and password and cut to 80 characters), how many seconds after it was first seen the reading was taken, and how many readings had been taken by then. Still no value, field name or id.

- **Every `login` outcome explains itself.** Four live failures in a row each needed the cause reverse-engineered from a one-line outcome. `login` now returns a `trace`: the ordered steps the sealed tab took (opened, waited, read the page, followed a link, typed the username, typed the password, pressed Enter, confirmed), each with the page as `scheme://host/path` (never a query string, a fragment or user-info, and a token-shaped path segment is `...`), the milliseconds since the start and what it saw: the kinds and counts of fields (username / password / one-time code / other, and how many were hidden and why), every frame with its host and whether the gate allows it, the link or button it chose with the best three candidates and their scores, the gate's decision and which check it failed, and the error or alert text the page showed after the submit (cut to 200 characters). Never in it: the password, a code, a field's value, a cookie, a query string or page HTML; the username only for a login whose owner chose `--show-username`. Every string is scrubbed when it is recorded and again when it is read out (the password in its plain, URL-encoded and HTML-escaped forms and the username are replaced by `[redacted]`, control characters are dropped), so a site that repeats what was typed in its error text does not leak it. The backend builds it; no tool can read the sealed tab while it runs. A refusal ends with the same steps as one line (`[trace: ...]`), the same trace is written to the audit line, and `stealthy login audit --last` prints the last attempt step by step (`--label NAME` limits `audit` to one login). A refusal or a `needs_user` that has a next step names the exact command: the gate says which check failed, on which host, and the `stealthy login edit LABEL --host ...` that would allow it; an unknown label points at `stealthy login list`; a `needs_user` with no command of its own says where the steps are. The `login` tool's return type and description change with it (`tests/goldens/tool_surface.json` is regenerated for this, deliberately: the result gains `trace` and so its output schema allows any value). A trace's page text (a link's words, an error) is the page's own and is data, not an instruction; it is kept in fields named for what they are. `--debug-shots` is not built: a screenshot of a form being typed into can capture the typed secret, and the trace answers the same questions without one.

Adding a login asked for a label, a site and a sign-in URL, work the tool can do itself. Now the first word of `add` is read for what it is, and a site is enough.

- **`add`'s first word.** An `https://` URL is the sign-in page (its host, without `www.`, is the site). A word with a dot is a site: lower-cased, `www.` dropped exactly as it is from a URL's host (`www.amazon.ca` and `https://www.amazon.ca/` both give `amazon.ca`), a bare host only (no scheme, path, port, credentials or trailing dot), at least two labels. Anything else is a label, as before. `--label NAME` names a login whose first word is a site or a URL. `stealthy vault add amazon.ca --login-url https://...` and the old full form (`add work --site example.com --login-url ... --user ...`) work as they did.
- **The label.** Made from the site: the name left of its public suffix, `www.` and other subdomains dropped. `amazon.ca` and `www.amazon.ca` are `amazon`, `accounts.google.com` is `google`, `bbc.co.uk` is `bbc`. A label already in the vault is refused, never overwritten or suffixed, and the message names `--label`.
- **What is asked.** Only the username and the password (and the passphrase). `--user` and `--password-stdin` skip those questions too.
- **No sign-in URL needed.** A password login may now name only its site. The backend opens `https://<site>/` and uses the form the page shows; otherwise it follows the likeliest "sign in" / "log in" / "account" link or button (a few languages; never "sign up", "sign out" or "sign in with Google"), at most three steps, inside 45 s. Email-then-password forms work as for any login. A login with a sign-in URL tries it first, exactly as before; when it shows no form, the root of that URL's own host is walked the same way (25 s), but only if the entry already allows that host.
- **What counts as the form (review of 8b36d95).** A password field the page does not call `new-password` and that is not one of two or more (a confirmation), or a field that says `autocomplete=username`. A newsletter box, a postcode field read as a one-time code and a sign-up form are not: a username-only page is taken only when no sign-in link is left to follow, and a one-time-code page is never taken from the home page. Typing a good password into a sign-up form is how a good login gets frozen as rejected.
- **Which links are followed.** An anchor only when its host is the site, `www.<site>` or the host of the page it is on, and the host gate allows it, and its host holds no `%`. A subdomain anyone can create (`attacker.medium.com`) is never reached by a link, however well its text ranks; a link host scraped from a page never widens the gate. A site whose sign-in link leads to `accounts.<site>` therefore ends `needs_user` and wants `--login-url`; a redirect from the site to `accounts.<site>` or `www.<site>` still works. An SVG `<a>` is read through its `href.baseVal`, so it is judged like any anchor and never pressed as a button. The origin is checked before anything is read from a page, so a redirect to another site is never probed. A step the browser refuses is a clean `ToolError`, not a traceback.
- **When nothing is found.** `login` returns the `needs_user` outcome, for a login with a sign-in URL and one with only a site alike, saying `no sign-in form was found on SITE (why)` and naming `stealthy login edit LABEL --login-url https://...`, which gives it the page. A `ToolError` stays for a refusal or a failure of the machinery.
- **Where the password may be typed.** A login with a sign-in URL: unchanged, the URL's host plus any `--host`, an exact match; no existing entry is widened. A login with only a site: `https` (port 443) pages of exactly `<site>` and `www.<site>`, plus a host the tab reaches by a server redirect or the site's own navigation from a page already on the gate and that is inside the site (a redirect to `accounts.<site>` joins; `evilamazon.ca` and `amazon.ca.evil.com` never do). A trailing-dot host (`amazon.ca.`) and a Unicode spelling of an IDN host are refused; sites are written as punycode. It is checked from the browser's frame tree before every field as before. The result and `stealthy login audit` say which host the form was found on.
- **Sites that are refused.** A public suffix or a shared-hosting parent, where every subdomain belongs to someone else (`co.uk`, `k12.ca.us`, `github.io`, `herokuapp.com`, `vercel.app`, `blogspot.com`, ...), and an IP address. The test is the Public Suffix List (ICANN and PRIVATE sections), vendored as package data (`embedded/data/public_suffix_list.dat`, fetched 2026-11-26 from publicsuffix.org, MPL-2.0 header kept, read with the wildcard and exception rules), so it is no longer a short partial list and adds no dependency. For those sites give `--login-url`, which keeps the exact-host rule. `stealthy login edit LABEL --site SITE` now prints where a site-only login may be typed after the change.
- `list_logins` and `stealthy vault list` show the site as before; a login with no hosts reads `any page of the site`. `edit --login-url` on such a login gives it the page and its host.
- **Vault files.** Same format and version. A vault opened by 2.1.70 or earlier still lists a site-only login, but its `login` of it fails as unexpected, and that release's `stealthy login add/edit/remove` refuse to write the vault, naming that login, until it is upgraded.
- Tested: the host gate, the suffix list, the label rule and the discovery order against scripted pages; the link reader, a link, a button and an off-site link in a real headless Chrome on local pages. Not tested: a real site's sign-in page.

## 2.1.70

### The login vault's key needs this OS account as well as the passphrase (T-22092)

Until now the vault key was scrypt(passphrase, salt), and the salt is in `vault.json`: anyone with a copy of the file could try passphrases offline on their own hardware. A new vault's key is now also made from 32 random bytes that the operating system keeps for your account, so a copy of the file cannot be opened on another machine or by another account, with or without the passphrase.

- **Where the second secret lives.** Windows: encrypted by DPAPI for your user, inside the vault file itself. macOS: the login keychain. Linux: the Secret Service keyring through `secret-tool`. It is tied to the OS account, not to hardware: changing RAM, a disk or a board changes nothing.
- **No key store, no second factor.** A Linux server without a Secret Service has nowhere to keep it. `init` then makes a passphrase-only vault, as before, and says so. A store is used only after it handed the new secret back.
- **`stealthy login bind`** ties an existing vault (any made before this release) to this account. The key changes, so every backend is locked and `unlock` is asked for again.
- **`stealthy login export FILE`** writes a passphrase-only copy. A tied vault is lost with the account's key store (a new machine, a new OS account, an OS reinstall, on Windows an administrator resetting your password), so make a copy before any of those; on the new machine put it at the vault path and run `bind`.
- `init` and `status` print one line saying which of the two a vault is; `status` also asks the store for the key and says when it is not there. A tied vault opened where its key is missing says so instead of "wrong passphrase", and a key store that is locked or not running is told apart from a missing key, so nobody replaces a vault that is fine. Copies of the file made before a `bind` still open with the passphrase alone. `destroy` removes the keychain or keyring item.
- `stealthy vault ...` is the same command as `stealthy login ...` (`stealthy vault unlock`, `stealthy vault status`); help and messages keep saying `login`.
- File format version 2 adds a `device` object to the header, authenticated with the ciphertext. Version 1 files are still read and written.
- Not covered: a program already running as you on this machine can ask the OS for the secret, as it could log the passphrase. The second factor is about copies of the file.
- Tested: DPAPI for real on Windows. The macOS and Linux command lines are checked against a stand-in, not run against a real keychain or keyring.

## 2.1.69

### `stealthy login` asks for what is missing, and `init` says less

- `stealthy login add` with nothing else now asks for the label, the site, the sign-in page (leave that empty to sign in through another login) and the username, then the vault passphrase and the password. Every visible question comes before the first hidden one. Flags still work and skip their question. `edit` and `remove` ask for the label.
- A typed label or sign-in page that cannot be stored is asked for again at once, not refused after the secrets were typed.
- Without a terminal nothing is asked: one refusal names everything missing (exit 2), before any passphrase prompt. This now includes `add` without `--user`, which used to read the username from stdin.
- `stealthy login init` printed every vault-mode restriction in full, 17 wrapped lines, before its prompt. It now names each one in a few words (built from the same list, so a new restriction cannot be left out), wrapped at 76 columns, and points at `stealthy login status` (each in full, once the vault exists) and `stealthy login destroy`. After creating the vault it says what to run next.
- The prompts say which secret they want: `vault passphrase:` and `password for LABEL:`.
- `stealthy login` alone prints its help instead of an argparse error.

### The DevTools-port guard says which page it closed and why (T-20441)

The first publish run of 2.1.68 (44876025032) failed one macOS integration test, 1 failed / 441 passed: in two of six browsers spawned together the guard logged "a page could not be guarded; closing it" and the tab `ensure_session_restore` had opened was gone. The same test passed on an identical tree in the run before and in the full rerun. Cause not established: the guard dropped Chrome's error text and its warning named neither the command nor the page.

- A refused guard command now carries Chrome's own message (first 200 characters).
- The "could not be guarded" warnings for a page and for a frame say where the target is and what each failed command said, a timeout included. One of Chrome's own pages is named (`chrome://settings`, `about:blank`); a site is named by its scheme alone, because a warning becomes a Sentry breadcrumb and a host says where a person was browsing.
- No change to what the guard does: a page it cannot guard is still closed.

### A second captcha retry test measured its own clock (PR 427, run 44897131916)

`test_a_retry_waits_for_its_kinds_delay` failed once on Windows unit py3.11, 1 failed / 8755 passed: two clicks 0.15 s apart read as under 0.14 s. It stamped each click at the mouse press, 50 ms after the monitor starts its retry timer; it now stamps where the timer starts, as its sibling has since 2.1.68. Test only. Not measured on the Windows runner.

## 2.1.68

### An argv that cannot be read on macOS is empty, not a `SystemError` (first full release-PR gate, run 44852628122)

The first complete run of the publish plan on a pull request failed two integration cells, each on one test (macOS 1 failed / 441 passed, Windows 1 failed / 480 passed).

- **macOS:** `psutil.Process.cmdline()` raised `SystemError` ("proc_cmdline returned a result with an exception set", psutil 7.2.2) inside a test helper that was waiting for a browser to leave. T-11618 fixed the same error for the process NAME; the argv reads were still open. `browser_cmdline.arguments` now answers empty for it, as it does for any argv it cannot read, and `unreadable_browsers`, `process_exit.browser_pid` and the stale-backend check in `cli_login` no longer let it out. The test helper `browsers_on` walks with the product's `named_processes` instead of asking psutil's generator for attributes.
- **Windows:** `test_the_kill_path_never_runs_against_a_live_browser` found Chrome still running when the close reached its kill path. The node took 17.5 s against 2.0 s in the previous run of the same cell. Cause not established: the test discarded what the close's wait had observed. Its failure now states how long the close took, the wait's own diagnostics line and the close's warnings. No product change: the 5 s grace is unchanged.

### The captcha speed test charges the monitor for its own delay, not for time the page held its CDP calls (v2.1.67 publish gate)

Test-only; no product code changed. 2.1.67 was tagged but never published: its gate failed on one macOS/ARM64 integration test (1 failed, 441 passed), `test_the_monitor_clicks_the_widget_fast[recaptcha-v2]`: one click (attempt 1) 1590 ms after the checkbox was ready, over the 1 s budget. The monitor's timeline (ms after ready): widget found by the scan ending at +49 (130 ms), state `idle` at +106, no press; the next scan took 781 ms (normally ~10 ms) and ended at +1141, state `idle` at +1242, press at +1243, click logged at +1590 (a press is ~75 ms on a healthy page); the following scan took 646 ms, then 5-43 ms.

- Why there was no press at +106 (`captcha_clicker.py`): by design. A reCAPTCHA frame is first clicked once it is `FIRST_CLICK_AGE` (0.3 s) old, counted from the scan that first saw it (`_Widget.first_seen`, `due_at`), because a click before the frame finished loading is dropped (the T-18116 measurements). `due_at` was +349, so `_scan_tab` recorded it in `_next_due` and the loop slept 243 ms (`_pause`). The scan that woke at ~+349 is the 781 ms one.
- Why a scan can take 781 ms: a scan is ~8 CDP calls awaited one after another (`Page.getFrameTree`, `Target.getTargets`, `Page.getLayoutMetrics`, then `DOM.getFrameOwner`, `DOM.getBoxModel`, `DOM.resolveNode`, `Runtime.callFunctionOn`, `Runtime.releaseObjectGroup` per frame), each bounded only by `SEND_TIMEOUT` (5 s), and the page's renderer answers them. Dividing the log's unit times by their call counts gives ~90 ms per CDP call (scan 781 ms / 8, the press without its 70 ms of sleeps ~280 ms / 3) against 1-30 ms healthy. Reproduced by simulating the cause: a test page that blocks its own main thread for 900 ms starting 300 ms after the checkbox is ready gives the same signature (scan 874-904 ms starting at the due time, press right after, click 1313-1322 ms, 2 of 2 runs, no CPU load). That the real runner's page was busy running the provider's script is inferred from that match, not observed.
- The budget cannot be met whenever the page is slow: about 15 CDP calls are in series between the widget being due and the click, so on top of the ~0.45 s the design needs (0.3 s age gate, the sweep granularity, a 75 ms press) every call has ~35 ms to spare before the 1 s is gone. No avoidable delay was found to remove: the only second sighting that skips a rescan would click on a geometry up to 0.3 s old (or re-measure with 5 of the 8 calls), and a click on the first idle sighting is the dropped click T-18116 fixed.
- Not reproduced naturally: 20 fresh pytest processes of this test pinned to 2 cores shared with one busy-loop process, before this change 165-522 ms (median 398), after 183-603 ms (median 379), 0 failures either way.
- The test now measures what the page held. `tests/captcha_timeline.py` times every CDP call the monitor makes (`captcha_clicker._send` and the isolated-world call of the state read) and sums, for calls after the widget was found, the part of each beyond 25 ms. The budget (still 1 s) is held against the click's delay minus that hold. The hold is recorded as `captcha_<kind>_held_ms`, warned about from 100 ms, and printed with the timeline in the failure. Only CDP time is excused: from the log's unit times the gate's 1590 ms click would have been charged ~0.8 s (an estimate, the per-call times were not logged), and the synthetic stall's 1313 ms click is charged 468 ms.
- Mutants, run out of tree by rebinding at pytest start against a temporary copy of the test with the stall knob (stall 0), each red: first-click age 1.2 s (1397 ms), a 1.5 s pause between sweeps (2573 ms), a 0.9 s sleep in the scan (1617 ms), 0.12 s added inside every CDP call (3708 ms, of which 1627 ms excused). Not caught: a regression that only makes the monitor's CDP calls slower, by less than the budget leaves, looks like a busy page.
- 8 new unit tests in `tests/test_captcha_timeline.py` pin the arithmetic, including the numbers of the failing gate.

### The fixture settle wait reloads a page whose own `app.js` was lost, and its failure says what the server saw (follow-up to T-4709)

Test-only. The 2.1.67 canary's Windows integration run failed 1 of 481 tests (`test_a_selection_that_works_reports_the_index_it_landed_on[index]`): the document was `complete`, the `app.js` tag was there, and the page's resource timing showed `/app.js` ended after 20 ms with `status` 0 and `size` 0 (`/styles.css`, requested 1 ms earlier, was 200). The page never retries a failed script, so `wait_fixture_ready` probed 141 times for 15 s and failed. The failure carried no server-side evidence: the fixture hit list kept only the FIRST 50 requests of the session-scoped server (`_FIXTURE_HITS_CAP`, never rotated) and the "never settled" message did not print it at all (only the release-gate journey did), so which of the three cases it was (never asked, asked and cancelled, served) could not be read from the log. Captured stderr of the failing node was empty, so the server raised nothing it did not swallow as a `ConnectionError`.

- The hit list now keeps the NEWEST 200 requests, each stamped with its wall-clock second, and `fixture_hits_report` places them on the page's own clock (`performance.timeOrigin`, now in the settle probe): `@+21ms GET /app.js HTTP/1.1 [reset]` reads against the resource entry `start: 21`. Both the "never settled" failure and the recovery warning print it.
- A `complete` document whose own `app.js` resource ended with `status` 0 and `size` 0 and that is not wired is reloaded (`location.reload()`), at most `FIXTURE_RELOADS` = 2 times; the same document still on screen right after the request is not counted again (`timeOrigin` is compared). A page whose `app.js` is slow (status 200, not yet wired) is not reloaded. A recovery always warns, naming the state that prompted the reload and what the server saw, so a recovered flake stays in the CI warnings; a page that never wires still fails, with the reload count in the message.
- Not established: why the fetch ended with no response. It was NOT reproduced: 0 of 100 fresh-browser first loads of `interactions.html` with the debug-port guard (`Fetch.enable` on every page, T-19366) and 0 of 100 with `debug_port_guard.protect` replaced by a no-op, run on 2 cores shared with 6 busy-loop processes, so this run cannot tell the guard from anything else (at the canary's 1-in-481 rate, 200 runs expect 0.4 failures). F-999 measured `Fetch.enable` alone aborting a page's own request (25/216 macOS runs against 0/216), so the guard is a candidate, unproven here. If the new warning names the same shape again, that is the lead; no product change was made.

### Two unit tests measured their own clock, not the product (third and fourth release-PR gate runs)

Two unit cells failed on one test each (macOS py3.11 1 failed / 8637 passed, Windows coverage 1 failed / 8740 passed), so the integration, transport, offline-stealth and install-smoke cells were skipped and the fixes from the second run have not run on GitHub yet. Test fixes only.

- `test_a_click_that_made_its_checkbox_busy_waits_out_the_retry` read a 0.4 s retry as 0.376 s, and as 0.370 s on the next run (44864412477) after a first fix that moved the stamp from the press's reply to its send. Measured locally (8 runs): the monitor starts its retry timer on the line before it calls `press`, `press` sleeps 50 ms between its move and its press, and that sleep ran 51 to 65 ms; the gap between the two timer starts was 0.401 to 0.414 s every time. The test now stamps where the timer starts. Not measured on the macOS runner itself.
- `test_a_ttl_is_applied` read `600.0000000000002` for a 600 s unlock: `(now + 600) - now` in floats, with a clock that had not ticked. The ceiling is now `600.001`.

### A release pull request runs the publish gate, and `flake-sweep` measures a test file's flake rate on all three OSes (CI only)

Four tags in a row (v2.1.63 to v2.1.66) failed their publish gate, each on a different intermittent test in a cell the pull-request gate never runs. A tag is never moved or deleted, so every one burned a version number.

- **A pull request whose merge commit changes `[project] version` in `pyproject.toml` against its base now runs the same plan a tag runs** (all three OSes, both artifacts), and its `release-evidence` aggregate owes every cell. The test is the parsed version, not the title or the branch name, so nothing a person can forget decides it; reformatting `pyproject.toml` does not raise the tier and a bump always does. Anything `tools/release_change.py` cannot establish (a checkout that is not a merge commit, a file that does not parse) fails closed to the full tier. An ordinary pull request keeps the reduced plan. `plan` and the aggregate both pass `--detect-release-change`, so the cells a run executes and the cells it owes cannot differ.
- **New `flake-sweep` workflow (`workflow_dispatch` only).** It runs chosen test files `repeat` times each (default 10), every run a fresh pytest process, on the gate's own Linux, Windows and macOS integration cells (or the `oses` you name), never stopping at the first failure. Each job's summary has a table of file, runs, failures and failing node ids; every run's log and junit file is in the `flake-sweep-<os>` artifact; the job is red when any run was red, when `deadline_minutes` cut the sweep short, or when the marker selected no test anywhere. The driver is `tools/flake_sweep.py`, tested without CI in `tests/test_flake_sweep.py`.
- Not established: neither change has run on GitHub yet. The workflow files parse and the logic is tested locally against a fake runner and a real merge commit, but the first release pull request and the first dispatched sweep are their first real runs.
- **The unit and coverage cells give each test a deadline (`--timeout=600 -o faulthandler_timeout=300`).** The first release pull request to run the publish plan (#426) had its Windows coverage cell cancelled at its 25-minute limit (the cell took 12 and 14 minutes in the two runs before), and a cancelled job serves no log, so the stalled test could not be named. `tests/exit_hang_watchdog.py` covers the last test and the exit, not a stall mid-run; this does. Which test stalled is not known.

## 2.1.67

2.1.66 was tagged but never published (its gate failed on one Windows integration test, below), so 2.1.67 is the first release on PyPI with everything in the 2.1.63 to 2.1.66 sections too.

### The 2.1.66 gate's one failure was a test waiting on the wrong mark (T-19366)

- `test_a_page_tool_with_no_tab_id_refuses_a_chrome_page_left_current` failed on Windows (`DID NOT RAISE ToolError`, line 276). It waited for `login_seal.any_sealing()`, which is true as soon as ANY target is marked; the keeper pass marks each Chrome-owned target when it reaches it, and on a loaded machine the omnibox popup's mark arrives first, so the call went through before THIS tab (the chrome:// page left current) was marked. Measured with the marks logged: in 4 of 31 fresh-process runs the first mark was another target's. The product answered correctly on every call once the tab's own mark was there (0 failures in 40 runs of the corrected test, against 1 in 40 of the old wait).
- Fix (test): it reads the left-current page's target id first and waits for `login_seal.is_sealed(instance, that id)`. The README and the design spec now say what an agent can do in the window: until the keeper pass reaches that page (one pass is 5 s, and measured up to 11 s on a loaded machine) a no-`tab_id` tool can still act on it, and another page's mark arriving first does not mean this one is sealed.

### Flakes found by running every login and vault test file 15 times under load (T-19366)

- **A login whose page navigated between "get the page's world" and "evaluate in it" died with a raw `ProtocolException: Cannot find context with specified id` (-32000).** A single-page login moving to its next step destroys the execution context under the read. `login_form._evaluate` now asks for the new document's world and tries again (3 tries, 0.1 s apart); a frame that still has none reads as absent, as a frame that went away already did. Any other protocol error is raised as before. Four unit tests, three red without the retry.
- **A stalled login now says where it stalled.** The `LoginTimedOutError` message ends with `(it was <step>)` (a fixed phrase per step, such as `waiting for the password step`; never a secret), and a page that "could not be loaded" carries Chrome's own `net::ERR_...` name. Both were guesses from a CI log before.
- **`test_a_cancelled_login_never_has_its_tab_open_while_the_seal_is_down` failed in 5 of 15 loaded runs** on its last assertions: the tab a cancelled login leaves is closed by a task of its own, which the test did not wait for, and its poll loop was bounded by a count of polls, not time. The product held the seal throughout (the point of the test); the test now waits for that task and polls for up to 60 s.
- **`test_a_timed_out_login_whose_tab_will_not_close_says_so` failed in 1 of 5 loaded runs** (`its tab is closed`, where it expected the note that the tab could not be closed): its 1.5 s login budget ended while the login's tab was still being opened (the message now says `it was opening its tab`), so there was no tab to refuse to close. The product was right (no tab, nothing left open); the test assumed the open takes under 1.5 s. Its budget is now 15 s and it asserts the login got past the open. Red without the fix when the open is delayed by 3 s (the old test fails at the same line as in the sweep), green with it.

## 2.1.66

2.1.65 was tagged but never published (its gate failed on Windows, below), so 2.1.66 is the first release on PyPI with everything in the 2.1.63, 2.1.64 and 2.1.65 sections too.

### A login whose page opens a popup on a key press stalled one time in twelve (T-19366)

- `test_nor_the_popup_its_page_opens` hung on macOS in the 2.1.64 gate and timed out on Windows in the canary (`LoginTimedOutError`, 120 s). It is a PRODUCT race, reproduced locally at 5 of 60 fresh-process logins (8 percent) and found by a stack dump at the stall: the login was inside `Input.dispatchKeyEvent` for the first key of the password, which the page's key handler answers with `window.open`.
- Cause: the popup of the login's tab is born paused (the guard's browser-wide auto-attach waits for the debugger) and the page that opened it waits inside `window.open` for it to exist. The login's popup handling closed the popup at once, racing the guard's own `Fetch.enable` and `Runtime.runIfWaitingForDebugger` on it. In every stalled run the guard's resume was ANSWERED after the close (the popup was resumed and closed in the middle of its creation); in every run that passed it was never answered (the popup died while paused). In the first case the opener never came back, the key press was never acknowledged and the login ran out of its budget.
- Fix: a popup of a login is closed only AFTER the guard has let it run (`login_seal.popup_released`, called by the guard after the resume; `login_seal.wait_popup_released`, waited for by `tab_open._close_popup`, bounded by `POPUP_RELEASE_WAIT_SECONDS`, 3 s, and skipped when no guard watches a browser). It stays sealed and hidden the whole time, as before. 0 of 102 stalled with the fix.
- Tests: a real-Chrome login whose password field opens a popup on each of its first ten keys (red without the fix in 5 of 6 runs; a tree that closes the popup at once fails it), plus unit tests for the close waiting for the release, the bounded wait, no wait without a guard, and the guard noting the release only for a login's own page after its resume.


### The unit-test and coverage CI jobs get 25 minutes, not 15 (T-19366)

- A full-gate run on this branch had its Windows coverage cell cancelled by the job's 15-minute limit with the last test at 100% (8,683 passed). The same cell took 13 min 40 s, 14 min 58 s and 14 min 31 s in the three runs before it: the suite had grown up to the limit. Workflow only; no test was removed or sped up.

### An interpreter crash in the test suite prints its stack again (T-19366)

- The 2.1.65 publish gate's Windows coverage cell (Python 3.12 with coverage) died twice with a bare `Segmentation fault`, exit 139, about 4,510 tests in, and no stack. Eleven local attempts did not reproduce the crash; its cause is not known.
- Why there was no stack (reproduced): two test fixtures repoint `faulthandler` at a log file and restored it with a bare `faulthandler.enable()`, which puts it on `sys.stderr`, at that moment pytest's capture file for the test. Every later crash wrote its stack into a file pytest throws away. They now restore it onto the real stderr (`exit_hang_watchdog.restore_faulthandler`). Test-only.

## 2.1.65

2.1.64 was tagged but never published (its gate failed on two login-vault integration tests, below), so 2.1.65 is the first release on PyPI with everything in the 2.1.63 and 2.1.64 sections too.

### Two login-vault integration tests failed the 2.1.64 publish gate (T-19366)

- **Windows (Chrome 156): a frame nested at the debug endpoint was left with its page on the endpoint's URL.** The guard blanked the holding page only when Chrome REPORTED the refused frame's URL as the endpoint's own. The endpoint document is refused either way (`Fetch.failRequest` on the frame's `Document` request, 12 of 12 local runs, so no endpoint content loads or runs and nothing can be read from it), but on the publish runner the refused frame is evidently reported as `chrome-error://`, never as the endpoint URL, and the page stayed on the address the agent had put it at. The guard now blanks the page on the blocked `Document` request itself, whatever URL Chrome reports; a blocked `Fetch`, `XHR` or script request does not. The test that read the page too early now polls for it, and a second test simulates Chrome's `chrome-error://` report (red without the fix).
- **macOS/ARM64: `test_nor_the_popup_its_page_opens` hung for 300 s and the job was cancelled, with no message.** A login had no bound: every wait on a page is bounded, but a CDP call is not, so a Chrome that stops answering held the login, its seal and the caller for ever. The whole login now has a budget (`LOGIN_BUDGET_S`, 120 s) and ends as an error that says so, audited `timed_out` (not `refused`: the form may already have been submitted) and NOT freezing the entry (nothing says the site rejected the password). The message says only what is known: that the login was stopped, that whether it submitted is not known, and, read after the cleanup, either that the tab is closed or the `UNCLOSED_NOTE` (it used to claim the tab was cleared and closed before that was known, and dropped the note on this path). The caller waits at most `CLEANUP_BUDGET_S` (30 s) for the cleanup, which is not cancelled and ends the seal when it finishes; its own steps are bounded too (`CLEAR_BUDGET_S` 10 s, `CLOSE_BUDGET_S` 15 s), and a step that runs out leaves the tab not known closed, which keeps it sealed (a browser that never answers costs a hidden tab, never an exposed one; stated in the spec's limits). A test lands the budget with the password already in the field: the seal holds until the cleanup ends, no tool can address the tab, the field is cleared, nothing is submitted. The tests' spawn and close of a browser, and the popup test's login, list and agent, are bounded with a message that names the step. The cause of the stall itself is not established (see the commit).
- The integration step now passes `-o faulthandler_timeout=240`: pytest-timeout's default `signal` method skips the main thread in its dump, so the hang above printed every thread but the stuck one.

## 2.1.64

2.1.63 was tagged but never published (its gate failed on macOS, below), so 2.1.64 is the first release on PyPI with everything in the 2.1.63 section too.

### A guard test raced the probe it was testing (T-19366)

- The 2.1.63 publish gate failed on macOS/ARM64 (py3.13 unit tests and coverage; py3.11 passed) in one test, `test_the_marks_of_a_browser_that_is_gone_are_dropped`: `assert 'W1' not in {'W1'}`. The test closed the guard's connection first and the fake browser's listener second. The guard probes the debug port the moment its connection ends, so on macOS the probe reached a listener that was still open, read the browser as alive, and kept the marks, which is the product's fail-closed answer. Reproduced on Windows by sleeping 0.5 s between the two closes: the same assertion.
- Test-only fix: the listener is closed before the connection, as it is when a browser exits. No product code changed.

## 2.1.63

### One predicate for "is this pid there, running, and the same process", where eleven readers disagreed (T-19642)

- `embedded/pid_alive.py` (was `zombie.py`, which already owned the zombie rule and the Windows "never ask `status()`" rule) is now the one home: `alive(pid, *, unknown)` (running; a zombie, or a Linux process tearing down, is not), `listed(pid)` (in the process table; a zombie is), `running(process)` (the held-Process form), `create_time(pid)`, `same_process(pid, started, *, tolerance, unknown)` and `identified(pid, started, *, tolerance)` (the Process itself, only when it is the one). `unknown` has no default: it is the direction of "could not ask", and each caller states it (`True` where a wrong "dead" opens one profile in two browsers: `profile_lock`, `browser_cmdline.browser_members`, `client_presence`; `False` where a wrong "alive" keeps a dead instance or a wrong match ends a stranger: `devtools_port`, `process_exit.browser_is_alive`, `backend_supervisor`'s kill pin, `desktop_launch._kill_delegated`, `process_cleanup`'s identity check). Deleted: `profile_lock._pid_alive` / `_kernel_has`, `browser_cmdline.command_line_is_gone` / `_still_running` / `_exe_is_gone`, `devtools_port._running`, `process_exit._has_exited`, `backend_supervisor._still`, `desktop_launch._process_create_time`, `browser_reattach._create_time`; the raw `psutil.pid_exists` reads in `process_cleanup`, `spawn_leak`, `backend_eviction` and `singleton` now ask `listed`.
- Behaviour that moves, each toward "do not act" or "hold": (1) none for the kernel probe: `os.kill(pid, 0)` (F-1008, POSIX only, for a pid `/proc` hides under `hidepid=2`) stays the lock owner's alone, now spelled `alive(..., kernel=True)`; the tree member, `devtools_port` and `browser_is_alive` never ask it, because `kill(tid, 0)` cannot tell a thread id from a pid (psutil's own Linux `pid_exists` refuses tids on purpose) and a dead adopted browser whose number came back as a thread id would be kept; (2) `devtools_port` and `browser_is_alive` now read a Linux browser that is tearing down (empty argv and `/proc/<pid>/exe` gone, F-998) as not running, as the lock owner always did, and `finalize_browser_process` still spares its profile while the pid is listed (now pinned); (3) a pid too large for a C long (`OverflowError`) no longer escapes `browser_cmdline`: it reads as "could not ask"; (4) a pid that is `None`, `0`, negative or a `bool` names no process: dead everywhere, never put to psutil (`Process(None)` is the calling process) or the kernel (`os.kill(-1, 0)` answers for every process the user may signal), and `_kill_delegated` can no longer be asked to kill one; (5) an `OSError` or `psutil.Error` from reading a start time or a process no longer escapes `devtools_port`, `browser_is_alive`, `desktop_launch`'s start-time read or `process_cleanup`'s identity check: each answers "not running" / "not the same process"; (6) `devtools_port` and `browser_is_alive` no longer consult `Process.is_running()` and ask the process table first (a process that exits between the two reads may read running for one more poll); (7) `desktop_launch._kill_delegated` kills the very `Process` it identified, not a second one built after the check; (8) `client_presence.present` no longer logs a debug line on its "could not ask" path.
- Unchanged on purpose: `process_cleanup`'s recorded-start check stays strict (`< 1.0 s`; the shared comparison is inclusive, so that caller passes the largest float below its tolerance), and the four tolerances (0.0, 0.0, 0.5, 1.0) are not reconciled.
- Tests: `tests/test_pid_alive.py` pins every answer in one table per direction, built from psutil's own exception constructors; each caller's direction through the real caller; the kernel probe asked only by `unknown=True` and the Windows guard on its own constant with defaults unpatched; `finalize_browser_process` run for real over live, zombie, tearing-down and unlisted pids; and an AST pin that no module but the home asks the question, resolving aliases and references (`from psutil import pid_exists`, `from os import kill as k`, `getattr`, `os.kill(p, SIG0)`) with `client_presence.capture` the one exemption.

### Dead code removed, one atomic file write, an inert setting retired (T-19641)

- Dead product code removed (a read-only audit, each name re-checked by `git grep` over `src`, `tests`, `tools`, the goldens and the docs): `embedded/models.py` loses `NavigationOptions`, `ScriptResult`, `ElementAction`, `HookAction`, `HookStage`, `HookStatus`, `NetworkHook`, `PendingRequest`, `RequestModification` and `ResponseModification` (nothing built, imported or serialised any of them; the live hook model is `dynamic_hook_model`). Methods with no caller go too: `DebugLogger.export_to_file` (a second way next to `export_to_file_paginated`, the one the tool calls), `FileBasedElementCloner.extract_related_files_to_file`, `NetworkInterceptor.set_user_agent` and `enable_cache`, `ProcessCleanup.is_process_alive` and `get_tracked_processes`. Three more were alive only through a test that named them and are gone with it: `clone_storage.enforce_session_storage` (the callers use `run_storage_sweep`), `tool_registry.is_section_enabled`, `captcha_clicker.click_captcha` (the monitor runs its own `aim`, `press` and record in sequence, so its click tests now spell that sequence over the real `aim`/`press`) and `element_resolution.is_xpath` (a wrapper over `xpath_expression`). No tool, schema, golden or `RELEASE_CONTRACT.md` line moves. `process_cleanup.py` falls under the default 1000-line budget, so its grandfather row in `tools/check_file_budgets.py` is dropped.
- One atomic file write, not four spellings. New leaf `embedded/atomic_file.py` (`write_text`, `write_json`, `commit`): a pid-suffixed temp beside the target, `Path.replace` retried on a Windows sharing `PermissionError` (5 x 20 ms), the temp deleted on any failure, `BaseException` included. `backend_registry` (the record and the heartbeat sidecar), `browser_pid_registry`, `backend_supervisor` and `profile_lock`'s launch marker publish through it; the two byte-identical `_commit` copies and `_commit_json` are gone, and `browser_pid_registry`'s own note that the duplication was waiting for a third occurrence is deleted with it. Left alone, with the reason in the NAVMAP row: `backend_token` (a hard link and an owner-only ACL, different semantics) and the `backend_launch` bootstrap script (a spawned interpreter that cannot import the package). Nothing was fsynced before and nothing is now.
- `supervisor.json` is no longer written without a retry or silently. It was staged under a fixed `.tmp` name and replaced once inside `suppress(OSError)`, so a reader holding the file open on Windows dropped the write without a trace, and the kill history the T-15466 stand-down counts under-counted. Now a sharing refusal is retried, a write that still fails logs one WARNING, and a pass records each kill BEFORE making it: a kill that cannot be recorded is not made (WARNING, the backend is judged again next pass), so a lost write can never let the supervisor kill more than the limit. The record is corrected to `killed: false` if the kill did not take. A state directory that cannot be written at all therefore stops supervisor kills until it can; it did not before, and the stand-down was then not counting. That is announced at ERROR (not WARNING) per backend per pass, and the verdict says what happened: `kill` is false and a new `unrecorded` is true, so `stealthy supervise` prints `-> NOT terminating (the kill could not be recorded)` and `--json` agrees. The state write never creates its directory: a pass no longer brings back a `~/.stealth-mcp` the operator deleted while the scheduled task is still installed.
- Tests: `tests/test_atomic_file.py` (a simulated sharing refusal that clears, one that does not, only `PermissionError` retried, a crash between the write and the replace for `RuntimeError`, `KeyboardInterrupt`, `SystemExit` and a real `os._exit` child, a write that dies halfway) and `TestStateWrite` in `tests/test_backend_supervisor.py` (the kill is on disk before it is made, a lost write means no kill, a lost final write leaves the kills counted). Mutation-checked: without the retry, five of them fail; without the write-before-kill, three.
- `BROWSER_PROFILE_REFRESH_DAYS` is retired. It has been inert since F-892 (its only reader was deleted as dead code; the field's own comment said "give it a reader or drop the field"), and no reader exists, so the `Settings` field, the commented `.env.example` line and the README row are gone. **Nothing that set it breaks.** `Settings` is `extra="forbid"`, which would have turned a `BROWSER_PROFILE_REFRESH_DAYS=7` line in `~/.stealth-mcp/.env` into a backend that cannot start, so a retired key is now accepted and ignored with ONE WARNING that says why (`settings._RETIRED_SETTINGS`, a before-validator on `Settings`); the same warning appears if it is in the environment, where it was already silently unread. A typo still fails loudly. The repo had no earlier retirement to follow (the one rename, `STEALTH_MCP_SESSION_STORAGE_CAP_GB`, was a deliberate no-alias break), and the F-892 note kept this field for exactly the crash this avoids. Add a row to `_RETIRED_SETTINGS` when a later release removes another.

### A hung test process ends loudly instead of being cancelled (T-17254)

- Main's CI kept going red because, on macOS, the suite passed and then the pytest process never finished: the job ran to its 15-minute limit and was cancelled, and a cancelled job's log is not served, so nobody could read what held it. #405's witness never fired in any of those runs: the surviving logs (runs 43895679866 and 44308489398) stop BEFORE `pytest_unconfigure` (the coverage cell right after `Coverage XML written`, the unit cell one test before the last verdict), so the hang is earlier than where the witness was armed. The cause itself is still unknown. The witness now lives in `tests/exit_hang_watchdog.py` and is armed where the hang is: from the last test's setup (180 s on CI, where the job limit is 15 minutes; 600 s locally) and from the start of the session finish (120 s). On expiry it writes every thread's stack, the non-daemon threads and the child processes to stderr, prints a `::warning title=exit-hang watchdog::` annotation, and ends the process with pytest's own status where the session had concluded (a green run stays green, a red one stays red) and 1 where it had not; a hang that holds the GIL is ended by `faulthandler` with status 1 thirty seconds later. `tests/test_exit_hang_watchdog.py` pins all three outcomes against real subprocess runs with a stuck non-daemon thread.
- `canary.yml` gets a `concurrency` group (T-9271): scheduled runs share one group and never cancel each other, a manual dispatch has its own. `publish.yml` has none.

### The README shows the captcha auto-clicker (T-18116)

- The captcha checkbox auto-clicker had no mention in the README. It now has a section under Demos, a Key Features line and the three captcha tools in the tool table. The section's screenshots come from a live run through the MCP on 2.1.62, kept in `assets/captcha/`: Turnstile "Success!", reCAPTCHA ticked, and hCaptcha clicked and answering with its image puzzle. The section says plainly that puzzles are never solved.

### The browsers' DevTools ports are documented as a local trust boundary, and a caller can no longer move one off loopback (T-5589)

- New RUNBOOK section "Local trust boundary" and one paragraph in the README beside the backend-token section: each launched browser's DevTools port listens on loopback (Chrome's default; the attach path dials `cdp_attach.CDP_HOST`) with no token, and Chrome runs with `--remote-allow-origins=*`, so any local process can drive it. By design for a single-user tool, not meant for multi-user hosts; the backend's own HTTP API stays behind the bearer token. Checked against nodriver's `core/config.py` and a live browser's listening socket. One behaviour change, found while checking the claim: the stealth filter stripped a caller's `--remote-debugging-port` and `--remote-debugging-pipe` from `browser_args` but not `--remote-debugging-address`, so `browser_args=["--remote-debugging-address=0.0.0.0"]` could bind the DevTools port to every interface. It is now stripped by the same filter (`platform_utils._stealth_blocked_args`, one line, with a test) and reported in `stealth_args_stripped`. The backend's HTTP API is documented as listening on `127.0.0.1` by default, since `serve --host` can rebind it.

### The backend supervisor stands down after 3 kills in 30 minutes, and names the browsers a kill loses (T-15466)

- `stealthy supervise` stored its last 20 kills in `supervisor.json` and never read them, so a backend that went red after every fresh start would have been terminated every few minutes for as long as it lasted, taking every disposable clone with it each time (blocker 3 of the review of #395). `run_pass` now counts the kills that terminated a backend in the last 30 minutes. At 3 it terminates nothing, logs one ERROR when the stand-down begins (the count, the window, and in how many seconds it resumes: the kill whose leaving the window ends it) and a WARNING on each later pass of the same stand-down (`stood_down_since` in `supervisor.json`), and keeps every clock, so it resumes by itself. A kill counts only with a finite stamp in `[0, 30 minutes)` behind now, so a clock that ran ahead and was corrected, `Infinity`/`1e999`/`NaN` or a non-number in the file cannot hold it down; failed attempts and real kills are kept in separate rings of 20 so failures cannot push real kills out of the budget. A due backend is reported as `stood_down` (and the verb prints `standing down`), a dry run reports it too, kills made earlier in the same pass count, and a kill that terminated nothing, or a malformed history entry, does not.
- When a termination takes, one WARNING names what the backend owned that is now lost (blocker 2 of that review): the instance ids of its disposable clones, which die with it, and the instance ids and session names of its named sessions, which the next backend re-attaches. It is read from the browser-pid registry before the kill, through the new `backend_eviction.owned_entries` (`owned_browsers` is now its pid list). It carries ids and session names only: a name is what `fleet_session.lock_key` answers for the directory (`default`, or a directory under the session root); a profile opened by absolute path is listed by instance id alone, and nothing else is read from the record.
- Tests: `tests/test_backend_supervisor.py` pins the limit, the window boundary (a kill exactly 30 minutes old has left it, one a second younger has not), the self-resume with the clocks kept, one ERROR per stand-down and a WARNING after, the resume term, Infinity/NaN/future stamps, and the line's content including that no path or URL reaches the log. RED with the stand-down and the line disabled by runtime rebinding: 6 of the 12 new tests fail, the rest are the negative cases.

### A connection whose peer reset no longer keeps its socket open on Windows (T-15387)

- asyncio's `_ProactorBasePipeTransport._call_connection_lost` calls `sock.shutdown()` and only then `sock.close()`, in one `finally`. When the peer has reset, `shutdown` raises `ConnectionResetError`, the rest of the block is skipped, and the connection stays in `CLOSE_WAIT` until the transport object is garbage collected (a reference cycle can delay that indefinitely); the transport is also never detached from its `Server`. The shared backend logged this 918 times in 2.3 h on 2026-11-07. Until now only the log line was filtered (`proactor-teardown` in `expected_events`).
- New `embedded/proactor_teardown.py`, installed by `server.py` beside `proactor_spawn.install()` (HTTP backend only, Windows only, idempotent): the stock body with `shutdown` in its own `try`/`finally`, so the socket is closed, the server detached and the transport marked lost whether or not `shutdown` raises. The exception still propagates as before. The replacement is installed only when the stock function's AST equals one of the two bodies compared on 3.11-3.14 (they differ in how `Server._detach` is called); any other body, or an unreadable source, is left alone with a WARNING that says only that the body is unknown. The replacement carries the stock function's `__qualname__`, `__name__` and `__module__`: the loop logs the callback by name and `expected_events`' `proactor-teardown` rule matches that text, so a differently named closure would have shipped every reset peer to Sentry again. If `close()` also raises, the `shutdown()` error is still the one that propagates.
- `tests/test_proactor_teardown.py`: the record asyncio logs for a reset peer is sent through the repo's own classifier (`observability._expected_event_class` and `_is_expected_tool_failure`) and must still be `proactor-teardown` and dropped (RED without the qualname: 3 of the 20 tests fail); a stand-in transport pins the state the stock body leaves behind and that the exception is unchanged, and a real Proactor server with 25 clients that reset (`SO_LINGER(1, 0)`) pins that every server socket is closed within 10 s. `shutdown` is made to raise `ConnectionResetError` on the server's sockets, because it never raised after an RST on the Windows build this was written on. The server's transports are held by the test, so the stock-method run does not depend on garbage collection: it leaves all 25 sockets open; with the patch all 25 are closed. (A standalone script that did not hold them left 25, 16, 8 and 13 open on 3.13, 3.11, 3.12 and 3.14, the rest being closed later by `__del__`.)

### A disposable clone whose browser is gone is deleted or moved aside, not left for the 10 GiB cap (T-5968)

- On 2026-10-21 `sessions/` held 158 dead clone profiles (about 10 GB). The storage-cap sweep was the only thing that reclaimed a clone nobody deleted, and it reclaims nothing until the clone root is over its cap. Three ways a clone escaped its own delete, each still present on main: a backend killed hard (Windows `stop`/`restart` runs no shutdown hook) whose startup recovery tried the delete once and dropped the record; a delete stopped by one locked file (`shutil.rmtree` aborts at the first error and can take the marker first, leaving a husk no sweep recognises); and a launch that failed after the copy, which never deleted its clone (up to three per failed spawn)
- `clone_trash.discard` is now the end of a clone whose browser is gone, and `process_cleanup` deletes through it (close, the idle-reaper retry, shutdown, startup recovery). It carries on past a locked file, unlinks a symlink or junction instead of walking it, and moves a marked clone a lock still holds into `.trash` stamped already-expired for the next purge. A failed spawn attempt deletes its own clone (`clone_protection.abandon`, on a worker thread, only when no browser holds it and it is a direct child of the clone root)
- New `clone_stale.reap` runs first in the storage sweep (startup and before each clone spawn): a marked auto-clone that no browser holds and no spawn reserved, and that nothing has used for 2 h, is moved into `.trash` (recoverable for its retention window). "Used" is the newest of the marker's `created_at`, the directory's mtime and the files Chrome rewrites when it runs (`Local State`, `Default/Preferences`, the login stores), so a clone someone re-opened by path is not stale for having been created long ago. Anything it cannot establish is kept: `master`, `master-snapshot` and `default` by name whatever their marker says, `fleet` and a configured seed directory by name, every named session by its marker, a legacy, unreadable, future-dated or missing-`created_at` marker, a link, a `held` answer that raises, and a rename the filesystem refuses
- **First sweep after an upgrade.** Every dead clone older than 2 h goes at once (on the owner's machine that was ~158 profiles, ~10 GB). Before anything moves, the sweep writes ONE WARNING to the backend log with the count, the bytes and the names (`stale_clone_sweep: moving N clone(s) unused for 2 h (B bytes) to .trash: ...`). Nothing is deleted by it: the clones sit in `<sessions>/.trash` for 24 h (`STEALTH_MCP_CLONE_TRASH_RETENTION_HOURS`) and can be carried back by hand
- One predicate for every sweep, not two. `clone_trash.disposable` ("a real directory, not a link, whose marker says disposable, not a spared name") is what the reaper AND the cap sweep ask, `clone_trash.trash` never turns a refused move into a delete for either (the cap sweep used to fall back to `rmtree`), and both ask `clone_storage._profile_may_be_held` before they take anything. `master-snapshot` is unreachable even when the clone root IS the session root, where its own marker (`default-seed`) reads disposable and only its name keeps it
- Review fixes. **A clone copied from the configured seed session (`STEALTH_MCP_SEED_SESSION=fleet`) was never deleted:** its marker carried `source_kind: explicit-session`, which the marker writer read as "named, keep", so every guard protected a clone nobody would ever delete (main deleted it). Disposability is now the ROLE and not the seed: the clone path writes `auto_clean: true` (`profile_seed.write_marker(disposable=True)`) whatever it was copied from, the seed stays recorded in `source_kind`, and a named session is written `auto_clean: false` whatever it was copied from. **A NAMED session called like scratch (`acme.stealth-staging-eu`) was deleted by the root-wide staging reclaim** once its mtime passed an hour: the reclaim now takes only a directory carrying the owner file `replace_tree` writes into its own staging copy (`stealth-staging-owner.lock`, removed right after the publishing rename), and deletes it through `clone_trash.discard`, the one guarded path; the name gate also refuses `*.stealth-staging-*`, `*.stealth-previous` and `.trash` as a session name (an existing session of that kind is not renamed, only no longer taken). **A browser whose command line cannot be read (`psutil.AccessDenied`: an elevated or another user's Chrome) made every profile read free** to a delete; `browser_cmdline.unreadable_browsers` now makes the delete paths (close, abandon, the reaper and the cap sweep) keep what they were about to take. The cost: while such a browser runs, dead clones wait for the next sweep. Spawn selection is unchanged
- The same sweep removes the staging copies a dead backend left (`<name>.stealth-staging-<pid>-<n>`, via `profile_copy.stale_scratch`), which the next copy of the SAME target met and a clone's name, unique per attempt, never did: only one carrying the owner file, untouched for an hour, not a link and not a seed. A displaced `.stealth-previous` generation is never taken
- Tests: `tests/test_clone_discard.py`, `tests/test_clone_disposability.py` (every marker comes from the real writer, one test per seed an unnamed spawn can be copied from) and `tests/test_scratch_reclaim.py`, hermetic (tmp session roots, no Chrome; the live-browser pin uses a real process the production process-table scan reads as a Chrome on the clone). Each protected category is pinned and was mutation-checked by runtime rebinding. `test_a_spawn_that_fails_every_attempt_leaks_no_protected_clone` used to expect two profile trees left on disk, which was the leak itself; and `tests/test_clone_trash_recovery.py`'s fixtures carried a fixed 2026 creation date, which made every clone look stale

### Login vault: a person stores logins, an agent signs in by label, and no password reaches a model (T-19366)

- New `logins` section (100 -> 102 tools, 13 -> 14 sections): `list_logins()` and `login(instance_id, label)`. `login` signs the stored account in inside a backend-owned tab that no tool can read or touch while it runs (every tool call naming it is refused; `execute_cdp_command` and `switch_tab` are refused for the whole browser meanwhile), and returns only an outcome: `logged_in`, `already_logged_in`, `needs_totp`, `needs_user`, `rejected` or `use_provider`. The session lands in the profile, so reload your own tab afterwards.
- `stealthy login init|add|list|edit|remove|unlock|lock|status|audit|destroy`. The vault is `~/.stealth-mcp/vault.json`: scrypt + AES-256-GCM, labels and sites encrypted too. The key exists only in the backend's memory after a person types the passphrase at a terminal (`unlock [--for 8h]`); there is no way to read a password back, in the CLI or anywhere else. Secrets are only ever a hidden prompt or `--password-stdin`, never an argument or an environment variable.
- Guards: a password is typed only on `https` and a host that is exactly in the entry's `hosts` (checked from Chrome's frame tree before each field); a browser started with a proxy, `--host-resolver-rules`, `--ignore-certificate-errors` and the like is refused; one `rejected` freezes the entry until `stealthy login edit`; every attempt is in `~/.stealth-mcp/vault-audit.jsonl` (no secret, no username).
- Leak guards: registered passwords are masked, in plain and URL-encoded form, in Sentry events, in log lines (a traceback's text included) and in the debug ring behind `get_debug_view` / `export_debug_logs`; an unexpected exception inside `login` reaches the caller as its class name only. `tests/test_login_vault_leak.py` runs a real sealed login and a forced failure and searches every tool result, the debug view and export, the network capture, the backend log file and a Sentry event for the password.
- New dependency `cryptography==50.0.2` (already in `uv.lock`). New settings key `STEALTH_MCP_VAULT_ALLOW_HTTP_LOOPBACK` lets `http://127.0.0.1` pass the origin check; it exists for the test suite and is unsafe anywhere else.
- Review fixes (independent review, REQUEST_CHANGES): no page can read the sealed tab through Chrome's DevTools endpoint (`--remote-allow-origins=*` is no longer passed, and the browser refuses every request to its debug port from a page, `debug_port_guard.py`); the launch check reads switches the way Chrome does (`-flag`, `/flag`, any case) and refuses every name-resolution, proxy, certificate, same-origin and extension switch, plus the browser's environment, profile flags and machine policy (`browser_trust.py`); under cancellation the seal ends only after the tab is verified closed, and a tab that will not close stays sealed; `logged_in` needs a session cookie or a departure from the login hosts (`login_evidence.py`), a form-less page without either is `needs_user`; the captcha monitor no longer scans the sealed tab; a popup of the sealed tab is sealed before it is closed; `freeze` can no longer erase a concurrent `stealthy login edit`; the origin check includes the port, the top frame and the form's resolved action.
- Second review fixes (re-review, BLOCK): Chrome's own DevTools could read the sealed tab with tools only (`navigate("chrome://inspect")`, click "inspect", `execute_script` in the DevTools window). No target an agent can address is now ever a DevTools frontend or an inspector page: the URL tools refuse them (`debug_port_guard.inspector_url`), the guard bars them from `list_tabs` and every tool from Chrome's own target events and closes or blanks them, `go_back` / `go_forward` are refused during a login, and the login refuses to type unless the guard runs and none exists (`verify_clean`). The port interception now covers cross-site iframes and workers, not only pages. A form-less page that sets a cookie after a wrong password is `needs_user` (the login page, revisited, must no longer show its form), and a slow single-page app that blanks the password field is no longer frozen as `rejected` (that needs the form back in a new document, or a new error). `-remote-allow-origins=*` and `/remote-allow-origins=*` are stripped from caller args; `--auto-open-devtools-for-tabs` is refused; a guard whose connection drops makes the login refuse; a failed freeze says so; a cancel between Chrome making the login tab and the open returning no longer leaves a blank tab.
- Third review fixes (re-review, BLOCK): (F1) `create_python_binding` and `create_dynamic_hook` run the caller's Python in the backend process, and a tools-only agent read the password, username and key with one call (this first answer, a per-process taint, was replaced in the fourth review, below). One home for the set (`embedded/caller_python.py`) and an AST census test that fails when a new tool evaluates caller Python and is not in it; `create_simple_dynamic_hook` now writes the caller's values as `repr` literals. JavaScript-only tools are unaffected. (F2) URLs are judged the way Chrome reads them (`chrome://%69nspect/#pages`, a port, userinfo, case, a trailing dot, `about:`, `view-source:`). (F3) While a login runs, every `chrome:`, `chrome-untrusted:`, `devtools:`, `chrome-devtools:`, `chrome-extension:` and `chrome-search:` target is hidden and unaddressable and the URL tools refuse to load one; `about:blank` and the new-tab page still work, and outside a login only the narrow inspector refusal applies. (F4) A guard whose connection drops no longer un-bars DevTools windows, and a login in flight aborts and clears what it typed. (F5) `login` says it closes open DevTools windows (`closed_devtools_windows`), `go_back` / `go_forward` are documented as refused during a login, and a barred DevTools window with no login running is no longer refused as "a vault login is running". (F6) A site that keeps showing its form after a sign-in reads `needs_user`; documented. (F7) Two integration tests were racing the browser's own tabs and a page the guard navigates; they now compare against a snapshot and tolerate the navigation.
- Fourth review fixes (re-review, BLOCK): (D1) the per-process taint rule is replaced by a mode rule decided by what is on disk. While a vault file exists (locked or unlocked) `create_python_binding` and `create_dynamic_hook` are disabled in every backend; with no vault they behave exactly as before. `stealthy login init` says so before it asks for a passphrase and refuses while any backend in the registry has run one of them (restart it, then run `init` again); `stealthy login status` shows it; the new `stealthy login destroy` deletes the vault and turns them back on. The 409 `unlock_blocked` answer, the unlock gate and `Tainted` are gone; `GET /_stealth/vault/caller-python` answers `{ran: <tool>|null}`. The README and the spec now say what this does NOT protect against (caller Python that ran before the vault existed, or any other code execution as the same OS user). (D2) A file a tool writes is never code: `export_debug_logs`, `export_network_data` and `take_screenshot` refuse Python `sys.path` / site directories (the working directory excepted), the Python and venv trees, this package, startup folders, shell and PowerShell profiles, and names like `.pth .py .cmd .ps1 .exe .js .desktop` (case, trailing dots, stream names folded); `import_network_data` takes the secret-location rule on its read. (F2') `chrome://i<soft hyphen>nspect` and `chrome://inspect<ideographic full stop>` are refused up front. (F9) the caller-Python test file (now `test_vault_mode`) no longer depends on the hook table other files leave. (F11) `closed_devtools_windows` and the guard's decision to close a DevTools window are per browser, and the internal-page rule per instance.
- Sixth review fixes (audit, APPROVE WITH FIXES): the three feature-list switches (`--disable-features`, `--enable-blink-features`, `--disable-blink-features`) are no longer accepted in `spawn_browser(browser_args=...)` while a vault exists (their names include site isolation and private-network protections); the backend's own unlock route refuses a key when the backend has run caller Python (`vault_store.unlock`, HTTP 409, so a direct POST cannot skip the CLI's census); a failed keeper pass marks the browser, logs one error and refuses vault logins in it; `chrome://`, `chrome-untrusted://` and `devtools://` pages are hidden from the tools and refused by the URL tools while a vault exists, with or without a login; the export timeout hint no longer suggests `gzip-pickle` in the mode; README states the five-second window and the already-running-browser limit; census tests for subprocess and file-write call sites; `closed_windows` of a browser with no debug port is documented. A tab-level download folder does not win over the pin (measured on Chrome 158).
- Fifth review fixes (audit, BLOCK): **vault mode.** Two more raw routes were found after the fourth review's two (raw CDP and Chrome's own switches), so closing them one at a time stops: ONE policy, ONE home (`embedded/vault_mode.py`, the former `caller_python.py`). While a vault file exists (locked or unlocked, in every backend) every raw or unbounded tool capability is refused with a sentence that names the vault and `stealthy login destroy`; with no vault file each behaves exactly as before (pinned on both sides). (a) `create_python_binding` and `create_dynamic_hook`, as before. (b) `execute_cdp_command` is refused whole (a download folder, `DOM.setFileInputFiles`, `Extensions.loadUnpacked` and the nesting `Target.sendMessageToTarget` make a method deny-list unsound); `list_cdp_commands` stays. (c) `spawn_browser(browser_args=...)` accepts only `--window-size`, `--window-position`, `--start-maximized`, `--lang`, `--accept-lang`, and `--user-agent` (values checked) and http(s) start pages (the three feature-list switches are refused: their names include site isolation and private-network protections): `--log-file`, `--net-log`, `--renderer-cmd-prefix`, `--gpu-launcher`, `--browser-subprocess-path` and every other switch are refused naming the switch; `user_data_dir` takes a name, not a path; a login is also refused in a browser started with a program-launch or trace-file switch or a foreign `--log-file`. (d) `file:` and `view-source:file:` URLs are refused by `navigate`, `new_tab` and `create_simple_dynamic_hook`, and a tab that commits one by any route is hidden and blanked like an inspector. (e) `export_debug_logs` writes JSON only (`auto` means JSON; pickle is refused). (f) Every browser the guard protects, spawned or re-attached, is pinned to one download folder under generated names (`Browser.setDownloadBehavior allowAndName`), re-asserted every 5 s and lifted when the mode ends. `stealthy login init` lists all of it before a passphrase; `status` shows the mode; census tests fail when a new tool forwards raw CDP, takes browser arguments, a URL, a file path or a format without going through the home. (A4) `stealthy login unlock` runs the same check of every registered backend as `init` before it asks for a passphrase, and `status` reports it; a backend of a release before vault mode has no such gate (it answers 404, which counts as "cannot say"), so restart each backend on this release before creating a vault, and after upgrading with one existing. (A5) The PowerShell launcher of a delegated headed launch (Windows) now doubles U+2018 to U+201B as well as `'` and is written with a BOM: a caller's `browser_args` can no longer leave its literal under Windows PowerShell 5.1, with or without a vault. (B1) `destroy` locks every backend in the registry, and says which one could not be locked. (B2) an interrupted `init` takes the file back or says what remains. (B3) a refused connection to a process that still runs, or an unreadable `server.json`, is "cannot say" and no longer "no backend". (B5) the four tools that take a path describe the rule. (B6) the path rules run on a worker thread, and a census test pins every tool that takes a path to its rule. (B7) `destroy` on a directory, or a delete that fails, is a one-line error; a dangling symlink at the vault path counts as a vault. `init` warns about a passphrase of fewer than 12 characters.
- Seventh review fixes (audit, APPROVE WITH FIXES). **With a vault:** a page tool that names no `tab_id` (and the `browser://{instance}/state`, `/cookies` and `/console` resources) no longer acts on a `chrome://`, `chrome-untrusted://` or `devtools://` page a person left current, or that `go_back` reached: it is refused with the vault sentence and "call `new_tab`, or pass the `tab_id` of a tab you opened" (F1); `spawn_browser(browser_args=...)` accepts the one literal `--disable-blink-features=AutomationControlled` again (any other value of that switch, a list that holds it, and every other feature-list switch are still refused by name) (F6). **With NO vault, two behaviour changes the PR makes to every user, listed here so they are not found by surprise (F7):** `create_simple_dynamic_hook` raises a `CallerError` for a `target_url` that is not a string and for `custom_headers` that is not a dict of strings (it wrote the caller's values as `repr` literals already; a dict with an integer value used to be accepted), and a popup opened by the product's own `chrome://settings` tab (the session-restore tab of a named profile) is closed instead of armed. Also: the vault file is published through the one atomic writer (`atomic_file.write_text(..., narrow=...)`: owner-only before the first byte, flushed, then replaced; no second copy of the staging code) (F2); a `chrome://` target is only marked while a vault exists, so a user with no vault has no per-call cost for a settings tab (F5); a download folder that could not be made no longer denies every download of the process until a restart (the pin is asked again on the next pass).
- A sealed login now types in a HEADED browser (merge-blocker proof). The login's own tab is opened behind the window's current one, where headed Chrome reads it `hidden` and unfocused and drops the keys typed into it, so every headed `login` ended `needs_user` ("the password field did not take the typed text") with no POST (headless always worked, which is why no test saw it). The tab now gets the product's focus emulation (F-1011: the page reads visible and focused; no window switch, no OS focus taken, the tab stays behind and sealed). A second, smaller defect showed once typing worked: the first key sent to such a tab can still be lost, which sent a username one character short, got it rejected and FROZE a good entry. The login now waits for the page's first frames before typing and checks, with a boolean (the text never leaves the page), that each field holds as many characters as were typed; a field that does not ends the login `needs_user` with nothing submitted and the entry untouched. Proven in a real headed Chrome (`tests/test_login_flow_headed.py`, Windows only: the Linux gate cell is a bare Xvfb with no window manager and has not been measured).
- Not covered, and said so in the README: the signed-in session itself (an agent in a logged-in browser can act as the user), malware running as the same OS user, and login flows that are not username-then-password (those return `needs_user`). Phase 2 (account chooser, TOTP) and phase 3 (OS keychain) are not in this change.

## 2.1.62

2.1.61 was tagged but never published (its gate failed on macOS, below), so 2.1.62 is the first release on PyPI with everything in the 2.1.61 section too.

### A captcha click the widget dropped is retried after 0.5 s, not 6 s (T-18116)

- The 2.1.61 publish gate failed twice on macOS/ARM64. Attempt 2: the first hCaptcha click came 70 ms after its frame loaded and the widget never took it, so the click that passed was the 6 s retry (6089 ms, against the 1 s budget). Attempt 1: a Turnstile click at 1045 ms. Every other node passed on all three OSes.
- Measured on the real demo sites: a reCAPTCHA or hCaptcha click that takes marks the checkbox busy within 95-97 ms (`aria-disabled` / `aria-busy`) until the token or the puzzle (1.2 s / 2.0 s), and a working hCaptcha click shows its puzzle 1.3-2.2 s later, so shortening the blind retry would click into the spinner. The monitor now reads the checkbox in an isolated world of the widget's own frame (out-of-process frames through one flattened session): nothing is clicked while it is busy or not there yet (at most 3 s), and a first click it is still idle 0.5 s after is clicked again then, once. Turnstile (closed shadow root) and a frame that does not answer within 0.5 s keep the timers. The world comes from `page_natives.frame_world`, now the one way the package gets its isolated world in a frame (the click path's two callers use it too).
- Independent review (Opus, high): nothing HIGH; six MEDIUM fixed (one quick retry, not five; a renamed checkbox cannot stop clicking; any failed read, not only a protocol error, leaves the timers; an attached session is kept at once and a failed attach is not retried every sweep; a slow read cannot hold the click up; one isolated-world helper), and the LOW wake-up at long intervals. Ten mutants, one per rule, each fail the unit suite.
- `test_a_dropped_click_is_clicked_again_at_once` drops the first press in real Chrome: the retry came 520-521 ms later (reCAPTCHA, hCaptcha); with the state read removed it came at 6021 ms and the node fails. The speed nodes still click once each locally (Turnstile 132-133 ms, reCAPTCHA 385-444 ms, hCaptcha 204-382 ms).

### Every CI job log prints the captcha click times it measured (T-18116)

- The captcha speed test recorded its milliseconds only in `junit.xml`, which no CI cell keeps, so the per-OS numbers could not be read: the 2.1.61 publish gate failed on macOS/ARM64 at 1045 ms against the 1 s budget, and nothing showed how close the other two providers ran there. A `pytest_terminal_summary` hook in `tests/conftest.py` now prints every node's `record_property` values in a `recorded properties` section at the end of each run.

## 2.1.61

### Locked dependencies: dnspython 2.9.2 and opentelemetry-api 1.45.2 (security)

- The release gate's `python-audit` job turned red on the 2.1.61 release PR: two advisories were published after 2.1.60 shipped, CVE-2026-128089 in dnspython 2.9.0 (fixed in 2.9.2) and CVE-2026-126360 in opentelemetry-api 1.45.1 (fixed in 1.45.2). Both are transitive; `uv.lock` now pins the fixed versions and nothing else moved.

### Captcha auto-click finds Turnstile, clicks within half a second, and retries; CI measures the speed (T-18116)

- 2.1.60's monitor looked for widgets with `querySelectorAll('iframe')` in the page, so it never saw a Cloudflare Turnstile: Cloudflare puts the widget's iframe in a CLOSED shadow root. Live on 2captcha.com's Turnstile demo it found nothing, while a CDP click at the iframe's box passed the widget. Detection now goes through CDP and never runs page JS to find a widget: the top document's child frames come from `Page.getFrameTree` and from `Target.getTargets` (out-of-process frames, which is what all three providers' frames are), each is named by its real https host and path (`classify`; a look-alike host, plain http or an invisible reCAPTCHA is not a widget), and it is placed with `DOM.getFrameOwner` + `DOM.getBoxModel` (about 1 ms per frame). It never calls `DOM.getDocument` (F-884).
- Speed. The default scan interval is 0.25 s (was 2 s; the minimum is 0.1 s, was 0.5 s), and a widget that is not due yet does not wait for the next scan. Measured from the moment the checkbox became clickable to the click, over six local Windows runs of the final code: Turnstile 103-313 ms, reCAPTCHA 389-465 ms, hCaptcha 142-359 ms; all 18 widgets passed on their first click, hCaptcha's token followed in 40-70 ms and reCAPTCHA's in 2.3-3.8 s (Google's own check).
- reCAPTCHA: a click more than about 0.3 s before its frame finished loading was taken and did nothing, and 2.1.60 never clicked a widget twice, so on a fast page the widget stayed unsolved (RED below). A reCAPTCHA frame is first clicked once it is 0.3 s old (measured: 158 ms before `load` passed every time, 341 ms before never did), and an hCaptcha frame once it is 0.15 s old (measured: a click 18 ms before its `load` gave no token, one 19 ms after it passed). A widget still unsolved is clicked again after 1.5 s (Turnstile) or 6 s (reCAPTCHA, hCaptcha, longer than Google's check takes), up to 5 times; a solved one never; nothing is clicked on a tab while a puzzle frame is on screen; a re-rendered widget, which is a new frame, gets its own first click. Each entry in `get_captcha_status`'s `clicks` now carries `attempt`.
- A trusted click lands on whatever is on top, so before each press `DOM.getNodeForLocation` must answer the widget's own `<iframe>`: a widget under a sticky header, a cookie banner or a modal is left unclicked until it is clear (2.1.60 clicked whatever was there). Chrome's hit test takes document coordinates, the viewport point plus the scroll (measured: at the viewport point of a scrolled page it found nothing). The checkbox offset scales with a CSS `transform: scale()` on the widget. An attempt is counted before its press, and the release is sent even when the press fails, so a tab is never left with its button held and a press that keeps failing stops at `MAX_ATTEMPTS`. Tabs are scanned concurrently and a sweep waits for them at most 1 s (`SWEEP_WAIT`), so a tab whose renderer is stuck holds up no other tab, and a tab that fails no longer stops the others from forgetting widgets that are gone; a frame that cannot be measured for a moment (a closed modal) keeps its attempt count.
- `tests/test_captcha_integration.py::test_the_monitor_clicks_the_widget_fast` runs in the release gate's integration lane on Linux, Windows and macOS. It turns the monitor on at its default interval, stamps on the page when each checkbox becomes clickable, fails if any of the three test keys gives no token or the click that counted came more than 1 s after that, and records `captcha_<kind>_click_ms`, `_attempts`, `_clicks_rel_ms` and `_token_ms` as JUnit properties. Its Turnstile key is now `3x00000000000000000000FF`, which needs the click (with the monitor off, no token arrives in 8 s, a new node); 2.1.60's `1x00000000000000000000AA` passed with no click, so that node was green while the monitor could not see a Turnstile. `tests/test_captcha_clicker.py` pins detection, placement, the click and the monitor against a tab double whose replies go through nodriver's own CDP parsers.
- RED on 2.1.60 (out of tree, the new speed test against a `git archive` of 98a63b7e): Turnstile `no click within 30 s`; reCAPTCHA clicked once, then `no token ... within 30 s`; hCaptcha passed (its 2 s scan happened to land 19 ms after the checkbox was ready). GREEN on this branch.

## 2.1.60

### A backend that crawls instead of dying is recognised and replaced: self-reported loop lag, a five-minute limit on "slow", and `stealthy supervise` (T-15386)

- On 2026-11-07 three shared backends hung for 1.5 to 48 hours. Each loop crawled rather than stopped, so the backend kept stamping its heartbeat: the proxies read every fresh stamp as "the probe timeouts are ours" (276 times), the cold-start gate read it as "slow, not wedged" and refused to evict a backend that owned live browsers (325 `backend unhealable`), and every session waited until a person killed the process.
- The heartbeat now carries the backend's own loop lag. `backend_liveness.beat` times how late each 3 s sleep wakes (the sleep only, never the sidecar write) and `LoopLag` keeps the median over the last minute, read from at least five beats, plus `lagging_since`, when that median first reached `UNUSABLE_LAG_SECONDS` (1 s). Both are two optional fields in `heartbeat-<port>.json`; a stamp without them (an older backend) reads exactly as before. A median, not a maximum: one `CreateProcess` on the loop thread costs up to 2 s and is a spike, not a backend that cannot serve.
- `backend_liveness.self_report`, the F-889 veto witness, no longer answers for a stamp that reports a lag of 1 s or more, and logs why. A proxy whose probes fail against such a backend goes to the confirmation gate at once instead of excusing up to ten strike runs.
- The F-967 eviction spare now reads `backend_liveness.unusable_for`: the longer of the stamp's silence and how long it has reported that lag, against the same `STARVED_CEILING_SECONDS` (300 s). A backend that has said for five minutes that its own loop is a second or more late is evicted by the next heal even though it owns browsers; saved-profile browsers survive it and are re-attached by F-888.
- New verb `stealthy supervise` (`cli_supervise`, rule in `embedded/backend_supervisor.py`): one pass of an out-of-process watchdog, for a scheduled task once a minute. Each backend of ours is GREEN when `/_stealth/health` answers within 5 s, RED when it does not and its stamp is stale, absent or reports a lagging loop, and SUSPECT when it does not but its loop says it is fine. RED for 180 s, or SUSPECT for 600 s, with no green pass between, is terminated through `backend_eviction.terminate`; the next proxy call cold-starts a fresh backend. The pid is pinned to its create time and re-checked as ours, so a successor on the same port is never the one killed; a backend younger than the limit is never killed; it takes no lock, because a stuck cold-start gate may be what holds it. Clocks and the last 20 kills are kept in `supervisor.json` beside `server.json`, a pass with trouble logs to `logs/supervisor-<pid>.log`, `--dry-run` judges without killing. It is not installed for you: RUNBOOK's "Every session hangs, and only killing the backend helps" has the one `schtasks` line, which runs it under `pythonw.exe` so no window flashes up.
- `tests/test_loop_lag_witness.py` pins the measurement (including the real `beat` against a loop a blocking call holds, and a free loop that reports nothing), both readers, and the kill-site wiring (the incident's backend is no longer spared; a briefly lagging one still is). `tests/test_backend_supervisor.py` pins the verdict, the clocks across passes, the pid pin, the act against a real child process (killed when judged, untouched when it is not ours or not the judged process), a full pass through the state file, and the verb through the real parser.

### The agent-setup link check retries a GitHub 5xx, then skips with the reason instead of failing the run (T-16103)

- On 2026-11-09 PR #399's integration lane failed twice on `test_every_url_in_the_prompt_returns_200` alone: every github.com repo-page link and `/issues` in `agent-setup/prompt.md` answered 504 to the runner, while githubstatus read "operational" and the same fetch answered 200 locally. Only blob pages had a second source (raw.githubusercontent.com), so the repo page and `/issues` had nothing to fall back on.
- Every page is fetched once (anchors share the fetch, 15 s timeout), then the pages answering 5xx are fetched again together after 2, 5 and 10 s. A round starts only if it fits a 240 s budget together with the raw.githubusercontent.com fetch each blob page would still owe after it. On a fake clock where every fetch takes the full timeout, seven hanging pages end in 212 s, and seven with three blob pages among them in 150 s, inside the integration lane's --timeout=300. The 15 s is urllib's per-operation timeout, so a server trickling bytes slower can still run past it, and the lane's timeout then fails the run as it did before. A github.com or raw.githubusercontent.com page still answering 5xx after that skips the test, and the reason names every such URL and its code. A dead link (a 404, a non-5xx status, or a 5xx from any other host) still fails, even during a GitHub outage.
- Test-only. `TestAGitHub5xxIsRetriedThenSkipped` pins the 5xx path hermetically on a fake clock (9 tests). On the same simulated GitHub 504, main's version fails with the CI message, and this one skips.

### An invalid CSS selector fails once and says why; `type_text` and `paste_text` read back through a field the page replaced

- Chrome answers `DOM.querySelector` with "DOM Error while querying" both when the document was swapped under the query (F-828, a race worth retrying) and when its selector parser rejects the string. Sentry issues ED, FP and FS were the second case: Playwright's `button:has-text('…')` was retried as a swapped document and then surfaced as `Failed to click element: DOM Error while querying [code: -32000]`, which names neither the selector nor the cause. `element_resolution._reject_invalid_selector` now asks Chrome's own parser (`page_natives.selector_parses`, in the isolated world) when that error comes back, and a selector it rejects fails on the first query with a `ToolError` that names it and points at an XPath for text matching. A selector that parses keeps F-828's retry, and so does a page that cannot be asked.
- Sentry issue FQ: a field re-mounted after the last key (a framework re-render, or a node adopted into another document) made the read-back fail with `Failed to type text: Node with given id does not belong to the document`, after the text had landed. The read-back now goes through `element_resolution.read_current`: a detached read re-resolves the selector and reads the successor within `REFIND_SECONDS` (2 s). Nothing typed or pasted is ever sent again, and when nothing matches the selector any more the error says so. A successor found before the input is focused before its baseline is read, and the read after the input never focuses anything, so a focus listener that rewrites a value is never credited as the input. Before every Enter (an empty line's too) `type_text` focuses the field the page holds then, re-resolving it if it left, so the Enter and the next line reach it; nothing is focused after the last line.
- `click_element` was not affected: it already re-resolves a replaced element through `retry_detached` (T-10034).
- RED on `origin/main` (out of tree): the hermetic tests failed with the exact Sentry messages, and on real Chrome `click_element("button:has-text('Fidelity')")` raised `DOM Error while querying` and the re-mounting input raised `Node with given id does not belong to the document`. GREEN on this branch.

### A close no longer starves the shared backend's event loop on Windows; a stalled loop leaves every thread's stack behind

- On 2026-11-07 the shared backend stopped answering every session three times (after 1.5 h to 48 h). The process stayed up, its log went quiet, `/_stealth/health` timed out, and the proxies' watchdog kept excusing the failed probes because the heartbeat still stamped. One cause is measured: `process_exit._poll_for_exit` asked `psutil.Process.status()` every 20 ms for up to 5 s of every close (prod `close_instance` p50 was 6.9 s, so the whole grace ran on most closes). On Windows that call can never answer "zombie" and is a snapshot of every process and thread on the machine taken with the GIL held: 25-150 ms per call on the fleet PC (~1,500 processes). Beside one thread making it, a 10 ms `asyncio.sleep` woke p99 619 ms / max 810 ms late. Moving it to a worker thread did not help, because what the loop waits for is the GIL.
- `zombie.is_zombie` is now the one place that question is asked, by `process_exit` (both readers), `devtools_port._running` and `browser_cmdline.command_line_is_gone`, and it never asks on Windows. POSIX behaviour is unchanged. `devtools_port.confirm_ours` also skips its whole-machine `children()` walk, which ran on the loop, when the browser is the launched pid itself (every direct launch).
- `loop_stall` arms `faulthandler`'s C watchdog on every heartbeat beat. A loop that misses 10 s of beats gets every thread's stack written to `backend-<pid>-fault.log` (at most 10 dumps per process), and the next beat logs how long the stall was. This works when the GIL is the thing being waited on. On an isolated backend under load, the first dumps showed every remaining stall over 1 s: Chrome's `CreateProcess`, which asyncio's Proactor runs on the loop thread (0.15-2 s per launch here; a follow-up).
- Measured with 3 workers spawning, freezing (suspended Chrome) and closing browsers, plus session churn, against an isolated backend: `/_stealth/health` p90 72 ms -> 13 ms, p99 3.0 s -> 1.7 s, max 5.9 s -> 2.6 s, time spent in answers over 1 s 24.8 s -> 12.4 s. `tests/test_zombie.py` and `tests/test_loop_stall.py` pin it by call count and by a real stall in a child process, not by timing.

### A Chrome launch no longer stops every session on the shared backend while Windows creates the process (T-15385)

- On Windows the backend's `ProactorEventLoop` ran `CreateProcess` on the loop thread for every `asyncio.create_subprocess_exec`: nodriver's `Browser.start` for each Chrome launch, and the idle canary `scheduling_lag` spawns for each health round. On the fleet PC (about 1,500 processes, real-time antivirus) each call held the loop for 0.15 to 2.0 s, for chrome.exe and python.exe alike, and in a 150 s frozen-Chrome load all ten loop stalls over 1 s that remained after #394 were in `subprocess.Popen._execute_child`. Every session on the backend waited through every other session's launch.
- New `embedded/proactor_spawn.py`, installed by `server.py` beside `proactor_accept.install()` (HTTP backend only, Windows only, idempotent): `ProactorEventLoop._make_subprocess_transport` now awaits `windows_utils.Popen` on a dedicated thread (`CreateProcess` releases the GIL, so the loop keeps serving) and then builds the same `_WindowsSubprocessTransport` around the process it got. The exit wait, pipes, protocol and failed-start cleanup are the stock code. `windows_utils.Popen` passes the child's std handles with `close_fds=True`, which Windows implements with `PROC_THREAD_ATTRIBUTE_HANDLE_LIST`, so two spawns on two threads cannot hand each other's pipes to the wrong child. A launch cancelled while `CreateProcess` runs has its child killed and its pipes closed as soon as it exists.
- `tests/test_proactor_spawn.py` drives real children on a real Proactor loop. A `Popen` that takes 0.5 s (off the GIL, as `CreateProcess` does) stalls a 10 ms ticker for the full 0.5 s on the stock loop and for less than half of it with the patch. It also pins: pipes, stdin, stderr and exit code through `communicate`; `FileNotFoundError` for a missing program; a child killed from outside reported as exited; eight concurrent spawns each getting their own output; a launch cancelled mid-spawn leaving no child; idempotent install; and the install site.

### A backend that crashes at start-up is reported, and its calls are answered, instead of waited out for 120 s (T-14185)

- After a reboot on 2026-11-04 every cold start of the shared backend died at import time (`ImportError: MemoryStore requires py-key-value-aio[memory]`, then `ImportError: FastMCP server support is not installed`), 83 times. The cause was in `~/.stealth-mcp/logs/backend-boot.log` and nowhere else: each stdio proxy waited the whole `BACKEND_READY_TIMEOUT` (120 s) for a process that had exited a second after its spawn, logged only `backend did not become ready within 120s` and `backend unhealable after N attempts`, and answered no call, so the client saw a tool call that never returned.
- `singleton._start_server_process` now spawns through `backend_exit.spawn`, which is `backend_launch.spawn` plus a record of the process it made. `backend_probe.await_ready` asks `backend_exit.check` after each failed poll and ends the wait, False and at once, when the process THIS proxy launched for that port has exited. The cold-start lock's own wait (`_wait_for_server`, which holds the lock for up to `STARTUP_TIMEOUT`) asks the same question, so the lock is released within one poll and the heal that follows can respawn instead of sitting out a whole attempt. The exit stays recorded until the next spawn for that port, a ready backend, or the first thing that is not our child answering there, so every wait and heal attempt that follows sees it. It is decisive only after a REFUSED connection (nothing is listening, which our dead child cannot be): a poll that got any HTTP status, or connected and then timed out, met another proxy's backend on that port, so the stale record is dropped and the whole deadline kept; a `ConnectTimeout` (a connect that never completed: nothing answered, nothing was refused) is not a refusal either and takes the same path, which is fail-safe because the wait is only ever longer. Two cases can each delay service by at most one retry: a sibling backend still importing (nothing listens yet, so the poll reads as our child's refusal) and, on Windows, a full listen backlog. A backend that is merely slow is alive and keeps the whole deadline; a backend this process did not launch (adopted, or started by another proxy) is not in the record and is waited on as before.
- It logs one ERROR in the proxy log: the exit code (or `unknown`), the last exception line the backend wrote to `backend-boot.log` since it was spawned, and the boot log's path. The boot log is shared by every boot, so its size before the spawn is kept and only later bytes are read (at most the last 64 KiB): an older crash is never blamed for a new exit, and an exit that wrote nothing says `no exception line`. A log that was rolled since the spawn names no cause (it is another boot's file). The line is capped at 300 characters, stripped of control characters, and `key=value` secrets (UPPER_SNAKE names such as `API_TOKEN`, `Authorization: Bearer ...` and quoted multi-word values included), URL credentials and long opaque tokens in it are redacted.
- While no backend exists, `proxy_selfheal.PendingCalls.wait_refusing` replaces the plain sleep between retries (the queue the client's messages wait in is now handed to `PendingCalls`). When the last wait ended on such an exit AND that exit is of the port the last heal actually waited on (a verdict naming port P while the heal moved to P2 refuses nothing), every call the client sends is answered at once with a JSON-RPC error that names the cause (a new spawn does not clear it, so the retry wait that follows a respawn still refuses with the last cause until that spawn is ready or has exited) (`'tools/call' was not run: the backend this proxy launched exited with code 1 before it was ready: ImportError: ... (boot log: ...)`), instead of hanging until the next retry. The retries go on, and a call after the backend returns works. While a verdict stands, calls are refused for up to `RETRY_MAX_SECONDS` (60 s) even if another proxy or the CLI has brought a backend up meanwhile; the next retry finds it and re-bridges. With no known exit nothing changes: the calls wait for the backend as before. `backend_exit` is imported lazily by the proxy's wait paths, so its `psutil` import is not on the stdio proxy's cold start.
- `tests/test_backend_exit_before_ready.py` pins it: the early return and the ERROR's content, an older crash not blamed, the report being once-only, the exit staying recorded, the lock wait giving up, a slow-but-alive backend and a backend we did not launch keeping the deadline, the cap and the redaction, the refusal being port-scoped, and the client's first refusal arriving within one heal attempt through the REAL `ensure_server_running` (cold-start lock and thread included) and `_proxy_streams`. Every test in the file reaches the backend spawn through a fake seam that raises if it is called after the test ended, and the paths the helpers write stay under `tmp_path` for the life of every thread the test caused.

### Captcha checkboxes are clicked for the agent: `enable_captcha_auto_click`

- **Captcha auto-click** (`enable_captcha_auto_click`): a background monitor detects Cloudflare Turnstile, Google reCAPTCHA v2, and hCaptcha checkboxes and clicks them automatically, as a trusted coordinate click (`Input.dispatchMouseEvent`), not a solve. Agents no longer need to stop and ask "should I click the captcha?".
- `disable_captcha_auto_click` stops the monitor and `get_captcha_status` reads whether it runs and which widgets it has clicked. The tool count is now 100 across 13 sections; `--disable-captcha` turns the section off and `--minimal` leaves it off.
- It clicks the checkbox and nothing else: image puzzles and sliders are the provider's escalation and stay with the caller, and only widgets in the top document are found.

### Dependencies: pydantic 2.14.3, sentry-sdk 2.74.0, anyio 4.16.0, ruff 0.17.4, ty 0.0.99, pytest-asyncio 1.4.1.post1

- Takes Dependabot #400, #401 and #403 unchanged. The runtime pins move: pydantic 2.14.2 -> 2.14.3 (with pydantic-core 2.50.2 -> 2.50.4), sentry-sdk 2.73.0 -> 2.74.0, anyio 4.15.1 -> 4.16.0.
- Dev only: ruff 0.17.3 -> 0.17.4, ty 0.0.95 -> 0.0.99, pytest-asyncio 1.4.1 -> 1.4.1.post1. #403 bumps `softprops/action-gh-release` in `publish.yml`, and this is the first release to run it.

## 2.1.59

### Dependencies: pydantic 2.14.2, pydantic-settings 2.16.2, starlette 1.10.0, websockets 17.4, pytest 9.2.0, pytest-asyncio 1.4.1, ruff 0.17.3, ty 0.0.95 (T-12695)

- Takes Dependabot #389's `minor-and-patch` group unchanged. The four runtime pins move: pydantic 2.14.1 -> 2.14.2 (with pydantic-core 2.50.1 -> 2.50.2), pydantic-settings 2.16.1 -> 2.16.2, starlette 1.9.0 -> 1.10.0, websockets 17.3 -> 17.4. pydantic 2.14.2 fixes GHSA-qpmf-fgh3-ff25 and GHSA-3r8g-cqwr-jr29; in `model_validate_json` a key that matches only an unused alias or field name now counts as extra data. The only JSON validation on our path is mcp's `JSONRPCMessage`, whose models have no aliases, and `settings.py` is validated from a dict, so neither changes. websockets 17.4 fails a message split into more than 4096 frames (`TooManyFragments`, close code 1009, adjustable through `WEBSOCKETS_MAX_FRAGMENTS`) even with `max_size=None`, and a `ConnectionClosed` now consistently carries the exception that dropped the connection as its `__cause__`, which can change the Sentry grouping of a `ToolError` raised over one (`tool_error_fingerprint` reads the cause types); nothing catches it by anything but its class. Nothing in starlette 1.10.0 changes our path: only the fastmcp/mcp auth handlers parse forms and we configure no auth; nothing compares multidicts; `backend_token`'s middleware is pure ASGI and always sends `headers`; and the only exception handlers are Starlette's defaults, whose exceptions are new for each request.
- Dev only: pytest 9.2.0 makes `indirect`, `ids` and `scope` keyword-only in `parametrize` (none of the 389 calls in `tests/` passes them positionally); pass, skip and deselect counts in every lane the PR ran equal main's run 41237157732. ruff 0.17.3 adds no stable rule; ty 0.0.95 reports the same 173 warnings as 0.0.91.
- Dependabot's single-package updates of mcp (2.3.0), fastmcp (4.1.4) and fastmcp-slim (4.1.4) could not be resolved: fastmcp 3.4.11 requires mcp < 2.0 and pins fastmcp-slim to its own version, so the three can only move together (a fastmcp 4 migration). They are not part of this release.

## 2.1.58

### A seedless disposable clone retries a failed launch like a seeded one (T-11911)

- `spawn_browser` retries a failed launch up to `_SPAWN_ATTEMPTS` = 3 times, onto a fresh clone each time, but the loop re-raises as soon as `clone_storage._fallback_profile_selection` answers None. For a `clone` role it answered None whenever `master-snapshot` did not exist and no usable seed session was configured (`fleet_session.clone_seed` found none, including a configured one that cannot be used): every brand-new install and every CI session root. Such a spawn got ONE launch attempt where a seeded one got three. On main's push run 41196074989 (ce68003, macOS) Chrome launched but never answered `/json/version` inside `browser_connect`'s 30 s patience, and the spawn failed after that single attempt with nodriver's "Failed to connect to browser".
- `_fallback_profile_selection` now re-selects such a clone through `resolve_profile_selection` with no seed override, which is the path the first selection took: an empty seed with `seed_warning` set when no master profile exists, or `live-default-fallback` (a read-only copy of the live master, with no warning unless a configured seed session could not be used) when a master exists but no snapshot does, with the same `retry` / `seed` clone suffix as the seeded retry. The existing loop, F-860 reap and `_release_clone_dir` apply unchanged. A named or explicit session and the held shared (`default`) session behave exactly as before: the named one is retried onto the same directory, the held shared one with no seed still does not retry.
- The F-860 reap WARNING (`spawn_leak._kill`) now also says which TCP ports the launched pid was listening on at that moment (`listening on TCP ports: 9222,...`, `none`, or `unknown` when reading them raises anything, e.g. `AccessDenied` or a pid already gone; the read never stops the kill), so the next "launched but never connected" failure says whether Chrome ever opened its debugging port.
- `tests/test_seedless_clone_retry.py` pins the retry, the three-attempt exhaustion (all three errors reported, each failed attempt's clone released), the unchanged named and held-shared cases, and the new log field; two nodes in `tests/test_spawn_leak.py` pin the field through `reap_launched_browsers` (logged before the kill, and `unknown` with the kill still done when the read raises). Two older pins that had encoded the None answer (`test_clone_with_no_snapshot_returns_none`, the `[none]` case of `test_a_retry_never_replaces_the_original_error_with_the_seeds`) now assert the retry selection.

## 2.1.57

### A disposable clone that stays hung says so again, and `list_instances` shows it (T-11617)

- `clone_probe` logged ONE ERROR at a clone's first missed probe and then nothing until a probe passed (`if instance_id in self.records: return`). On 2026-10-30 the `lawsuit` clone logged at 19:22:37 (`fresh_cdp` and `own_cdp` `Browser.getVersion` both unanswered, i.e. the browser process was hung), Windows showed it "Not Responding" at 21:11 and the owner closed it at about 21:15: about 112 min of hang with no log line and no tool surface.
- `CloneProbe.records` now holds an `Incident` (the first miss's record, its wall-clock start, and the consecutive failed rounds). From the 3rd consecutive failed round (`ROUNDS_BEFORE_REPEAT` = 3, 4 min after the first miss at the 120 s round) an open incident logs ERROR `<id> still unresponsive since HH:MM:SS (N min, k rounds); last probe failed (<failure>)`, then again every `REPEAT_SECONDS` = 1800 s. Over the lawsuit clone's 112 min that is 4 more lines (at about +4, +34, +64 and +94 min, as a round takes 120 s plus its probe time) after the first miss's one, where there were none. The fingerprint is `("frozen-clone", "still-unresponsive")`, a new site in `forensic_errors.SITES`, so it is its own Sentry issue and not one per message.
- Every failure `BrowserHealth._judged` does not excuse counts, not only a dead browser process: the judgement already is the starvation test, and a page-level hang is as unusable to the owner; the first miss's capture says which it was. No capture is re-run and no CDP call is added to a round. A round `scheduling_lag.ExcuseBudget` excuses advances nothing (past its 300 s ceiling it counts), and a passing probe ends the incident, which starts again from one.
- A passing probe logs `answers probes again after N min unresponsive (k rounds)` (it said only `answers probes again`).
- `list_instances` adds `unresponsive_since` (ISO-8601 UTC, seconds) and `failed_rounds` to the entry of a clone with an open incident, through `browser_health.open_incidents()` and `CloneProbe.open_incidents()`; every other entry is byte-for-byte what it was (no null keys). The SOFT golden `tests/goldens/tool_surface.json` changes in exactly one place, deliberately: the `list_instances` description. It gains the sentence naming these two keys, and its existing Returns text was compressed to keep `browser_management.py` at its 1000-line cap (e.g. "the same answer `get_active_tab` gives" became "as `get_active_tab` answers", "only ever carries the `last_navigated_*` pair" became "only carries `last_navigated_*`"; meaning unchanged). No input or output schema changes.
- Capture only, as T-1665: nothing is healed, closed or relaunched. Persistent-profile browsers keep their own failure counter and heal path and are not shown in these fields.
- Pinned by `tests/test_clone_probe.py::TestAnIncidentThatGoesOn` (8 nodes: the 3rd round and not before, the local-time `since`, the repeat at the interval and not every round, a starved round advancing nothing and counting past the ceiling, the recovery line and the clear, the next incident counting from one, `open_incidents`) and `tests/test_list_instances_live_state.py` (2 nodes: the incident on its own entry only, no health loop). Updated on purpose: `test_it_is_one_shot_per_incident` (2 misses: the 3rd failed round now speaks), the `.record` reads and the recovery line in `test_clone_probe.py`, `test_clones_are_probed_and_never_healed`, and the `FrozenCloneError` call-site census in `test_observability_fingerprint.py` (1 to 2). `browser_health.py` and `browser_management.py` each stand at exactly 1000 lines.

### A process psutil cannot name no longer fails `spawn_browser` (T-11618)

- On macOS (psutil 7.2.2) `spawn_browser` failed with "Failed to spawn browser: <built-in function proc_cmdline> returned a result with an exception set" (CI run 41175641204). `profile_lock.profile_hold` calls `process_cleanup._get_browser_pids_for_profile`, which walked the process table with `psutil.process_iter(["pid", "name"])`; psutil reads those names inside its generator, and on macOS `name()` falls back to `cmdline()`, which raised `SystemError` for one process. An error raised there ends the generator, so no `try` in the loop body saw it and the whole scan, and the spawn, failed.
- `browser_cmdline.named_processes()` is now the one walk of the process table: it calls `psutil.process_iter()` with no attrs, reads `name()` per process, and skips a process whose read raises `psutil.Error`, `OSError` or `SystemError`; a skip other than a vanished or not-ours process (`NoSuchProcess`, `AccessDenied`) logs one warning naming the pid and exception type, so a holder dropping out of a scan leaves a trace. It reads the name only, as before; `cmdline` is still read lazily for browser-named processes. The same shape existed in `process_cleanup._get_active_browser_profile_dirs` and `spawn_exhaustion.live_chromium_processes`; all three go through it, and `process_cleanup.py` is 1 line shorter (cap 1006 to 1005).
- A `SystemError` from `cmdline()` of a browser-named process was already caught by the loop's `except Exception` (logged as a warning, scan continues); it is pinned, not changed.
- Pinned by `tests/test_named_processes.py` (15 nodes, including one against real psutil that `as_dict` lets `SystemError` out, and six on which skips are logged), `tests/test_process_cleanup.py::TestScansSurviveAnUnreadableProcess` (4 nodes) and `tests/test_spawn_exhaustion_hint.py::test_a_process_whose_name_cannot_be_read_does_not_end_the_count` (2 nodes). On the unmodified source 4 of those 6 call-site nodes fail with `SystemError` / `OSError` (the two `cmdline` variants already passed). The process-table doubles are now `fakes.PsutilProc` / `fakes.psutil_process_iter` (new), which iterate as psutil does, reading requested attrs inside a generator; `test_spawn_exhaustion_hint.py`'s hand-rolled `.info` doubles are built on them.

### A `close_instance` cancelled while it waits for the session-restore exchange no longer kills Chrome (T-11521)

- `login_persistence.settle_session_restore` is the first await after Phase 1 popped the instance (`browser_manager.py` `close_instance`), BEFORE `Browser.close` is sent, and it is reached only for a profile the caller named (`start_session_restore` starts nothing for a clone or an unnamed spawn, `login_persistence.py`), i.e. `default`, `fleet` and the other named sessions, the ones that hold logins. Its cancel arm ran `process_exit.terminate` on the spot (terminate, kill, SIGTERM), so a caller giving up during the wait (at most `PREF_TIMEOUT_SECONDS + _CANCEL_GRACE_SECONDS` = 62 s in the first wait with the default bound, then up to `_CANCEL_GRACE_SECONDS` = 2 s more in the second) made a terminate the first thing that happened to a browser we were asked to close, while its cookie store could be mid-commit: the F-910 login loss that T-10842 removed from Phase 2 and 2b.
- The arm now cancels the exchange, marks the connection closed and re-raises. `close_instance` awaits the wait inside the same `try` as Phase 2 and 2b, so the one `CancelledError` handler (T-10842) hands the browser to `_finish_close`: `Browser.close`, Chrome's own exit grace, then the one Phase 3 `_end_browser`, which kills only a Chrome still running after the grace. No second copy of the teardown.
- The uncancelled close waits `_CANCEL_GRACE_SECONDS` (2 s) after cancelling a hung exchange, so the exchange can close its `chrome://settings` tab before `Browser.close`; the cancelled path now gets the same wait: `_finish_close` runs `login_persistence.wind_down` first (bounded by that grace, errors suppressed, a no-op when nothing is pending), so Chrome does not save its session with the settings page open and restore it next launch (the T-9479 stray tab). The cancel arm also logs the same "session cookies may not survive the close" warning the timeout path logs.
- The second wait (the exchange's own cancel grace, after the first gave up) had no handler at all: a close cancelled there left the claimed browser running and untracked, with its connection still open. It is inside the same `try` now.
- Pinned by `tests/test_session_restore_off_the_spawn_path.py::TestACloseWaitsForAPendingExchange::test_a_close_cancelled_while_it_waits_gives_chrome_its_exit_before_any_kill` (4 nodes: cancelled in the first or the second wait, with Chrome exiting in the grace or still running) plus `test_a_cancelled_close_lets_the_exchange_close_its_tab_before_browser_close` (without `wind_down` the log has no `exchange cancelled` before `browser.close sent`: `ValueError: 'exchange cancelled' is not in list`). The second-wait nodes replace the settle's `_still_running` seam, not `asyncio.wait`. The 4-node test replaces `test_a_close_cancelled_while_it_waits_still_ends_the_browser` (it asserted the immediate terminate). On the unchanged source the first-wait nodes fail with `AssertionError: ['terminate', 'exchange cancelled']` and the second-wait nodes with `the connection was left open for a lingerer`. `browser_manager.py` stays at its 1400-line cap (net 0); `login_persistence.py` drops its `process_exit` import and the `_KILL_RETRIES` constant.

## 2.1.56

### Test-only: `paint_hold` state is reset around every test (T-9542)

- Test-only, no product change. `test_paint_hold.py::test_a_closed_tab_is_forgotten_and_its_timer_task_ends` failed under `-k 'login_persistence or browser_manager or spawn or profile or close'` with a leftover `T-faketab` hold: tests that drive a tool through `tab_binding.tab_for_caller` with `FakeTab` leave a hold in `paint_hold._held` (process-global), and only `test_paint_hold.py` cleaned up. `tests/conftest.py` now clears `_held` (ending the release timers) and `_browserless_caller_owned` (the caller-owned marks of a tab with no browser; T-10848 moved the others onto the tab's browser, which goes with it) before and after every test; `tests/test_paint_hold_isolation.py` runs a leaker and then a victim in one session and fails without the fixture.

### A tool cancelled just as its inner call answered stays cancelled on Python 3.11 (T-10690)

- On CPython 3.11 `asyncio.wait_for` returns the inner result when the outer task is cancelled after the inner future finished but before the waiter resumed, so the cancellation is lost; 3.12 and later build `wait_for` on `asyncio.timeout` and re-raise. The package supports 3.11, and 54 `asyncio.wait_for` calls in 22 modules bounded its awaits: every step of `click_element` (the probe's arm and read, the synthetic click, each mouse event), the CDP wrapper `_with_cdp_timeout`, navigation, `close_instance`, the health probes and the proxy forwarder among them. A `click_element` cancelled at that instant (a shutdown) went on to arm the probe or send input as if nothing had happened. All 54 are now `async with asyncio.timeout(seconds):`, the form T-10284 gave `page_natives._release_bounded`. `TimeoutError` is one class on 3.11 and later, so no `except` changed, and the `TimeoutError` that comes out is still raised from the `CancelledError` that stopped the await, which `expected_events` reads. The awaited work now runs in the caller's task on 3.11, as it already did on 3.12 and later.
- Pinned by `tests/test_click_cancel_after_reply.py` (5 nodes: the probe's arm, the probe's read, the synthetic click, one mouse event, and a whole `click` whose arm answers as the caller is cancelled, which then sends no input). Each holds the caller inside the bounded await, then in one loop turn lets the reply in and cancels the caller. On Python 3.11.14 against the previous source all 5 fail (the caller ends not cancelled); with the change all 5 pass. On 3.13.11 all 5 pass on both, because 3.13's `wait_for` is already `asyncio.timeout`. `tests/test_no_asyncio_wait_for.py` (12 nodes) fails on any `asyncio.wait_for` under `src/` however it is spelled (a call, a bare reference, the module imported under another name, `from asyncio import wait_for`, `asyncio.tasks.wait_for`, `getattr(asyncio, "wait_for")`); against the previous source it names 54 sites.
- `asyncio.timeout(<= 0)` STARTS the awaited call and cancels it at its first await, where `wait_for` never started it, so three guards keep a non-positive bound from sending work and then reporting a timeout. (1) `client_roots_timeout_seconds` of 0 means "never ask the client": it is skipped explicitly, so no `roots/list` is written (`test_a_zero_bound_sends_no_request`, red without the guard, and the `TimeoutError awaiting roots/list` warning is no longer logged for 0). (2) `_with_cdp_timeout` takes a per-call `timeout` of 0 or less as "the default" (30 s), where only 0 was before; with `-1` the old source reported a timeout after the operation had started, and now it runs (`test_a_non_positive_bound_means_the_default_and_starts_nothing_early`, 3 cases, 2 red on the previous source). (3) `CDP_OPERATION_TIMEOUT_SECONDS`, `EXECUTE_SCRIPT_TIMEOUT_SECONDS` and `BROWSER_STATE_TIMEOUT_SECONDS` are now `gt=0` and a non-positive value is refused at load, naming the variable (`test_a_non_positive_bound_is_refused_at_load`, 9 cases, all red on the previous source); `.env.example` and the README tables document 30, 10 and 10, and no doc or test promised 0 there. Every other bound that reaches `asyncio.timeout` is a constant, a `max(..., positive)`, or already guarded (`navigate`'s `remaining <= 0` raise, `navigation_milestone`'s `left <= 0`).
- Tests that stood on `wait_for` moved with it. `tests/test_cdp_timeout.py`'s F-164 scan now looks for the `asyncio.timeout(` blocks, since a scan for `wait_for` would find none and pass over a second mechanism (with the `# F-164 non-CDP` markers removed from `debugging.py` it names `debugging.py:73` and `:122`). The spies in `tests/test_login_persistence.py` and `tests/test_session_restore_off_the_spawn_path.py` record the delay `asyncio.timeout` is handed. `tests/test_python_exec_timeout.py` fires the real timeout over a script that never answers, instead of replacing `wait_for` with a function that raises (both nodes failed against the new source on 3.13.11 until rewritten). `tests/test_browser_health.py::test_a_probe_that_hangs_is_bounded` bounds its own `check_once()` with `asyncio.timeout` instead of `wait_for` and keeps its exactly-one-warning pin: the test's own `wait_for` spent loop turns on 3.11.14 in which the capture task finished and logged a second warning (2 warnings, was 1); the pin now passes 4 of 4 on 3.11.14 and 3.13.11.
- `ty` read `await stop_coro` in `close_instance`'s Phase 3 (since T-10842 `BrowserManager._end_browser`) as awaiting an `object` once the result is assigned inside the timeout block (`_blocking_teardown` is annotated `object | None`), so the guard is `asyncio.iscoroutine(stop_coro)`, which is what `_blocking_teardown` sets it under. `browser_manager.py` goes from 1426 to 1425 lines and its cap is ratcheted down to match: the function-local `import nodriver.cdp.browser as cdp_browser` (2 lines) became `uc.cdp.browser`, which the module already used for `uc.cdp.target` (since T-10842 the send is `process_exit.ask_to_close`). `src/` is 25 files, +167 -183 lines.

### A `close_instance` cancelled in its graceful teardown no longer leaves Chrome running (T-10842)

- `close_instance` pops the instance in Phase 1, and `CancelledError` is not an `Exception`, so a close cancelled in Phase 2 (the tab loop, the `Browser.close` send, `aclose`) went past every handler there and left the browser process running with nothing tracking it; since T-9551 its proxy forwarder was closed in the `finally` too, so the orphan also lost its proxy. A cancel in Phase 2b's wait for Chrome's exit did kill the browser, but `process_exit.settle` terminated it synchronously right after `Browser.close` went out, while Chrome was committing its cookie store, which is the F-910 login loss. Both windows now work the same way: `close_instance` re-raises the `CancelledError` at once, and a task held by `BrowserManager._run_in_background` runs `BrowserManager._finish_close`. That calls `process_exit.finish_close` (`Browser.close`, bounded to 2 s and not sent when the socket is already gone, because nodriver's `send` would reopen it to a Chrome that is leaving; then `process_exit.settle`, Chrome's own exit), then Phase 3, which a normal close runs too (it is now `BrowserManager._end_browser`: `_blocking_teardown` in a worker thread under `CLOSE_KILL_TIMEOUT`, so the pid-registry record and a clone's profile directory are finalized and an adopted browser is killed by its registry pid). Nothing is killed before the grace, and errors in the background half are suppressed. Phase 3 runs only after the grace returns: if the background task is itself cancelled during it (a backend shutdown), nothing is killed, because Chrome was asked to close and is committing its cookies; startup recovery reaps a clone and a persistent profile is spared. `settle` no longer terminates on a cancellation (its only callers are `close_instance` and `finish_close`); `settle_session_restore`'s own cancellation arm is unchanged.
- Phase 2 (`graceful_close`: the tab loop, `ask_to_close`, `close_connection`) moved from `browser_manager.py` into `process_exit.py`, and `_close_proxy_forwarder_ref`, a two-line helper with one caller, is inlined; `tab_open._dropped` is now `tab_open.dropped`. `browser_manager.py` goes from 1425 to 1400 lines and its cap is ratcheted down to match; `close_instance` no longer needs its `noqa: C901,PLR0912,PLR0915`. `process_exit.py` imports `nodriver`, `tab_close` and `tab_open` now, so its docstring no longer calls it a `psutil` + stdlib leaf.
- Pinned by `tests/test_close_instance_offload.py::test_a_close_cancelled_before_phase_three_gives_chrome_its_exit_first` (8 nodes: a cancel in the tab loop, during the `Browser.close` send, during `aclose` and during Phase 2b's wait, each with a Chrome that exits within the grace and one that does not), `test_a_failure_while_finishing_a_cancelled_close_never_escapes`, `test_a_shutdown_during_the_background_grace_kills_nothing` and `test_a_cancelled_grace_does_not_kill_the_browser` (which replaces the F-910 test that pinned the old terminate). Each matrix node asserts that the cancellation propagates before any grace or terminate, that exactly one `Browser.close` is sent (none after `aclose`), that terminate follows the grace and happens only for a Chrome still running, and that Phase 3's `kill_browser_process` ran. Against the first version of this change the 10 earlier nodes fail, and the shutdown node fails against a `_finish_close` that ran Phase 3 in a `finally` (`['close', 'terminate']`); with the change all pass.

## 2.1.55

### joserfc 1.7.7 in the lock: the security audit found CVE-2026-119284 in 1.7.5 (T-11363)
- The security audit (pip-audit 2.10.1 over the `uv export` of `uv.lock`) failed on the 2.1.55 release PR with one known vulnerability: joserfc 1.7.5, CVE-2026-119284, fixed in 1.7.6. joserfc is not a direct dependency; fastmcp-slim and authlib pull it in.
- `uv lock --upgrade-package joserfc`, run with uv 0.13.6, moves only joserfc (to 1.7.7, the latest); `uv.lock` is the only file that changes besides this entry. The same audit over the new lock reports no known vulnerabilities.

### A re-attach no longer adopts Chrome's own stray tab, and a cancelled close no longer leaks the proxy (T-9551)

- A re-attach (a new backend taking over a persistent-profile browser a dead one left running) stored `browser.main_tab` as the instance's tab, which is the first page nodriver lists. When a backend died inside the first-launch session-restore exchange's 0.6-2.3 s window (T-9479), that was the stray `chrome://settings` page Chrome had just opened (4 of 4 live runs), and every tool that acts on the stored tab ran against it. `tab_open.initial_tab` now answers nodriver's own pick unless that page is Chrome's (`chrome://`, `chrome-untrusted://`, `devtools://`), in which case it is the first page that is not; a browser with only Chrome's pages still answers its first. It does not depend on the order pages are listed in, and a tab the caller switched to, or one `navigate` recycled to, stays the instance's tab. Spawn's `browser_connect.first_page` now reads the same helper, so there is one answer to "which page is this browser's tab". `browser_pids.json` records no target id and its schema is unchanged. Pinned by 8 unit nodes in `tests/test_browser_reattach.py` and one in `tests/test_browser_connect.py`, and by a real-headless-Chrome node, `test_a_re_attach_does_not_store_chromes_own_tab`.
- A `close_instance` cancelled while it waited for the session-restore exchange, or during the graceful CDP teardown, left the authenticated proxy forwarder that Phase 1 had popped listening on its local port for the life of the backend, because `CancelledError` is not an `Exception` and the close sat after both. It now closes in the close's `finally` (so it also closes after Chrome has left, where it used to close before the exit grace). `AuthenticatedProxyForwarder.close` is now bounded: it drops its open client connections first (`Server.close_clients`, Python 3.13+) and waits at most `CLOSE_BUDGET_SECONDS` (2 s) for the listener. Before, on Python 3.12.1+, `wait_closed` waited for every connection: an idle one held it 4.8 s (measured), and a live CONNECT tunnel holds it as long as Chrome keeps it, so a close cancelled before Chrome had left could not finish. The unused `BrowserManager._close_proxy_forwarder` is removed; `browser_manager.py` goes from 1431 to 1426 lines and its cap is ratcheted down to match.

### Test-only: the boot-crash test waits for the child, not for a 10 s window (T-9675)

- No product change. `tests/test_singleton_backend_logging.py::TestBootLogRedirect::test_boot_crash_is_captured` polled the boot log for 10 s after launching the detached crashing child, and failed with an empty log on a lane whose process starts took 9-12 s. It now waits on two events instead: the injected crash text appearing in `backend-boot.log` (success, as fast as the child) or the child exiting (its output is on disk or never will be, so the last read is the answer), with a 120 s ceiling for a child that does neither (killed before the failure). The wait is now one shared helper, `fakes.boot_log_when_settled`, also used by `tests/test_backend_launch.py` (whose fixed 30 s `_wait_for` had the same flaw). It checks the child's identity (its command line must carry a string only it has), so a Windows pid reused by a stranger counts as "gone" and is never waited on or killed, and it retries a transient `PermissionError` on the read. A child made to sleep 12 s before crashing fails the old test at 10.15 s with an empty log and passes the new one at 14.4 s; a launch that drops the boot-log redirect (`boot_log` replaced by `None`) still fails the new test, with the same empty log, after 2.8 s (the child's own run) rather than at a deadline. On this host the test's own time is unchanged: 0.47-2.33 s (median 0.86 s) over 6 runs, against 0.53-1.74 s (median 0.98 s) for the old one. There is nothing to warm: the child is a bare script that imports nothing of the package, so a bytecode cache plays no part in its start.

### The failed-launch grace test ages its marker from the clock at the check, not from a stale mtime (T-10841)

- No product change. `test_one_nothing_can_reap_holds_for_the_grace_only` failed once in the 2.1.54 release lane (head 8cfd54d: 1 failed, 6191 passed) on `assert aged(grace - 2) is not None`. Its `aged` helper dated the launch marker from the mtime the marker had when the failed launch wrote it, while `profile_hold` compares against the wall clock, so any lane that spent more than 2 s between that write and the check read `grace - 2` as already expired. Isolated it passed 3 of 3 (0.8-1.45 s). The ageing is now one helper, `age_marker`, that takes the date from the clock at the check, and a new node, `test_a_slow_lane_between_the_write_and_the_check_does_not_age_it`, sleeps 2.2 s between the write and the check: against the old mtime-relative ageing it fails (2.51 s), with the fix it passes (2.54 s). The whole file runs 35 passed in 8.2-11.8 s here (one review run saw 21.3 s). The grace test now also pins the back-date `_release_launch(failed=True)` writes (the marker's mtime must sit `LAUNCH_BUDGET_SECONDS - FAILED_LAUNCH_GRACE_SECONDS` before the failure), so a product that stops back-dating, or back-dates by another amount, fails it; the two grace assertions themselves are unchanged.

### A bad `resource_type` in a dynamic hook is refused with the valid list; a valid one now matches (T-9478)

- `create_dynamic_hook` with a `resource_type` that is not a CDP `ResourceType` (e.g. `"scripts"`) used to fail inside `setup_interception`, which swallowed it: with a tab armed the caller read the misleading "could not be armed" error, with none armed the hook was stored and never matched. It is now a `CallerError` listing the 19 valid types as Chrome and our docs spell them (`Document`, `XHR`, `WebSocket`, `EventSource`, ...), raised before the hook is stored. A type is accepted by its CDP value or its member name (`WebSocket` or `WEB_SOCKET`), in any case; 6 of the 19 differ between the two (`TextTrack`, `EventSource`, `WebSocket`, `SignedExchange`, `CSPViolationReport`, `FedCM`).
- A `resource_type` requirement never matched a real request: the request carried `str(ResourceType.XHR)` (`"ResourceType.XHR"`) while the requirement is the CDP value (`"XHR"`). It now carries the CDP value, and the requirement is read through the same lookup that validates it, so what is accepted is what matches. Chrome reports a page `fetch()` as `XHR`, so a hook for it names `XHR`, not `Fetch`. An explicit `"resource_type": null` means no filter (it used to be stored and then match nothing).
- A bug in `create_hook` was reported twice at ERROR (our own `log_error` and FastMCP's `logger.exception`); it is now reported once.

### One Sentry issue for an element that left the page, whichever way Chrome said so (T-11043)

- T-10034 (2.1.54) gave each tool error one Sentry issue, but the click `ToolError` "Failed to click element: '#b' left the page each time it was resolved, before any input was sent, so nothing was clicked; query it again once the page settles" was still two issues under 2.1.54: STEALTH-CHROME-DEVTOOLS-MCP-EY (12 events), whose root cause is Chrome's `ProtocolException: No node with given id found` raised in `page_natives._in_frame`, and -EZ (3 events), whose root cause is `ElementDisconnected: '#b' is no longer in its document` raised in `dom_handler._aim`. Under 2.1.53 the same pair was -EV and -EW. Which one a click gets is a race inside Chrome, and both are classified as "the element left the page" by `element_resolution.detached_element`, but the fingerprint named the cause types and the cause's raise site, so the two paths differed in both.
- The fingerprint now asks that same classifier: the first cause under the `ToolError` that `detached_element` calls a departure is one cause element, `ElementDeparted`, ending the chain, and the frame is the raise site of the link above it (the `ToolError`'s own). In production the click's outer `ToolError` (`Failed to click element: ...`) is raised inside an `except` with no `from`, so the inner `ToolError` rides along as its context and the chain is `ToolError > ToolError > <departure>`. Measured by driving `DOMHandler.click_element` with the real re-run loop, both paths (and a `FrameGone`, and Chrome's `Cannot find context with specified id`) now fingerprint as `["tool-error", "click_element", "ToolError", "ToolError>ElementDeparted", "stealth_chrome_devtools_mcp.embedded.dom_handler.DOMHandler.click_element"]`; a departure after input went out is `ToolError>ToolError>ElementDeparted` at `DOMHandler._dispatch_click`. "Cannot find context" and `FrameGone` are departures to `detached_element` in every tool, so another tool's error with that reply is also `ElementDeparted`; the tool name in the fingerprint keeps different tools apart. The event itself is unchanged and still carries the whole chain, Chrome's reason included. Every other cause keeps its own type and frame.

### A screencast tab closed by close_instance, a crash, a relaunch or close_tab no longer stays in paint_hold's set (T-10848)

- `paint_hold._caller_owned` (the targets whose caller runs their own screencast) was a module-level set of target ids, removed only by `forget` (`close_tab`) or the caller's stop. A tab lost any other way (`close_instance`, a crash, the page closing itself, a relaunch) left its id there for the life of the backend. The ids now live on the tab's browser (`tab_open`'s per-browser state), so they go with the browser on close, crash and relaunch, and the `close_tab` tool clears its tab's id from the live browser. Remaining gap: a tab that closes itself (or is closed by another tab) while its browser lives keeps its id until that browser goes; ids are unique, so nothing misbehaves. Five tests in `tests/test_paint_hold.py` use real nodriver `Browser`/`Tab` objects (28 tests in that file).

### Test-only: hermetic cloner tests no longer sit out a 10 s timeout (T-10957)

- Sixteen hermetic tests in `test_animation_honesty.py`, `test_cloner_schemas.py`, `test_animation_schema_v2.py` and `test_cloner_error_convention.py` each took 10.1 s (about 162 s together) in the full `-m "not integration"` run (6192 passed, 22 skipped, 996 s). Cause: a `FakeTab` with `select_result=None` is a selector that matches nothing, so `element_resolution`'s own poll (`_DEFAULT_WAIT_SECONDS = 10.0`) ran its full default before answering "not found". `instant_element_wait` (`tests/conftest.py`) is now the one home for zeroing `element_resolution`'s settle, wait and poll constants: the four cloner modules and the five DOM-resolution modules (`test_dom_handler.py`, `test_element_left_the_page.py`, `test_element_resolution.py`, `test_page_natives.py`, `test_xpath_dispatch.py`) all opt in through `pytestmark`, and the five file-local `_instant_backoff` copies are gone. The nine modules pass the same 553 tests before and after. Production timeouts are unchanged.
- `test_cdp_timeout.py::test_zero_timeout_uses_default` took 30.01 s sitting out the real `CDP_OPERATION_TIMEOUT`; it now runs with two patched defaults (1.5 s and 7.25 s) and asserts the value handed to the wait is each one, so a literal fall-back cannot pass; each case takes 0.12 s.
- The full `-m "not integration"` run went from 996.06 s to 867.45 s, with the same 6192 passed and 22 skipped. Five `test_chrome_cold_start_probe.py` tests (10-29 s each, real-process probes) are now the slowest and are not touched here.

## 2.1.54

### One Sentry issue per defect: freezes and tool errors get a stable fingerprint (T-10034)

- Seven `HungBrowserError` events in the project's Sentry (STEALTH-CHROME-DEVTOOLS-MCP-ES, -EJ, -EF, -EE, -DY, -DQ, -DB) were seven issues, because the report is logged at ERROR and never raised, so it has no stack and Sentry grouped it by a message that embeds the instance id, uptime (`uptime=71999s`), process counts, `free_ram=33.11GB`, paths and step timings (`evaluate=15070ms`): the freeze rate could not be read off the issue list. `observability._scrub_event` now sets the event's `fingerprint` from the live exception (`_stable_fingerprint`): `HungBrowserError` and `FrozenCloneError` are `forensic_errors.ForensicError`s that carry their kind and the stable cause the call site passes (for the probe heal: `["hung-browser", "heal TimeoutError at evaluate"]`), so the same step and error type is one issue whatever the instance, uptime or timings, and a different step, error type or site is another. The message, the exception and the scrub are unchanged.
- One click `ToolError` title ("Failed to click element: '#b' left the page each time it was resolved ...") was three issues (-EV 15 events, -EW 5, -ET 1): the same `ToolError` over a `ProtocolException` in two and an `ElementDisconnected` in the third, and different source lines per release (`dom_handler.py` 330/313 in 2.1.50, 331/314 in 2.1.53), all of which Sentry's stack grouping reads. A `ToolError` that ships is now fingerprinted from program-controlled facts only, never from its message: `["tool-error", tool, ToolError type, "Cause>Cause", "module.function"]`, the tool named by the log line (`Error calling tool 'click_element'`), the exception types under the `ToolError`, and the innermost frame of our code in the deepest cause's traceback (else the `ToolError`'s own raise site; with none, the tool and the types alone), with no line number. So -EV and -ET (same tool, same `ProtocolException`, same function at other lines) are one issue; -EW stays its own, since its root exception is a different type; the same message from two tools, or raised in two functions, is two issues. A message can carry what the caller typed (`click_element(text_match="my password is swordfish")` is raised as `find 'my password is swordfish'`, which no redaction rule can tell from prose) or an install path with spaces, so none of it is read. Nor is anything else a caller's code can set: `create_python_binding`, dynamic hooks and `execute_python_in_browser` run it in the backend, and a file name, a `__module__`, a `__file__` and an attribute on an exception are all text it can write by accident or intent, so none of them is believed (registering a module in `sys.modules` under one of our real names before it loads is impersonation, out of scope like any monkeypatch). Two identity maps decide instead. A frame is ours only when its code object equals one compiled from a source file of the package (bytecode, constants, names and line table; code compiled under our own file name is not equal, and neither is a renamed copy), and it is named `module.qualname` from OUR file's path and `co_qualname`, so `resolve_element.<locals>._do` and `resolve_by_text.<locals>._do` stay two (they were one `_do`). A class is named only when it IS a builtin exception, an exception class found in one of our modules, or an exception class found in a MODULE of a library the package handles (one closed list of modules, `_STDLIB_MODULES` and `_LIBRARY_MODULES`, read by module and not by class: `json`, `http.client`, `urllib.error`, `asyncio`, `concurrent.futures`, `subprocess`, `struct`, `importlib.metadata`, `socket`, `ssl`, `zipfile`, `tarfile`, `shutil`, `sqlite3`, `xml.etree.ElementTree`, `email.errors`, `queue`; nodriver, websockets, psutil, httpx, pydantic_core, requests and mcp, read only once the library is already loaded, never imported for the table), each matched by the identity of the real class, so a subclass or a look-alike is not one; any other, a caller's subclass of `ToolError` included, reads `<external>`. A library's class is named `library.Name` (`urllib.URLError`, `http.RemoteDisconnected`, `json.JSONDecodeError`, `psutil.Error`): bare `Error`, `HTTPError`, `TimeoutExpired` or `CancelledError` is defined by two or three of them, and a spawn that failed with a `URLError`, a `RemoteDisconnected` or a `JSONDecodeError` under the same `ToolError` would otherwise be one issue. Builtins, our own classes and nodriver's `ProtocolException` stay bare. A test reads every `except`, `isinstance`, `suppress`, `raise` and tuple of classes in the package and fails on a class whose module is in neither list. When the package has no source files to read (a zip or sourceless install) every name would fall back to `<external>`; that is now said once, in a WARNING log line that is not a Sentry event. Without the library modules a probe that failed with a `ProtocolException` would have read `<external>` and merged our most common freeze causes. A tool name counts only when it is registered (else `<tool>`). The backend builds the code map on a background thread when it initialises Sentry (`sentry_init(warm_fingerprints=True)`, only when reporting is on), so the first `ToolError` event does not pay about 0.4 s to compile the package; a first use before that finishes waits for the one build under one lock, and a process that cannot start the thread builds on first use instead (`sentry_init` still never raises). Threat model: the guarantee is that caller DATA (tool arguments, page content, messages, names a caller's code gives its own objects) never becomes a grouping key; caller CODE that runs in-process through dynamic hooks or `execute_python_in_browser` holds the whole process and can send Sentry anything directly, so defeating it is out of scope; the identity maps only ensure such code's own names do not enter OUR fingerprints by ordinary means. The logic is in `tool_error_fingerprint.py`. Accepted and deliberate: different `KeyError` keys raised in one function are ONE issue; each event still shows its own key in its message, which is unchanged. A declared `sentry_fingerprint` (the freeze reports') is read only from an instance of one of our `ForensicError` classes, and only when it is made of the closed vocabulary fixed in `forensic_errors.py` (the kinds, the call sites' words, the probe steps and `no instance`, with an exception type kept when we define it and `<external>` otherwise), as exact builtin strings in an exact tuple (a str subclass that equals every word is not one of them); any other declaration is ignored and the event is grouped as it would be without one. A test reads the call sites of `browser_health` and `clone_probe` against that vocabulary.

### A Cloudflare 520 from the artifact store is retried, not a failed release (T-10499)

- Publish run 40937037630 (2.1.53, attempt 1) failed in install-smoke: the `DevinoSolutions/artifact` download gave up after 1 attempt on `mc.exe: Unable to prepare URL for copying ... error code 520`, a Cloudflare origin error in front of the store. The action counted only 429, 500, 502, 503 and 504 as transport errors, so the 520 read as unknown, which is never retried; every other gate job was green and the release needed a full rerun.
- artifact#7 (v1.2.2, 67676f3) treats Cloudflare's 520-524 as transport errors, retried on the usual 5-attempt schedule; 501, 525 and 526 and a missing object still fail at once. It also classifies a failed `mc` call on mc's own words only, so an artifact name such as `code520` cannot turn a missing object into a retried error.
- The 22 `DevinoSolutions/artifact` refs in `publish.yml` and `release-gate.yml` move from 5bb08e7 to 67676f3 (v1.2.2). The `v1` tag is not moved.

### A copy refused for a lock something else holds no longer says a browser holds the profile (T-10522)

- Measured on the 2.1.53 tree: `profile_copy.replace_tree` answered `False` for two causes besides a live holder (the tree already at the target could not be moved aside; the publishing rename raised and the old tree was put back), and `clone_storage._copy_profile_tree` turned all three into the one code `target-in-use`. With a `PermissionError` injected into each rename, the unnamed-spawn error read `profile copy into <clone> was refused: target-in-use` for both, which is the text seen on the live MCP (uv tool 2.1.47) on 2026-10-29 when no browser held the directory and an immediate retry succeeded. What held the directory there was not measured.
- Now each cause has its own code and sentence, written by the copier: `target-in-use` only when a live browser holds the target (the sentence carries the holder as `profile_lock` reports it); `target-locked` when the existing profile could not be moved aside with a `PermissionError` or Windows error 5, 32 or 33; `target-not-replaced` when the same step failed with any other `OSError`; `publish-failed` when the new copy could not be put in place (the old one is back). The lock sentences report only what was observed: the step that failed, the error (type, and the Windows error number when there is one), the path, that nothing was changed, and, only when the holder check actually ran and found nobody, that `profile_lock` saw no browser holding the directory before the copy started. They say nothing about holders when no check ran (an initial seed refresh has no snapshot to ask about), and never say no browser holds it now, because a Chrome can start after that one look. "The same call can be retried" is said only for the errors the copier retries (`PermissionError`, winerror 5, 32, 33); `target-not-replaced` says neither "locked" nor "retried". `replace_tree` now returns `None` or a `profile_copy.Refusal(code, detail)` instead of a bool.
- One call has ONE retry budget, shared by its two renames: at most 3 transient rename failures in all (a `PermissionError` or Windows error 5, 32 or 33), whichever step fails, and so at most two pauses, 0.1 s then 0.2 s, 0.3 s in total. A transient failure retries the whole move-aside-and-publish step from the top. An earlier draft gave the move-aside its own three tries inside each of the publish's three; replaying a move-aside that fails twice then passes, with every publish failing, gave 9 move-asides, 3 publishes and 1.2 s of pauses. The publish failure puts the old tree back first and the pause follows, so at every pause the target holds the old, complete tree: sleeping between the two renames leaves it absent for the pause, and a concurrent copy that chose it as its source would read a missing directory (`copy_delta` accepts one). If putting the old tree back fails, the error is raised as before. Any other `OSError` gets one try, and a profile a live browser holds is refused before any rename. A copy that needed a retry writes one WARNING (`profile.replace_tree_locked`) with the count and the first cause. Tests read the target at every pause and count the failed renames and the total pause time for each way the budget can be split between the two steps.
- The seed refresh reports `seed_error: "seed-in-use"` only for a held seed, as before; for the other causes it reports `<code>: <sentence>` (`stealthy close` prints it after `seed not refreshed:`).

### A node the page removed no longer lists or waits as on the page; the click and listing reads run in an isolated world no page can steer; a read that failed is never an answer (T-10284, closes T-10299)

Everything below is relative to 2.1.53; the entry describes what a user of 2.1.53 sees change.

- **A node the page removed but still references** (`Element.update()` re-resolves by backend node id, and that succeeds for it) was treated as still on the page. In 2.1.53 `query_elements` listed it, with `visible_only` on as well (a removed node has an EMPTY computed style, which passes the three style tests); `get_element_state` read `is_visible: True` and then failed at `get_position`; `wait_for_element(visible=True)` returned `True` for it, because it ran its own style-only script. Now `refresh_element` also reads connectivity (one `page_natives.run` of `click_target.CONNECTED_JS`, outside the document lock) and `query_elements` drops the node, `get_element_state` raises `'sel' left the page after it was resolved`, and `wait_for_element(visible=True)` keeps waiting. `element_resolution.VISIBLE_JS` is now the only visibility script (it moved out of `dom_handler`): `query_elements(visible_only=True)` and `wait_for_element(visible=True)` both run it through `element_resolution.node_is_visible`, and a node counts as visible only after the connectivity read said `yes`.
- **The click and listing reads run in an ISOLATED WORLD of the node's frame** (T-10299). Run in the page's own JavaScript world, every question these scripts ask is answered by the PAGE. In 2.1.53 `click_element`'s scripts (`AIM_JS`, `ARM_PROBE_JS`, `SYNTHETIC_JS`) read the browser's accessors through the page's globals (`Node.prototype`, `Element.prototype`, `Document.prototype`, `HTMLElement.prototype`, `ShadowRoot`), so a page with its own top-level `class Node {}` / `function Node(){}` / `var Node = 1` made `click_element` fail with `could not read where a click on '<selector>' would land: the page answered with NoneType` and click nothing (measured in headless Chrome against the 2.1.53 source for all three declarations), and the same family of page-owned prototypes and globals steered every read this change adds: a custom element's own `isConnected` / `id` / `click()`, an element given a `setPrototypeOf` prototype (even a plain object, which cuts the node off from the DOM interfaces), a member added to `HTMLElement.prototype` or to `EventTarget.prototype`, replaced built-ins (`Element.prototype.getClientRects`, `matches`, `Document.prototype.elementFromPoint`), a polluted `Object.prototype` (accessors, and `get` / `value` inherited by every property descriptor) and a `getComputedStyle` that throws `true` or `false` each produced a successful, wrong answer when the script ran in the page's world (a removed node that listed, waited and clicked; a hidden element that listed as visible; an ordinary element whose click failed). `page_natives.run` sends every such script through `Page.createIsolatedWorld` (world `stealth-mcp-reads`, one per frame, asked for on every read: it is idempotent per frame and name and answers the live context, so a navigation leaves nothing to invalidate): the same DOM, its own `Node`, `Object`, `getComputedStyle` and prototypes, which the page's scripts cannot reach. No script carries a guard against a page any more, and `page_natives.NATIVE_JS` is `native(Node, 'isConnected')`, the interface's own accessor or method with no prototype walk. A `<form>` is still `[LegacyOverrideBuiltIns]` in every world (`form.isConnected` is its control named `isConnected`), which is why a script asks the interface and never the node. Moved to the world: the connectivity token, `VISIBLE_JS`, `AIM_JS`, the synthetic click `SYNTHETIC_JS` and the input probe (`ARM_PROBE_JS`, `READ_PROBE_JS`: a capturing listener on the frame's `window` receives the page's real events and the page cannot see it). Nothing on the click path stays in the page's world; the text, select and file reads and the clear (`text_entry`, `control_state`) are unchanged. The node's frame is found by asking: every script is wrapped so it answers `FOREIGN` unless the node's `ownerDocument` is the world's document, and the page's frames are searched, each CLASSIFIED on its own and never by the first failure: the frame that last answered for the tab first (remembered on the `Tab`; once there is one, a read sends no `Page.getFrameTree` and is one attempt), then the main frame down, depth first. A frame says *not here* when the script answers `FOREIGN`, when `DOM.resolveNode` in its world gives a null object (no `objectId` -- measured in headless Chrome 156: an isolated world answers a node of an in-process frame of ANOTHER origin, or of a `data:` frame, that way, while a same-origin `srcdoc` frame's nodes resolve in the main frame's world and are told apart by the script), or when Chrome says the frame has gone or the node does not belong to its document (a sibling frame navigating between two commands); the search then goes on. A node has left only when Chrome says so about the node itself (`No node with given id found`) or when every frame said *not here*. Ending the search at the first frame's failure and charging it to the node would make a button in an in-process frame of another origin, in a `data:` frame, or in any frame listed after one of those read as "left the page" (`click_element`: "left the page each time ... nothing was clicked"; `query_elements` listed nothing; `wait_for_element` timed out), which 2.1.53 read; the search does not. Frames in another PROCESS (site-isolated cross-origin frames) were unreachable in 2.1.53 and still are. A shadow root is recognised by `nodeType` 11 and the accessor's own brand check, not `instanceof ShadowRoot`: an isolated world is one wrapper world shared by the frames, so a wrapper first read through another frame keeps that frame's prototypes (measured: a closed root inside an iframe). The synthetic click runs the browser's own `HTMLElement.prototype.click` (a custom element's `click()` override is not called, as in 2.1.53; the page's listeners hear the click, since DOM events cross worlds), and the one residual 2.1.53's version of this change documented, a page whose `isConnected` getter clicks and then reads false, no longer exists.
- **A read that fails is a failed read** (Codex on T-10284). `Element.apply` handed back `result` and dropped `exceptionDetails`, so a script that THREW `true` returned `true`, and `false` or an Error returned a value that read as "connected", "hidden" or nothing. `page_natives.run` reads `exceptionDetails` first: a script that threw, whatever it threw, is a `page_natives.ReadError` (a `ToolError`, `the page-side read threw: ...`). A transport failure is classified in one place: Chrome's own replies for a node or context that is gone (`No node with given id found`, `Node with given id does not belong to the document` and `Cannot find context with specified id`, which is what a navigation between `DOM.resolveNode` and `Runtime.callFunctionOn` answers, measured for a same-origin and an other-origin navigation) are a departure, raised as they came for `element_resolution.detached_element` (now `page_natives.departed`) to classify; every other failure is a `ReadError`. So: `refresh_element` and `query_elements` fail the listing (`element N of 'selector': ...`) instead of logging the row away, `get_element_state` raises, `wait_for_element(visible=True)` raises at once instead of polling to its timeout, a read that finds the node gone is "not visible" (the wait continues and re-resolves; a navigation mid-wait no longer makes it return `True`), and `query_elements(visible_only=True)` no longer lists a node whose visibility read failed: 2.1.53 caught every exception around the visibility script and left `is_visible = True`. The aim read answers only the exact record `AIM_JS` writes (every field present with its JSON type) and `connectivity` accepts only the `yes` and `no` tokens; anything else is a `ToolError` naming what could not be read.
- **The synthetic click's answers.** `SYNTHETIC_JS` has three of its own: `detached` (the page said the node left; nothing ran, the click is re-resolved), `clicked`, and `threw` (the PAGE's `click()` threw). A script that threw or a failed command is a `ReadError`: `synthetic_click` sets the `InputSent` ledger and never re-runs it (`the synthetic click on '<selector>' failed (ReadError); it may have reached the page, so it was not repeated`), and a probe read that fails after input went out says `click on '<selector>' failed after input was sent (ReadError)`. The ledger and the no-re-run rules are otherwise unchanged: `InputSent` stays false only on the exact `detached` token.
- **The page's user activation.** `Element.apply` sends `Runtime.callFunctionOn` with `userGesture=True`, and measured in headless Chrome ONE connectivity read of ONE node through it turns `navigator.userActivation.hasBeenActive` true. The connectivity read now runs on every element `query_elements` and `get_element_state` touch, so the connectivity, visibility and aim reads are sent with `userGesture` false and the listing and state tools leave a fresh page unactivated (measured). In 2.1.53 `click_element`'s aim read used `Element.apply`, so it activated the page just before the click; it no longer does. The click path (the synthetic click, and the arm and read of the input probe) keeps `userGesture` true, as 2.1.53 sent it.
- **Remote objects are released.** Every read resolved a `RemoteObject` and kept it (no `releaseObject`, no object group), per row per listing, retaining detached DOM trees. `page_natives.run` resolves in an object group of its own per call. A read that finishes (it answered, or its script threw) releases the group at once, waiting at most `page_natives.RELEASE_WAIT_S` (1 s; a release that fails or does not answer is logged and abandoned, and never replaces the read's own outcome). A read that FAILS (a transport error) or is CANCELLED (its caller's `INPUT_BUDGET_S` ran out) releases nothing, spawns no task and re-raises at once, unmodified (a `CancelledError` stays one): it records its group on the tab (`page_natives.MAX_LEFTOVERS` = 32 per tab, the oldest dropped with a warning) and the next read on that tab releases the recorded groups first, together, within one `RELEASE_WAIT_S` (a release that fails or times out is logged and dropped, never retried). So a page that is blocked (a `confirm()` in a click listener, a busy loop) never holds the caller beyond the read's own bound: a synthetic click on a `display:none` button whose listener busy-waits 8 s or calls `confirm()` answers at 5.5 s (the 5 s `INPUT_BUDGET_S` plus the 0.5 s settle; measured 5.53 s for both) with "may have reached the page, so it was not repeated", as in 2.1.53, and no task outlives an event loop that a shutdown cancelled the read in. A group left by a failed read lives until the tab's next read, its navigation or its close. Measured in headless Chrome: 4 listings of 6 rows plus a script that throws, 25 resolved handles, 0 callable afterwards; an unreleased `DOM.resolveNode` stays callable; a read whose call fails leaves its object callable until the next read on that tab releases it; and an object in a group nobody released is callable until `Page.navigate` and gone after it (`Cannot find context with specified id`, measured for a same-origin and a `data:` navigation).
- **Cost.** A node's connectivity is now read for every row a listing describes, which 2.1.53 did not do at all. `refresh_element(..., read_connectivity=False)` leaves it to the visibility script for `query_elements(visible_only=True)`, which asks the same token, so a row is read once, and a read is four commands (`Page.createIsolatedWorld`, `DOM.resolveNode`, `Runtime.callFunctionOn`, `Runtime.releaseObjectGroup`) once the tab remembers a frame. Measured in headless Chrome 156, one run of each, a 500-row listing of main-frame `<li>`s, commands per row / seconds: `visible_only` off, 2.1.53 3.00 / 14.4 s, now 7.00 / 15.1 s; `visible_only` on, 2.1.53 5.00 / 16.2 s, now 7.00 / 15.6 s. The difference to 2.1.53 is the one read per row this change adds (four commands), which with `visible_only` on replaces the two-command `Element.apply` visibility read.
- Names new since 2.1.53: `click_target.CONNECTIVITY_JS`, `CONNECTED_JS`, `CONNECTED_YES/NO`, `connectivity`, `element_resolution.VISIBLE_JS` and `node_is_visible`, and the module `embedded/page_natives.py` (`run`, `ReadError`, `FrameGone`, `departed`, `WORLD_NAME`, `FOREIGN`, `WRAPPER_JS`, `NATIVE_JS`, `ROOTS_JS`, `NATIVES_JS`; `NATIVES_JS` moved there out of `click_target.py`). `detached_element`'s markers moved to `page_natives` with the third added (`-32602 Either objectId or executionContextId or uniqueContextId must be specified` is not one: a call without an object is never sent, so that reply could only be our own bug and is a `ReadError`). `page_natives.RELEASE_WAIT_S`, `MAX_LEFTOVERS` and `element_resolution.refresh_element(..., read_connectivity=)`.
- Tests. `tests/test_element_left_the_page.py` has 78 test functions (158 cases) over 2.1.53's 39 (53 cases), and the new `tests/test_page_natives.py` has 56 (101 cases): the commands `run` sends in order, the world and the frame search (a node in each of an other-origin, a `data:` and a `srcdoc` frame whatever the frames before it answer -- a script's `FOREIGN`, a null object, Chrome's "does not belong" -- a frame that left between two commands, a node no frame holds, Chrome's node-gone reply ending the search, the remembered frame and its fallback), the release on success and for a script that threw, a failed or cancelled read leaving its group on the tab (releasing nothing, spawning no task, staying cancelled), the next read releasing it within one bounded wait however many are waiting (a failed or hanging release is logged and dropped), the cap, no task and no `Task was destroyed but it is pending!` after an `asyncio.run` whose shutdown cancels a blocked read, a release that never answers (the read returns, the synthetic click answers within its budget), one connectivity read per listed row, `exceptionDetails` for a thrown `true`, `false`, `null` and an Error, the departure and `ReadError` classification of every transport failure, the readers (`node_is_visible`, `wait_for_element`, `query_elements`, `refresh_element`) never turning a failed read into "visible", and the exact aim record. Run against the 2.1.53 source with the final test doubles, 111 of the 158 cases of the first file fail, 47 pass (connected-node pins, census-pattern cases, `wait_for_element` without `visible`), and `tests/test_page_natives.py` cannot be collected there (the module is new). The doubles that stand in for an `Element` carry `tests/fakes_elements.AppliesOverCdp`, which answers the frame tree, `Page.createIsolatedWorld`, `DOM.resolveNode`, `Runtime.callFunctionOn` (with `exceptionDetails` for a `PageThrew`) and `Runtime.releaseObjectGroup` through the library's own commands and records what was sent; a script sent without the wrapper fails there. The census scans every `.py` string under the package and every `.js`, after folding concatenations and literal template parts: `isConnected` is spelled in one string; no string reads a DOM interface through its global (`X.prototype`, `instanceof X`, ...); and no call site sends one of the click or listing scripts through `Element.apply`. `tests/test_e2e_connectivity_read.py` (`integration`, 15 test functions, 31 cases) runs the shipped scripts in headless Chrome: on a connected node, a removed-but-held node and `<form>`s with an `<input name=isConnected>`; on 13 pages that steer the page's world (a global `class` / `function` / `var Node`, a custom element with its own `isConnected` / `id` / `click()`, `setPrototypeOf` to a prototype and to a plain object, a member added to `HTMLElement.prototype` and to `EventTarget.prototype`, replaced built-ins, `Object.prototype` accessors, `Object.prototype.get` / `set`, `getComputedStyle` throwing `true` and `false`), where the aim, connectivity, visibility and synthetic answers and `query_elements`, `get_element_state`, `wait_for_element` and `click_element` are the browser's; a hidden element on a page whose `getComputedStyle` throws; user activation through the reads; an iframe's node, a closed shadow root and a closed shadow root inside the iframe, each clicked with the page's listener firing; a custom element whose own `click()` is not run; an iframe removed while its node is held; a navigation between the commands of a read (same origin and other origin); the 25 handles above; a navigation freeing a group nobody released; the next read releasing what a failed read left; a thrown `true`, `false` and Error; a button in each of three in-process frames listed in the order other-origin (the second fixture origin, same site), `data:`, `srcdoc` (`tests/fixture_app/mixed_frames.html`) -- found by its text, read, listed, stated, waited on and clicked with the page's own listener hearing it, then removed, then its frame removed, with the other frames still read (the tools' selectors do not enter a frame, in 2.1.53 as now, so the node is handed to `query_elements`, `get_element_state` and `wait_for_element` the way a caller holds it); and a synthetic click on a `display:none` button whose listener calls `confirm()` or busy-waits 8 s, which answers within the 5 s `INPUT_BUDGET_S` (plus the 0.5 s settle) with "may have reached the page, so it was not repeated". All 31 pass, with `tests/test_e2e_click_under_emulation.py` (18 cases, whose probe test now runs the probe in the isolated world) and `tests/test_e2e_interaction.py`, `test_e2e_interaction_fidelity.py`, `test_e2e_hard_dom.py` and `test_e2e_concurrent_dom_queries.py` (27 cases).
- Not changed, and said so: the world is shared per frame by name and holds no state between reads except the click probe's disposer on the frame's `window` (it lives in the isolated world, so the page cannot see or remove it); a frame in another PROCESS (a cross-origin iframe under site isolation) was not reachable through the tab's DOM domain in 2.1.53 and is not now, for these reads as for every other tool, while an in-process frame of another origin, a `data:` frame and a `srcdoc` frame are; and the page's own listeners (and so anything they do) still run in the page's world when they hear the click.

## 2.1.53

### An editable checkout reports its errors as environment=development, not production (T-10363)

- `sentry_init` passed no `environment`, so the SDK's default `production` tagged every install, and an editable checkout or worktree also carries its pyproject version as `release`. On 2026-10-29, 11 of the 33 errors under release 2.1.50 in the previous 24 h came from dev runs in an editable worktree, which made the 2.1.50 release-health read wrong.
- `observability._environment` reads the installed distribution's PEP 610 `direct_url.json`: `dir_info.editable` true gives `environment="development"`. Everything else gives `environment="production"`, now passed explicitly: a wheel install with no such file, a file without `dir_info`, malformed JSON, or a missing distribution. The `release` string is unchanged. The backend, the stdio proxy and the ops CLI all go through this one init.

### An element the page replaced mid-click is re-resolved before any input, and the tool never sends a second click after one may have landed (T-10034)

- `click_element` failed with `Failed to click element: No node with given id found` when the page removed or re-rendered the element between its resolution and the aim read (Sentry STEALTH-CHROME-DEVTOOLS-MCP-ER, 2.1.47). Until the click's first input, recorded by `click_target.InputSent` just before the first `Input.dispatchMouseEvent`, everything only reads or scrolls, so the attempt is now re-run against the element the page holds now, through `element_resolution.retry_detached`: the same bound (`_MAX_RESOLVES`, 3), settle and warning as the resolution races, because it is the same loop, and ONE resolution budget: each re-run's resolution gets only what is left of the caller's `timeout` (the text path now spends it too; the default is the same 10 s), while the 0.5 s post-scroll wait of each attempt that reaches it, and the settle between attempts, are not bounded by that deadline; the time they take is counted against it, so it shortens what the next resolution is handed. When every attempt finds the element gone, the `ToolError` says nothing was clicked.
- From the first input on (a probe `mouseMoved`, the press, the synthetic `el.click()`), nothing is re-run and the synthetic click never answers a failure: the `ToolError` says the click may have reached the page and was not repeated (and, when the element left, to query it again). This also closes an older double click: an element with no hit-testable point went through nodriver's `Element.mouse_click`, which sent the press and release and then `flash_point`, and a plain error after that input was answered with a second, synthetic click. That path now sends its press and release through the same one sender, without the `flash_point` marker. A click that removes its own target on mousedown is still a click that worked.
- A node the page removed but still references keeps resolving, so the aim read succeeded with no box and was taken for a `display:none` target: measured in headed Chrome on a `#b` whose container is re-rendered every 25 ms, 14 of 15 `click_element` calls answered success with `dispatch: "synthetic", reason: "not-rendered"` while a capture-phase document listener counted 0 mousedowns and 0 clicks. The aim read now carries `isConnected`, and a disconnected target is raised as `element_resolution.ElementDisconnected`, which `detached_element` classifies as the element having left, so it is re-resolved before any input or ends in the "nothing was clicked" `ToolError`; a connected `display:none` target still gets the synthetic click. The synthetic click itself is now ONE in-page call, `click_target.synthetic_click`, that checks `isConnected` and runs `el.click()` in the same page-side task (bounded by the 5 s input budget), instead of nodriver's `Element.click`, whose `resolveNode` and `flash` awaits left a window in which a removed node was clicked unheard (measured, headless Chrome, a `display:none` `#b` re-rendered 0-8 ms after the aim read: before, 19 of 20 calls reported a synthetic click the listener never saw; after, 20 of 20 reported clicks were seen and none was unreported). The call answers with one of its own three tokens, never a boolean, and every page call in it is wrapped: `Element.apply` hands back a THROWN value as a plain one, so a `click()` that ran the native click and then `throw false` read as "the node had left" and was re-run (measured, headless Chrome, 10 calls: 3 activations per call and "nothing was clicked"; now exactly 1 per call and the `ToolError` says the page's click handler threw and the click may have reached the page). Only the exact detached token is re-resolved like any departure; the threw token, any other answer, and a failure or timeout of the call are never re-run. The synthetic fallback no longer flashes the point.
- Both click scripts now read every member of the target through its native prototype accessor or method (`Node.prototype`'s `isConnected` getter strictly `=== true`, `Element.prototype.getClientRects`, `HTMLElement.prototype.click`, and so on), never `elem.<name>`, and `click_target.connected` accepts only a literal `true`: an HTML `<form>` lets a named control shadow any member, so a removed `<form>` holding `<input name=isConnected>` read as connected (`connected: {}`) and was clicked synthetically, and one also holding `<input name=getClientRects>` failed the aim read outright. Measured, headless Chrome, a `display:none` form re-rendered 0-8 ms after the aim, 20 calls per page: before, the `isConnected`-only form gave 8 reported synthetic clicks the page never saw, and the three-control form, connected or not, failed every call with "could not read where a click … would land"; after, every reported click was seen and none unreported on both re-rendered forms (17 and 18 clicks, the rest "nothing was clicked"), and the connected three-control form was clicked exactly once on each of 20 calls.
- `query_elements` logged `Node with given id does not belong to the document` at ERROR on `stealth.backend` for an element that left the page after the listing resolved it (STEALTH-CHROME-DEVTOOLS-MCP-EP). `refresh_element` now answers whether the element is still in the document instead of raising for that one case (`element_resolution.detached_element` is the one classifier for Chrome's two wordings). `query_elements` drops the element, as it already did, now logged at info; `get_element_state` raises a `ToolError` that says the element left. Every other error still propagates.
- The one boundary, accepted until T-10299: the connectivity read runs in the page's own JavaScript world, so a page script that itself clicks from inside a property the read uses (an `isConnected` getter that clicks and then reports false) is taken at its word and the click is re-run. Reading through an isolated world, where page-owned getters do not apply, is T-10299.

## 2.1.52

2.1.51 was tagged but never published: its publish run failed on the macOS integration cell (`test_an_undriven_background_tab_stays_throttled_until_a_tool_acts`, T-10026). Everything listed under 2.1.51 ships for the first time in this release, together with the entries below.

### A session that crashed telling a departed client about its disconnect is dropped as a client disconnect (T-10034)

- mcp's session loop logs an exception it read off the stream (`Received exception from stream: `, already dropped as `client-disconnect`) and then sends the client a log notification about it. When the client has gone, the write stream is already closed, anyio raises `ClosedResourceError` under three task groups, and `streamable_http_manager` logs `Session … crashed` (Sentry STEALTH-CHROME-DEVTOOLS-MCP-EN, 25 events on 2.1.47). `client-disconnect` gains a third arm for exactly that shape: logger `mcp.server.streamable_http_manager`, every non-group link an anyio `ClosedResourceError` raised from `_handle_message` calling `send_log_message`. A closed stream from any other send, and a group holding any other failure, still ship. The live exception walk now selects exactly the links sentry-sdk serializes (a reported group's members in its order; a group under an ordinary exception stays one link, as the SDK leaves it), so both paths judge the same links (F-929's §3.1); measured, no existing verdict moves. A chain longer than 24 links is never recognised on either path: the live walk collects one link past that bound, so a walk it cut short ships rather than dropping a real defect it never reached.

### The session-hygiene end-to-end pin fails in 20 s instead of hanging the pre-push lane (T-10195)

- `test_end_to_end_abandoned_probes_are_reaped_and_the_live_client_is_not` hung the pre-push lane for 21+ minutes, intermittently, and passed alone. Cause, reproduced: `sse_starlette`'s `AppStatus.should_exit` is process-global and sticky. Its shutdown watcher holds the uvicorn server it found on SIGTERM and polls every 0.5 s, so a test that stops an in-process uvicorn and keeps its loop turning 0.5 s more sets the flag. Under CPU load `test_http_host_origin_guard`'s `test_the_cli_session_and_the_proxy_bridge_transport` set it. `test_liveness_heartbeat`'s `monkeypatch` guard then restored the leaked `True` on undo. From then on every SSE reply in the process ended before its message, and the pin's `Client` waited for `initialize` with no timeout.
- `tests/conftest.py`'s autouse `_sse_app_status_reset` now clears the flag before and after every test. It replaces the per-test `monkeypatch` guards in `test_liveness_heartbeat`, `test_proxy_session_reinit` and `test_tab_binding`, because undoing those guards carried the leak forward. The pin runs its client conversation under one 20 s deadline, and a stall fails with the step it stopped in and the flag's value. Measured: a reply that never comes fails in 21 s, where the leaked flag used to hang past a 120 s kill.

### The background-tab throttle test decides the fall back on a pair and checks the release without frames (T-10026)

- `test_an_undriven_background_tab_stays_throttled_until_a_tool_acts` has never passed on the macOS publish runner (9 attempts: 15 skips, 3 failures; the 2.1.51 gate read the driven tab at 79 frames against the 15 bar). That runner throttles a background tab only some of the time: the premise check takes one 2 s reading at startup, a brief stall passes it, and 15-20 s later the runner's normal rate looked like a hold that was never released. Test-only; the product's release path is unchanged.
- After the linger the driven tab and an untouched control are now read over the same 2 s windows, retried together while either is over the bar, and decided on the last pair: control throttled and driven not is a hold never released and fails; both throttled passes; an unthrottled control is the premise lost mid-test, a skip naming both numbers on macOS and a failure elsewhere.
- A check that counts no frame now runs first, on every platform: Chrome must have ANSWERED a `Page.stopScreencast` for the driven tab within 7.5 s of the holding call's return (the 5 s test linger, the stop's 2 s send budget and 0.5 s), stamped by a spy on the tab's `send` when the answer arrives, and the tab must no longer be held. A stop Chrome refused does not count, since `paint_hold` only logs a refusal. It is needed: a hold left on un-throttles its painting siblings, so the pair alone reads it as a lost premise (measured on Windows with the release removed: driven 114, control 57).

## 2.1.51

### take_screenshot captures the format and the full page it was asked for (T-10043)

- `take_screenshot` handed nodriver's `save_screenshot` only a path, and nodriver defaults to `format="jpeg"` and the viewport. So a file named `.png` held JPEG bytes (measured: the 2.1.50 proof's `.png` screenshots start with `ff d8 ff e0`), `format="jpeg"` was the only format a file ever got, and `full_page=True` never captured beyond the viewport, on both paths.
- The file path now passes the caller's `format` and `full_page`. The inline answer is captured as lossless PNG with `full_page` and re-encoded to the requested format, as before. `jpg` is read as `jpeg`, and any other `format` is refused as the caller's error before a capture: once the format reached nodriver, an unknown one went to Chrome as is and came back as `Invalid image format`, a browser failure on its face.

### Chrome's refusal of a screenshot is a ToolError, not a raw protocol error (T-10034)

- `take_screenshot` let `Tab.save_screenshot`'s `ProtocolException` escape when Chrome refused `Page.captureScreenshot` (`Internal error`; `Session with given id not found` once the tab's target was gone), outside the one error convention (Sentry STEALTH-CHROME-DEVTOOLS-MCP-E7, 2.1.46 and 2.1.47). Both capture paths now go through one helper that raises `ToolError("Chrome could not capture the page: <Chrome's reason>")`. It stays a Sentry issue: the browser failed, not the caller's input.

### A text click whose DOM search session was dropped re-resolves instead of failing (T-10034)

- `click_element` by text runs nodriver's `find_element_by_text`, which is `DOM.performSearch` then `DOM.getSearchResults`. A document reset between the two drops the search session, and Chrome answers `No search session with given id found`. That text was not one of `element_resolution._STALE_NODE_MARKERS`, so the bounded re-resolve the node-id form already gets never ran and the click failed (Sentry STEALTH-CHROME-DEVTOOLS-MCP-EQ, 2.1.47). It is a marker now.

### A navigation timeout names the last lifecycle event the page reached (T-9955)

- A navigation that Chrome accepted and committed but that never reached its milestone failed with only `(accepted, committed)`. That cannot tell a page that never parsed from one that parsed and never fired `load`. The 2.1.50 publish gate's Windows runner hit this once on an inline fixture page (run 40736857506 attempt 1); the node passed 52 of 53 runs over four publish runs and 12 CI runs, and the runner was slow throughout that job.
- `navigation_milestone.Progress` now records `last_event`, the last lifecycle event of the document on the tab, and `describe()` adds it: `accepted, committed, last lifecycle event: DOMContentLoaded`. Nothing else in the navigation changes.

### The background-tab throttle test gives a released hold a bounded time to fall back (T-10026)

- Test-only. `test_an_undriven_background_tab_stays_throttled_until_a_tool_acts` read a tab once, one second after its hold's linger ended, and required it throttled. For a few seconds after a hold is released Chrome keeps painting background tabs: on Windows the untouched tab read 56 and 57 frames per 2 s when read first at that point (headless and headed), and the 2.1.50 publish gate's macOS runner read the driven tab at 45 (`assert 45 <= 15`, run 40736857506 attempt 2; the same commit skipped the node in attempt 1).
- The fallback is now read up to `FALLBACK_READINGS` (4) times of 2 s each, stopping at the first throttled reading. A hold that is never released still fails.

### The real IDLE canary test gives the child the start budget it waits for (T-9662)

- Test-only. `test_the_real_child_wakes_and_is_gone_after_stop` waited 30 s for the child's "ready" but left the child the product's 5 s `CANARY_READY_SECONDS`, so on a host where a process start took 18-26 s the canary was stopped unready and the test failed. The test now patches the child's budget to its own wait. No product change.

## 2.1.50

2.1.49 was tagged but never reached PyPI: its publish run failed the release gate. 2.1.50 ships everything 2.1.49 would have, plus the fixes below.

### The locked dependency set has no known vulnerabilities again: authlib 1.7.2 -> 1.9.1, dnspython 2.8.0 -> 2.9.0 (T-9742)

- The security audit (pip-audit 2.10.1 over the `uv export` of `uv.lock`) found 8 known vulnerabilities: seven in authlib 1.7.2 (CVE-2026-96760, CVE-2026-114614 to CVE-2026-114618, CVE-2026-114620; fixed in 1.8.0 to 1.9.1), which fastmcp-slim pulls in through its client and server extras, and one in dnspython 2.8.0 (CVE-2026-114605, fixed in 2.9.0), which comes through pydantic's email extra and email-validator.
- `uv lock --upgrade-package authlib --upgrade-package dnspython`, run with uv 0.13.6 (uv 0.9.29 also rewrote the lock's revision and two unrelated marker lines), moves only those two packages; `uv.lock` is the only file that changes besides this entry, and the same audit over the new lock finds no known vulnerabilities.

### A bug of ours in the hook validator or in remove_hook is no longer read as the caller's mistake (T-9431)

- Since T-9184 a refusal of the caller's input raises `CallerError`, which Sentry drops (T-9185). Two catch-alls turned our own bugs into such refusals: `hook_learning_system.validate_hook_function` answered any `Exception` as `Parse error: ...`, and `DynamicHookSystem.remove_hook` answered any `Exception` as False ("not found").
- The validator now guards only `ast.parse`, against `SyntaxError`, `ValueError`, `RecursionError` and `MemoryError`: what a caller's text was measured to provoke on 3.11-3.14 (a lone surrogate, long unary, `not`, operator or attribute chains). Before this, `create_dynamic_hook` crashed with a server traceback on those inputs; now they are a "Syntax error" refusal. A failure in the AST walk propagates as our bug.
- `remove_hook` no longer catches: its membership checks already guard the `del` and `remove`, so False means only "not found" and anything else propagates.
- The tool layer (`dynamic_hook_ai_interface.py`, ten `except Exception` blocks) still answers `{"success": False}` dicts; that is T-9464. DESIGN section 9 is updated.
- Tests written first in `tests/test_hook_learning_system.py`, `tests/test_dynamic_hook_system.py` and `tests/test_hook_validator_raises.py`; against main's code 13 fail.

### The settle-deadline tests no longer depend on how fast the runner is (T-9468)

- `test_a_settle_that_never_happens_names_first_and_last_state_and_the_probes` failed on the macOS py3.13 release-gate runner with "2 probes, 1 unanswered" and a last state of `loadEnd` 0: it needed four probes inside a real 0.3 s deadline, i.e. two real 0.1 s sleeps plus overhead.
- It and `test_wait_fixture_ready_names_the_state_it_last_saw` now run `wait_fixture_ready` on a fake clock that only its own `sleep` advances, so each sees exactly four probes and asserts that count. `tests/` only; no change under `src/`.

### A bug of ours behind a dynamic-hook tool reaches the client as itself, not as a `{"success": False}` dict (T-9464)

- `dynamic_hook_ai_interface.py` had ten `except Exception` blocks, each answering `{"success": False, "error": str(e)}`: a second error shape (DESIGN section 9, convention 2). After T-9431 let a bug of ours propagate out of `remove_hook` and the validator, this layer still turned it into a failure dict the client reads as a normal result. They back `create_dynamic_hook`, `create_simple_dynamic_hook`, `list_dynamic_hooks`, `get_dynamic_hook_details`, `remove_dynamic_hook`, `get_hook_documentation`, `get_hook_examples`, `get_hook_requirements_documentation`, `get_hook_common_patterns` and `validate_hook_function`.
- All ten are removed (the module lost 150 lines and its `debug_logger` import, and gained 52). A `ToolError` from the hook system (an unarmable hook, T-9135) and a `CallerError` (T-9184) pass through as the same exception object; any other exception propagates as itself and a real MCP client reads it as an error result. The success dicts, the signatures and `tests/goldens/tool_surface.json` are unchanged; no golden moved.
- `if`-guard returns in the file: none returned a `success: False` dict. The guards (invalid code, unknown hook id, unusable simple-hook input) already raise `CallerError`.
- Tests written first in `tests/test_hook_tool_layer_propagates.py` (29 tests, one failure injected per tool): against the unchanged code 21 fail and 8 pass; after the change all 29 pass. Restoring one catch-all (`remove_dynamic_hook`, then `validate_hook_function`) makes 2 of them fail each time.
- DESIGN section 9 no longer lists a remaining gap.

### A relaunch in the same second gets its own Chrome log instead of writing into the dead browser's (T-9477)

- `chrome_log.flags` named the log `chrome-<key>-<id8>-<UTC to the second>.log`, and a heal relaunches under the SAME instance id, so a relaunch within one second got the SAME path: `touch()` found the dead browser's file and `--log-file=` pointed the new Chrome at it, losing the exit evidence F-964 and F-993 keep it for. The release gate caught it: `test_a_shared_session_that_exits_is_relaunched_under_the_same_id` saw `second_log == first_log` (`chrome-fleet-993176a9-20261027T132915Z.log` twice).
- The file is now claimed with an exclusive create (`open("xb")`, `O_EXCL`): the first launch in a second keeps the plain name, the next takes `-2`, then `-3`. Two concurrent launches cannot both win a name. The numeric suffix was chosen over a finer stamp because a microsecond stamp only makes a collision unlikely, while the exclusive create makes it impossible and keeps every existing name unchanged.
- One naming scheme: `chrome_log._NAME` takes the optional `-<n>` before `.log`, so `is_chrome_log` (the backend sweep leaves these alone) and `prune` (newest 20 per session key, by mtime then name) count numbered files, and `fleet` is still not `fleet-2`. Any other `OSError` still returns `[]`: a log is evidence, never a reason a spawn fails.
- The claim loop is bounded (`MAX_CLAIMS`, 1000): a second whose every name is taken raises `FileExistsError`, so `flags` returns `[]` rather than spin. `prune` breaks an mtime tie by launch number as a number, so `-10` outranks `-2` and both outrank the plain name.
- `tests/test_chrome_log.py` gained `TestARelaunchInTheSameSecond` (eight tests: two and three launches at the same `now=`, the dead file's bytes intact, the key still parsed, retention over numbered names, equal-mtime ordering over 23 files, the backend sweep, a non-collision `OSError`, an exhausted second); against main's code 6 of the first six and the re-pointed unwritable-dir test fail. The e2e test's name pattern accepts the suffix. DESIGN, NAVMAP and RUNBOOK spell out the name.

### A named spawn no longer waits on the chrome://settings exchange: skipped when the pref is already on disk, run off the spawn path otherwise (T-9479)

- The v2.1.49 release gate's Windows integration lane failed `test_a_fleet_of_six_browsers_answers_truthfully_about_every_page`: four Chromes cold-starting on four vCPUs, and `login_persistence.ensure_session_restore`'s first await (`Target.createTarget`) starved for 17 s inside the spawn's post-launch phase, was cut off at its bound and left `session.restore_on_startup` unset, so that named session would have lost its session cookies at its close.
- The exchange now runs as a task kept on the browser, started after `spawn_browser` has stored the instance (and after a re-attach), with its own 60 s bound (`PREF_TIMEOUT_SECONDS`, was 20 s inside the spawn). `close_instance` waits for it as long as the exchange may take (`PREF_TIMEOUT_SECONDS` plus a 2 s grace), before it marks the connection closed, then cancels it; `close_all`, which the stdio server's shutdown calls, goes through the same path. A close that is itself cancelled while it waits cancels the exchange, marks the connection closed and ends the browser, then re-raises. Measured, headless: a named session spawned, given a session cookie and closed at once keeps it across the relaunch 5 of 5 (3 of 3 headed), against 0 of 5 with the wait removed. Only a named, non-clone spawn starts the task.
- A profile whose file already says 1 opens no settings tab, but the file is believed only after `FILE_SETTLE_SECONDS` (20 s): a copy whose MAC Chrome rejects (restored from another machine or OS user) keeps `restore_on_startup: 1` in `Secure Preferences` for about 10 s while the live pref is 5, then Chrome rewrites the file without the key. A key gone by then, or a close that comes first, runs the exchange, which reads the live value. Measured, headless, a copy with its MAC corrupted, a session cookie, a 25 s wait and a close through `close_instance`: cookie kept 5 of 5 (5 of 5 closed at once too), against 0 of 3 when the file was believed at once. A valid seeded copy is believed and opens no tab: 5 of 5.
- The pref lives in `Default/Secure Preferences` on Windows (measured, Chrome 155; `Preferences` has no `session` key), and `_pref_is_continue` read only `Preferences`, so the `STEALTH_MCP_NO_PERSIST_SESSION_COOKIES` opt-out never cleaned the saved tabs of a profile whose pref was 1. It reads `Secure Preferences` first, then `Preferences`; the README says what the opt-out now does.
- While the exchange runs the browser has a second tab, `chrome://settings`, that `list_tabs` can show. `tab_open.mark_internal` records it and `BrowserManager._repoint_after_close` no longer makes it a caller's stored tab when the caller closes the main tab.
- That tab is opened BEHIND the caller's page (`tab_open.open_tab(..., background=True)`, `Target.createTarget`'s `background`). Opened in front, it covered the page the caller works in, and on Linux a covered headless page stops reporting its window (Windows headless read 600 in all 3 runs, 127, 126 and 120 samples): `window.outerHeight` read the viewport's 513 instead of the window's 600 (900x600 requested, Chrome 155) for as long as the cover lasted. This is what failed `test_window_sizing.py::test_headless_spawn_honours_a_size_that_fits` on Linux integration (run 40552975223): before this change the exchange finished inside the spawn, before anything measured. Measured on Linux Chrome 155, a tab opened in front: `outerHeight` 600 -> 513 about 50 ms after the `createTarget`, 600 again on its close; opened with `background`: 600 throughout, as with `new_window=True`. Only the exchange's tab is opened behind: a tab a CALLER asks for (`new_tab`) and the tabs the backend opens on its own initiative (`_replace_main_tab`, `tab_binding`) still open in front. Whether a headed browser's focus is affected was not measured (headed Windows read visible/True with and without the change).
- `tests/test_window_sizing.py::test_a_named_headless_spawn_keeps_its_size_while_the_exchange_runs` samples `window.outerWidth/outerHeight` every 5 ms for 2 s from the return of a named spawn (fails on f6fe2b9 on Linux 3 of 3, passes with the change 3 of 3), with a hermetic pin each in `tests/test_tab_open.py` and `tests/test_session_restore_off_the_spawn_path.py`.
- Measured and rejected: Chrome's `--restore-last-session` switch in place of the exchange. With the start page on the command line (F-936) the session cookie survived none of five headless relaunches (a seeded copy kept it once in five, headed once in two); without a start page one of five still lost it. The pref exchange kept it 7 of 7.
- `tests/test_e2e_fleet.py`'s lane docstrings said the Linux and Windows gate cells have 2 vCPUs; they have 4.
- Tests written first in `tests/test_session_restore_off_the_spawn_path.py`; against main's code 25 of its 26 new nodes fail or error (on behaviour: the named spawn waits out the hung exchange, in two nodes; a cancelled exchange holds its tab close for 20 s instead of the held-back 3 s; the opt-out reads the wrong file; the rest because the new API is absent; the one that passes pins that the mark, not the URL, decides), and all 12 mutations of the new code are caught. `browser_manager.py` goes from 1434 to 1431 lines.

## 2.1.49

### A refusal of the caller's own input no longer opens a Sentry issue, even when the caller's own failure rides under it (T-9185)

- `tool_errors.CallerError` is a `ToolError` for "the CALLER's input is wrong", and `expected_events` has a sixth class, `caller-error`, that drops an event whose reported exception is one, whatever is under it in the chain. The client receives the same error text as before. The existing `error-convention` class tolerates only our own and budget links under a `ToolError`, so a refusal raised while the caller's own exception was in flight (a hook whose code raises `NameError` as it loads, STEALTH-CHROME-DEVTOOLS-MCP-EC; a `JSONDecodeError`) shipped as an ERROR issue. A product `ToolError` over the same cause still ships.
- Converted, being the caller's input apart from two refusals that can also have an environmental cause and are reported as before (`_require_navigation_ok`: a dead proxy or `ERR_INTERNET_DISCONNECTED` also loads `chrome-error://`; `path_confinement._real`: an `OSError` from the filesystem): a script that throws or whose args are not JSON (`_require_js_value`, `script_evaluation`), a navigation target Chrome could not load (`_require_navigation_ok`), `select_option`'s non-numeric `index`, the two non-JSON `extraction_options` refusals, a CDP call's params of the wrong shape or unknown (`cdp_params.typed`, `build_cdp_call`), `path_confinement`'s unresolvable path and refused overwrite, a dynamic hook whose function code does not load (`dynamic_hook_model._compile_function`), and `create_python_binding`'s own `python_code` that does not load or defines no function (its browser-side failure stays a `ToolError`). `execute_script` now passes a `ToolError` through instead of re-wrapping its text, so the class survives it. Every other `ToolError` site is untouched.

### The dynamic-hook tools raise for the caller's own input (T-9184)

- `create_dynamic_hook` answered `{"success": False, "error": "Invalid function code", "issues": [...], "warnings": [...]}` for code the validator refused (a syntax error, a missing `process_request`) - a second error convention beside the `ToolError` every other refusal raises. It now raises `CallerError("Invalid function code: <issues>")`, with any warnings appended, and registers nothing.
- Converted the same way, keeping their text: `get_dynamic_hook_details` and `remove_dynamic_hook` for an unknown hook id (the other hooks stay), and `create_simple_dynamic_hook` for a missing `target_url` or `custom_headers` or an unknown action. `create_simple_dynamic_hook` builds its code from the caller's `target_url`, so a bad one reaches the validator; its catch-all no longer flattens that error into a dict. The catch-all `except Exception` returns and the documentation getters are unchanged.
- Known gaps, not changed here: `validate_hook_function` and `DynamicHookSystem.remove_hook` catch every `Exception` (a bug of ours becomes "Parse error" / "not found"); a follow-up is filed.
- DESIGN section 9 now says `cdp_params.typed` converts four exception types and `build_cdp_call` only `TypeError`.

### The heal waits for a Chrome that is still tearing down before it calls it left running (T-9335)

- Sentry STEALTH-CHROME-DEVTOOLS-MCP-EF: two health probes failed during a host process-teardown stall, so `browser_health.heal` ran, and its last rung (`forced_end`) reached `process_cleanup._kill_process_by_pid`, which waits ~3 s after terminate and ~2 s after kill. Chrome was still tearing down (its log was written for another ~15 s) and exited on its own, but the heal had already raised `HungBrowserError` ("the kill ladder left pid N running; not relaunching onto a profile it still holds") and left the browser closed.
- After the ladder gives up, `forced_end.run` now waits for the pid to be seen to exit, with the same `wait_exit` it used before the kill, for `forced_end.KILL_EXIT_SECONDS` (25 s: the heal's own 15 s exit wait plus 10 s). It polls on a worker thread, never the event loop. A pid still there after the budget is reported exactly as before.
- The ladder itself is unchanged, so `close_instance`, shutdown and startup recovery, `spawn_leak` and `kill_browser_process` keep their short budgets; only the heal waits longer. "Not relaunching onto a profile it still holds" is unchanged.
- `process_exit` logged `ended browser with pid N successfully (terminate_process)` when `terminate()` merely returned. It now says "ended" only for a pid it saw gone, and otherwise `sent terminate_process to browser pid N ...; not yet seen to exit`.
- `tests/test_forced_end.py` (8 tests: a browser that goes 8 s after the ladder is ended, one alive past the budget is left running, the wait is bounded by the one constant, no wait on a refusal or a successful kill, and the real `wait_for_exit_async` over a fake psutil neither blocks the loop nor outlasts its budget) and two wording tests in `tests/test_close_instance_offload.py` were written first; 6 of the 10 were RED.

## 2.1.48

### An error in a caller's hook code is a warning they can read back, not our ERROR (T-9135)

- A hook's `function_code` runs with a trimmed set of builtins (no `hasattr`, `getattr`, `isinstance`), so a hook that uses one raised `NameError` on every paused request, and `_process_request_hooks` logged it as our ERROR (which reaches Sentry) while the caller never heard of it. The same went for a `ZeroDivisionError`, a `process_request` that returned nothing, or a dict `HookAction` rejects. Now an exception from the caller's function, or its result being neither a `HookAction` nor a dict, is a WARNING (with the traceback) through `_release_after_error(callers_code=True)`, the request is continued exactly as before, and the hook records it. Our own failures (executing the action, a failed fallback) stay ERROR.
- The record is on the hook itself: `error_count`, `last_error` (`NameError: name 'hasattr' is not defined`, at most 500 characters) and `last_error_at`, added to `DynamicHook` (`record_error` / `error_record`) and shown by the existing `list_dynamic_hooks` and `get_dynamic_hook_details`, so there is no new tool and no second place to look. A `custom_condition` that raises (already a WARNING) is recorded the same way. The record is cumulative and is not cleared by a later good run. The text of the WARNING (and of `last_error`) is capped at 500 characters (`describe_error`); the traceback stays attached to the log line.
- `DynamicHook.process` is deleted: nothing in `src` called it, and it was a second execution path that classified the caller's errors differently (ERROR). Its tests now drive `_process_request_hooks`, the one path.
- Code that does not load (a `SyntaxError`, a missing `process_request`, a module body that raises, e.g. `NameError`) is refused: `DynamicHook._compile_function` raises `ToolError` naming the error and its line, `create_hook` keeps nothing, and `create_dynamic_hook` lets it raise. Before, it logged an ERROR and kept a hook that silently continued every request. `DynamicHook` is built only by `create_hook`, so there is no other path (the tool's own validator already answers a plain syntax error with its older `success: false` dict, unchanged).
- The sandbox builtins are unchanged: they are not a security boundary (see the `dynamic_hook_model.py` docstring), and adding names would read as one.
- `tests/test_hook_code_errors.py` (13 tests, built from nodriver's own `RequestPaused.from_json`, every wait bounded by `asyncio.wait_for`) was written first and was RED. Two pins in `tests/test_dynamic_hook_system.py` that used a raising hook to reach the fallback path now expect that hook error as a WARNING, and its `TestProcess` class became `TestRunningTheFunction` (same cases through `_process_request_hooks`) plus `TestCodeThatDoesNotLoadIsRefused`. 17 clause mutations by runtime rebinding are all killed.

### Dropped the unused jsbeautifier dependency (T-8941)

- `jsbeautifier` was pinned in `pyproject.toml` but nothing in `src/`, `tools/` or `tests/` imports it; the pin and its lock entries are removed. No behaviour changes.

### Closing a tab ends the paused-request handlers waiting on it, so the hook warnings no longer lag by ~38 s (T-8944)

- A hooked response that Chrome holds paused has its `dynamic_hook_system` handler parked on `Fetch.getResponseBody` (`_process_request_hooks`), which has no timeout; nodriver's `Connection.send` awaits the reply future with none either (`connection.py` 436), so the handler ends only when Chrome tears the page's session down. In prove1665's branch-wheel proof (`close_tab` while a hooked `/slow/y` response was paused) the two warnings (`No response body ...`, `Not resuming ...`) arrived about 38 s after the close. Read from the code path, not re-measured here: no websocket ping or close handshake accounts for it (`PING_TIMEOUT` is 900 s; websockets' `close_timeout` 10 s only bounds the wait after Chrome's close frame). main has the same wait; the families branch only changed how the end is logged.
- `DynamicHookSystem.cancel_paused_for_target(instance_id, target_id)` cancels the handlers of ONE target (each handler task now records the target it was started on in `_paused_target`, dropped when the task ends), and it runs when Chrome reports the target gone (`Target.targetDestroyed`, see the T-9117 entry below), which is what `close_tab` now relies on. A refused close sends no report, so it leaves the handlers alone (the page, and the requests it holds, live on). The cancelled handler's `finally` still decrements `paused_in_flight`.
- `tests/test_close_tab_paused_handlers.py` (7 tests, every wait bounded by `asyncio.wait_for`) was written first and was RED against main: the `close_tab` cases timed out with the handler still parked. It pins the per-target cancel (that target only, that instance only, none for a finished handler, the count), `close_tab` ending the closed tab's handlers and not another tab's, a refused close leaving them waiting, and an already-dropped tab ending them. The per-target cancel's clauses were mutation-checked by runtime rebinding (nothing on disk, no bytecode).

### A hooked target's paused handlers end whenever Chrome reports it gone (T-9117)

- T-8944 made `close_tab` cancel the handlers of the tab it closes, but a hooked target also goes away without `close_tab`: closed from another tab (`Target.closeTarget`) or by the page (`window.close()`), which left the handler parked for 110 s and more, and closed by `BrowserManager._replace_main_tab` (every 25th navigation, and when the tracked tab is stale), which still waited about 38 s. `DynamicHookSystem` now listens for `Target.targetDestroyed` on the BROWSER connection (the page's own connection never reports its end; discovery is switched on by `tab_open.arm_popups`, and `tab_open.reattach` puts the listener back with the rest after a dropped socket) and calls `cancel_paused_for_target`, so ONE method ends the handlers whoever closed the target. `close_tab` has no cancel of its own: Chrome's report for its `Target.closeTarget` ends the handlers, and the explicit call T-8944 added is removed (`browser_manager.py` ratchets from 1435 to 1434). In the headed proof the event arrived 0.02 s after the close and the handlers ended at 0.01 s (`close_tab`), 0.11 s (out of band) and 0.55 s (`_replace_main_tab`). If discovery cannot be switched on, `tab_open.arm_popups` logs its one warning at arm time, which now also says that a closed tab's paused-request handlers will wait for Chrome to end its session.
- A `Fetch.requestPaused` that Chrome sent after the target's end used to spawn a fresh handler nothing would end. `cancel_paused_for_target` now remembers the target (at most `CLOSED_TARGETS_KEPT` = 128 per instance, oldest first out, cleared by `remove_instance`) and `_spawn_paused` drops such an event. `_spawn_paused` also reads the target id before it creates the task, so a tab with no target leaves no task running.
- `tests/test_target_gone_cancel.py` (14 tests, every wait bounded by `asyncio.wait_for`) was written first and was RED against main (11 of 14); it delivers the real `Target.targetDestroyed` through nodriver's own `Connection.process_event`. 16 clause mutations of the listener, the guard, the remembered set, the id read and the discovery warning are all killed. `tests/test_close_tab_paused_handlers.py` now drives `close_tab` through Chrome's report.

### The background-tab frames node measured a held tab past its own linger (T-9132)

- `test_an_undriven_background_tab_stays_throttled_until_a_tool_acts` patched `paint_hold.LINGER_SECONDS` to 2.0 s and then read the driven tab for 2 s, starting a CDP round trip after the call that held it, so the reading ran past the hold: the v2.1.47 publish run read 14 frames against the bar of 30 on macOS headed. The linger seam is now 5.0 s (longer than the 2 s reading, with the reason in a comment) and the two held readings use `_held_rate`, which repeats a reading under the bar only while a whole further reading still ends inside the linger (0.5 s margin), reading the page directly so no tool call re-holds the tab. `MIN_FRAMES` is unchanged and the hold is never extended to make a reading pass. Test-only: no product code changes.

### A hook follows the live tab, and a response body is asked for only when there is one (T-9135)

- `create_dynamic_hook` after `close_tab` closed the instance's hooked tab re-armed `Fetch.enable` on the STORED, dead tab: an ERROR (`Session with given id not found [-32001]`) while the tool reported success, and the `requestPaused` handler was only ever put on the first tab, so no later tab was hooked. `DynamicHookSystem` now keeps every armed tab per instance (`_armed_tabs`), `arm_tab` is a `BrowserManager` tab armer next to `NetworkInterceptor.arm_tab` (so a survivor, a replacement or a popup is hooked as the first tab was), each tab gets its own handler, and the `Target.targetDestroyed` listener from T-9117 forgets a closed tab. A failure on a target Chrome no longer lists is a WARNING through `tab_close.report_gone_aware` (which now answers whether it was gone) and the tab is forgotten; any other failure stays an ERROR.
- A hook that armed on no tab of an instance this backend drives is no longer a success: `create_hook` takes it back and raises `ToolError`, which `create_dynamic_hook` lets through (tools raise), with no error event logged. A hook created for several instances counts as created when ANY of them armed; an instance that did not is only logged, not named in the answer (known, not changed here). A hook created before its browser exists is still kept and armed at spawn.
- `_process_request_hooks` asked `Fetch.getResponseBody` for every response-stage event; one paused on a network error carries no response and Chrome answers `-32000 Can only get response body on requests captured after headers received`, logged as an ERROR. It asks only when the event has a `responseStatusCode` or `responseHeaders`; the hook still runs, without a body.
- The hook data model (`RequestInfo`, `HookAction`, `DynamicHook`) moved to `dynamic_hook_model.py` so `dynamic_hook_system.py` stays under its 1000-line budget (it was 993 and this needed about 70). Nothing about the hooks' behaviour or their host-Python warning changed; the three tests that imported those names now import them from there.
- `_listen_for_destroyed` returns when a tab has no browser connection (nodriver gives every tab it opened one, so only a hand-built tab hits this); it now says so at DEBUG, and its docstring no longer promises `close_tab`'s own cancel, which T-9117 removed. A test pins the DEBUG line, the tab still being kept, and no WARNING/ERROR.
- `tests/test_hook_gone_tab_and_body.py` (21 tests, every wait bounded by `asyncio.wait_for`) was written first and was RED against main for the arming and body cases; the body cases build `Fetch.requestPaused` with nodriver's own `from_json`, with and without the response fields. 27 clause mutations by runtime rebinding are all killed.

### CI artifact steps wait out a GitHub OIDC outage instead of failing on it (T-9190)

- `DevinoSolutions/artifact` fetched the job's GitHub OIDC token with 3 attempts and 2, 4 and 6 s of sleep, so a GitHub-side HTTP 503 lasting more than ~30 s failed the step: twice in 3 days here (runs 39956132580 install-smoke, 2026-10-23, and 40398194992 release-evidence, 2026-10-26). artifact#6 (5bb08e7) gives the OIDC fetch and the MinIO STS exchange the action's jittered `MC_BACKOFF` schedule with a 120 s budget, retrying only HTTP 429, 5xx and network errors (any `OSError` but an SSL error); a certificate failure or another 4xx still fails at once.
- The 22 `DevinoSolutions/artifact` refs in `publish.yml` and `release-gate.yml` move from 44df166 (v1.2.1) to 5bb08e7. The `v1` tag is not moved.

## 2.1.47

### A disposable clone is probed, and its first missed probe is captured (T-1665)

- On 2026-10-24 three disposable clones stayed frozen for 17 h while the same backend spawned and closed others: `browser_health` probed persistent profiles only (`BrowserHealth._persistent`), so the clones had no probe, no record and no dump. The loop now also probes every live instance that is not persistent, through the SAME probe (`BrowserHealth._failure_of`), in the new `embedded/clone_probe.py` (`CloneProbe`).
- Capture only: a clone that misses a probe is never healed, closed or relaunched. On the FIRST miss of an incident one ERROR (`FrozenCloneError`, logger `clone_probe`) records the probe's failure and steps, a `Browser.getVersion` over a NEW connection (`fresh_cdp`) and over this backend's own (`own_cdp`), the browser connection's listener task and socket plus how many page connections still have a running listener (`listener`: `running`, `ended`, `cancelled`, `died(<type>)`), and `paused_fetch`, the new `DynamicHookSystem.paused_in_flight(instance_id)`: `Fetch.requestPaused` handlers started and not finished. Reading it: fresh answers and own does not, or the listener is not `running`, means the backend's connection; neither answers means Chrome; a high `paused_fetch` means the hook handlers. Nothing is read from a page: counts, shapes and exception type names only.
- The record is kept in `CloneProbe.records` until the clone answers a probe again (INFO `answers probes again`) or is gone; later misses of the same incident add no line. This measures nothing about the cause by itself: it is the instrument for the next freeze.
- `browser_health.py` stays at 999 lines (budget 1000): the clone logic is the new module, and docstring prose was condensed to pay for `_judged`, the one starvation judgement (`_probed` + `_starved`, F-1007) that the persistent check and the clone probe share. A clone miss on a starved host is a WARNING that consumes nothing (within `ExcuseBudget`'s ceiling), so a 100%-CPU host does not raise `FrozenCloneError`s; the round enters ONE idle canary shared by every clone probe (not one process per clone, whose own load would read as starvation), runs at most 4 clones at a time and ends at 70 s (the canary start plus three waves of four frozen clones), after the persistent probes; the clones it never reached are probed first next round, so a larger fleet is rotated, not starved. Each probe reads the shared canary over its own window (`IdleCanary.window()`), so a starvation burst earlier in the round does not excuse a frozen clone later in it. A `Connection` without `_listener_task` (a nodriver rename) reads `listener: unknown(no _listener_task)`, not `none`.

### publish.yml creates and finalizes the Sentry release (T-8944)

- No step made the Sentry release, so 2.1.44 stayed unreleased until it was finalized by hand. `publish.yml` now creates the release (version, tag sha, PyPI URL) and sets `dateReleased` right after the PyPI upload and the GitHub release, with the org token (scope `org:ci`) from the repo secret `SENTRY_AUTH_TOKEN` through `env`. The request names itself as `sentry-cli`: Cloudflare in front of `sentry.devino.ca` answers 403 / error 1010 to Python's default client signature (measured with the token while minting it). It is a job of its own (`sentry-release`, `needs: publish`, `contents: read` only, 10 min), so a Sentry failure fails it visibly, never blocks the upload, and "Re-run failed jobs" retries it alone without repeating the PyPI upload. Each request is bounded (`--connect-timeout 10 --max-time 30 --retry 3`), and a refused answer prints Sentry's response body. Dry-run against a fake server: 201/200 and 208/200 pass, 400 on create and 404 on finalize fail with the body, and a refused port fails with curl's reason. Pinned in `tests/test_release_workflows.py`; 7 mutations (finalize check, timeouts, 208, body print, an id-token permission, `needs: gate`, pipefail) each turn it red.

### A paused request Chrome has already forgotten is a warning, and its handler task is kept and cancelled (T-8944)

- Sentry `STEALTH-CHROME-DEVTOOLS-MCP-B3` (456 events), `-D6` (176), `-D8` (12), `-DG` (6) and `-DX` (8) are one condition. A `Fetch.requestPaused` handler's `continue`/`fail`/`fulfill` reached a request Chrome no longer holds, and `dynamic_hook_system` logged it with `log_error`, which `LoggingIntegration(event_level=ERROR)` turns into an exception event. The messages are `Invalid InterceptionId. [code: -32602]` (the page navigated away or the request was already resolved), `[WinError 1225] The remote computer refused the network connection`, `server rejected WebSocket connection: HTTP 500` and `did not receive a valid HTTP response` (nodriver re-opening the socket of a tab or browser that has closed; its `Connection.send` re-attaches when `not self.attached or not self.socket`).
- `dynamic_hook_system.gone_reason` names those cases (a nodriver `ProtocolException` carrying `Invalid InterceptionId`, a `ConnectionError` (WinError 1225 is a `ConnectionRefusedError` from `asyncio.open_connection`), a target or session Chrome no longer has (`tab_close.is_already_gone`, and the new `tab_close.session_gone` for `Session with given id not found`, -32001, which is valid only for a command sent through the tab's own session; `close_tab` sends `Target.closeTarget` over the BROWSER connection and keeps using `is_already_gone` alone, pinned), a `websockets` `ConnectionClosed` or `InvalidMessage`, and `InvalidStatus` with HTTP 500 only). A timeout, `FileNotFoundError`, `PermissionError`, any other `OSError`, an `InvalidStatus` 403/404, any other `WebSocketException` or any other `ProtocolException` stays an ERROR and still continues the request, so a live page is never left paused. The `get_response_body` failure in `_process_request_hooks` goes through the same classifier. `DynamicHookSystem._release_after_error` is now the ONE fallback for all three catch sites (`_on_request_paused`, `_process_request_hooks`, `_execute_hook_action`, which each carried a copy): a gone error is logged at WARNING with the reason and the exception's traceback, and the request is not re-sent (the old code sent the same failing `continue` a second time); anything else is still an ERROR and still tries to continue the request. The failure to resume after an unrelated error keeps its `request may be stuck` ERROR.
- The `_on_request_paused` fallback now resumes a response-stage request with `Fetch.continueResponse`; it used to send `continueRequest` for both stages.
- Sentry `-D7` (286 events, `Task was destroyed but it is pending!` on `DynamicHookSystem._on_request_paused`): the `Fetch.requestPaused` handler was `lambda event: asyncio.create_task(...)`, and asyncio keeps only a weak reference to a task, so a handler parked on a reply that never came was garbage collected mid-await. `_spawn_paused` now keeps each task in `_paused_tasks[instance_id]` until it ends, and `remove_instance` (called by `close_instance` and `discard_instance`) cancels the instance's tasks; the cancelled handler's `finally` still decrements `paused_in_flight`.
- `tests/test_dynamic_hook_system.py` pins both over real exception types (`ProtocolException`, a Windows `OSError` with `winerror` 1225, `websockets` `InvalidStatus` and `InvalidMessage`) and `caplog` on `stealth.backend`: a gone error leaves no ERROR record and sends one command, an unrelated error is still an ERROR and still continues, and a handler awaiting an unreferenced future survives `gc.collect()` and is cancelled by `remove_instance`. 24 clause mutations by runtime rebinding (nothing on disk, no bytecode) are each killed. A late event for an instance already removed spawns no handler task, so `_paused_tasks` is not re-created after `remove_instance`. `dynamic_hook_system.py` is 842 -> 921 lines against the 1000-line default.

### A tab command that failed because its page is gone is a warning, `navigate` survives it, and `schtasks` output is decoded tolerantly (T-8944)

- Sentry `STEALTH-CHROME-DEVTOOLS-MCP-37` (13 events), `-BK` (2), `-BM` (2), `-BY` (11) and `-DW` (43) all read `InvalidStatus: server rejected WebSocket connection: HTTP 500`, and every one of those events is from a 2.1.27 or 2.1.39 backend, i.e. nodriver 0.47, where a tab opened its OWN page websocket and Chrome answered the handshake for a closed page with HTTP 500. The call sites differ: `browser_manager._replace_main_tab` (-37; closing the previous, already-gone tab raised out of `navigate`, and the tool failed), `cdp_function_executor.execute_cdp_command` (-BK) and `enable_runtime` (-BM), and `network_interceptor.setup_interception` (-BY), each logged with `log_error`, which `LoggingIntegration(event_level=ERROR)` turns into an exception event. -BK, -BM and -37 share one trace: one `navigate` onto a dead tab.
- **On nodriver 0.50.6 that 500 cannot happen for a closed page, so nothing here reads an HTTP status.** `Connection.__init__` gives a child `Tab` its parent's `websocket_url` (`connection.py` 195), which is the BROWSER endpoint, and `attach` addresses the page through `Target.attachToTarget(flatten=True)` (289); a closed page therefore answers `-32001 Session with given id not found` on its live session, or `No target with given id found` when a send re-attaches. A first draft of this change keyed on the 500, and prove1665's branch-wheel proof (a tab closed out of band, then `execute_cdp_command`) showed it never fired against a real Chrome; that code is deleted, and a 500 from the browser endpoint is the browser's own fault and stays an ERROR (`dynamic_hook_system.gone_reason` no longer treats it as gone either).
- `tab_close.report_gone_aware(component, method, error, tab)` is called ONLY from the three tab-send sites the groups showed (`execute_cdp_command`, `enable_runtime`, `setup_interception`), each of which sends through the tab it passes and already gives its caller the failure. It files a WARNING (with the exception's traceback) only when the error says the target is gone (`tab_close.session_gone` or `is_already_gone`) AND `tab_close.target_unlisted` confirms it: a fresh `Target.getTargets` over the BROWSER connection (`tab_open.update_targets`, nodriver's own rule for dropping a vanished target) no longer lists it. A `-32001` on a target Chrome still lists, an error that is not one of those two, a tab with no browser, a non-page target, a listing that fails and a listing that takes longer than 5 s (`asyncio.wait_for`; no answer is no proof) all stay ERRORs. A command that raced `close_instance` (`tab_open.is_closed(browser)`) is a WARNING without a listing, and the warning names the target (`target 01234567 is gone: ...`, first 8 characters of its id). It is deliberately not a rule inside `debug_logger.log_error`, which `browser_health`'s relaunch and heal paths also log through. `_replace_main_tab` now hands a failed close of the previous tab to `tab_close.log_failure` (debug for a target Chrome already dropped, a warning otherwise) instead of catching only `ConnectionError`/`RuntimeError`/`OSError`: the replacement tab is already open, so a previous tab that will not close must not fail the navigation. `browser_manager.py` is 1438 -> 1435 lines (cap ratcheted to 1435); `cdp_function_executor.py` pays for its import and awaited calls by collapsing `enable_runtime`'s and `list_cdp_commands`'s docstrings (1004 -> 994, cap ratcheted).
- Sentry `-CH` (42 events, `UnicodeDecodeError: 'utf-8' codec can't decode byte 0x94` in `subprocess._readerthread`, unhandled, stdio proxy on Python 3.12): `desktop_launch._schtasks` ran `schtasks.exe` with `capture_output=True, text=True`, which decodes with the process's text encoding (UTF-8 under `PYTHONUTF8=1`), while `schtasks` writes the OEM code page; the first non-UTF-8 byte killed the reader thread. It now decodes as `oem` on Windows (`utf-8` elsewhere) with `errors="replace"`. The callers only quote `stderr` in an error message. That `PYTHONUTF8` was set on the failing machine is inferred from the codec named in the message; the event does not carry the environment.
- Not changed: `-DW` and `-E0` are the hook-system continue path (`dynamic_hook_system._process_request_hooks`), which T-8944's hook branch already handles; `-DZ` (1 event) is `click_element`'s `DOM.querySelector` answering `-32000 DOM Error while querying`, which `element_resolution.recoverable_race` does not treat as a stale document node, so it reached the caller as a `ToolError`; one event, likely a document replaced mid-query, classified only and left unchanged.
- `tests/test_gone_target_socket.py` (36 tests) pins it over real exception constructors and real `TargetInfo`s, with the listing run by nodriver's own `Browser.update_targets`: the confirmation matrix (unlisted, listed, no browser, failing listing, non-page), `report_gone_aware` for `-32001` and `No target`, the three sites through their real call sites (the failure is still returned or raised), that `log_error` itself stays blind, `_replace_main_tab` surviving a gone, an already-dropped and a broken previous tab, and `_schtasks` through a patched `subprocess.run` that must be handed `encoding="oem"` and `errors="replace"` on win32 (`utf-8` elsewhere), plus a real child writing bytes that are neither UTF-8 nor cp1252. 25 clause mutations by runtime rebinding (nothing on disk, no bytecode) are each killed.

## 2.1.46

### nodriver 0.50.6; `cdp_transport` is deleted because the library owns the reply path now (T-8501)

- `nodriver` is pinned at `0.50.6` (was `0.47.0`). 0.50 makes `Transaction` a plain record (`id`, `request`, `events`, `result`) with no `__await__`, no `__call__`, and no `EventTransaction`, so `cdp_transport.install()` crashed at import and 89 test modules failed to collect.
- `embedded/cdp_transport.py` is gone, with its three halves. **F-883 (an abandoned reply kills the listener) cannot happen on 0.50.6**: `Connection.send` registers its future in `_mapper[id]` and pops it in a `finally` (`connection.py` 435-438), and `_listener` only `pop`s with a default and calls `set_result` on a future that is not done (466-474), so a late answer to a cancelled caller finds nothing and is dropped. **F-902 (an unparseable reply kills the listener) cannot happen either**: the reply is parsed in the caller's `send` (445-452), so the `KeyError` is that one command's, and `_listener` keeps a blanket `except Exception` that logs and continues (485-486). The `sameParty` tolerance has no target: 0.50's `Cookie` has no `same_party` at all. The older twin of that shim in `server._install_nodriver_cookie_compat` went with it.
- Residue, named: the unparseable-reply error is now nodriver's own `KeyError('<field>')`, which carries no reply data, but the whole reply is a local of `Connection.send` in its traceback, so the PII argument rests on `observability`'s `include_local_variables=False` (pinned in `tests/test_cdp_reply_path.py`). A caller cancelled INSIDE `ws.send` (`connection.py` 426-433 catches `Exception`, not `CancelledError`) leaves one pending `_mapper` entry until the connection closes; it cannot reach the listener.
- `tests/test_cdp_transport.py` is rewritten and renamed `tests/test_cdp_reply_path.py` to pin the 0.50 design over a real `Connection` and its real `_listener` on a fake websocket: cancelled and timed-out callers, a stray reply id, an error reply, F-941's never-retrieved log, a Chrome 153 cookie reply, an unparseable reply (exact `KeyError` args, no reply data in logs), and a canary that `Transaction` has no `__await__`/`__call__` again.
- **A dropped browser websocket stays dead in 0.50, so `tab_open` repairs it.** `Connection.send` re-attaches only when `not self.attached or not self.socket` (`connection.py` 396-398); a dropped socket is non-`None` with `close_code` set, so every browser-level command (`open_tab`, the every-25th-navigation tab replacement, `switch_tab`, `close_tab`, `update_targets`, the cookie hand-off) raised `ConnectionClosed` for the life of the instance, which is F-940's field failure again. `tab_open.send` and `tab_open.update_targets` are the one way to talk to the browser connection: on a closed socket, or a `ConnectionClosed`, they re-attach once and retry once, and `attach`'s `handlers.clear()` (`connection.py` 276) is answered by restoring the popup and `targetDestroyed` listeners and re-sending `Target.setDiscoverTargets`. A connection this backend closed (`tab_open.mark_closed`, set by `close_instance`, `cdp_attach.close` and `devtools_port._drop` before `aclose`) is never reopened, and `arm_popups` is idempotent per browser. Pinned by `tests/test_tab_open_reattach.py` and, against a real Chrome with a really closed socket, `tests/test_e2e_new_tab_after_reconnect.py` (with the recovery removed it fails on `ConnectionClosedOK`).
- `python_binding`'s watch reaping now means the browser is GONE (`tab_open.mark_closed` or an exited process), not a dropped socket, so a repaired drop keeps live tabs' bindings; `tab_identity.refreshed` goes through `tab_open.update_targets`; a failed spawn marks its browser closed before `stop()`.
- A failed spawn that holds an ATTACHED `Browser` now ends its pid, if it is on the browser's profile (`spawn_leak.reap_attached`): nodriver's `Browser.stop` kills only `_process`, and its fallback tests `hasattr(self, "browser_process_pid")`, an attribute nothing sets, in 0.50.6 and 0.47 alike.
- `tests/test_payload_log_floor.py` premise (F-906) re-measured on 0.50.6: nodriver no longer logs the raw reply (`got answer for (message_id`) or the unparseable event; `connection.py` logs ids and method names (:471/:496) and its calls at WARNING or above (:471, :486, :504, :532) carry no CDP payload, while the cookie value lines (`browser.py`:747/:792) stay at DEBUG, below the WARNING floor. The premise now reads the installed sources by AST, pins those four sites by text, and fails if a payload-bearing name appears in a call at WARNING or above. No production behaviour changed; the floor still covers a library that logs them again.
- `tab_open` builds `Tab(target=..., parent=browser)` (0.50's signature) instead of `Tab(websocket_url, target=…, browser=…)`.
- **`browser.connection` is gone on 0.50 (`Browser` IS a `Connection`; `browser.py` 123 sets it `None` and nothing assigns it), and every site moved to the library's own API:** `browser.send` (`browser_health`, `browser_manager` close path and tab activate/close, `devtools_port`, `tab_open`, `cookie_handoff`), `browser.aclose()` (`connection.py` 239; was `disconnect`) in `browser_manager`, `devtools_port` and `cdp_attach`, `browser.add_handler`/`remove_handler` (`python_binding`, `tab_open`; 0.50's `remove_handler` removes just that callback, so the by-hand `handlers[...].remove` is gone), and `socket is None or socket.close_code is not None` for "closed" (was `.closed`; `python_binding.dead`, `cookie_handoff`). The `devtools_port` throwaway is a bare `Connection()` with `websocket_url` set (0.50 has no URL constructor).
- **F-940 verdict, real Chrome 155:** `update_targets` builds real `Tab`s from `Target.getTargets`, so `tab_open.open_tab` no longer needs a `targetCreated` event or the `getTargetInfo` fallback and is three lines; `tests/test_e2e_new_tab_after_reconnect.py` now runs `new_tab` and the 25th-navigation recycle on a session with discovery switched off. A dropped browser websocket is no longer reconnected silently (a closed `Connection` stays closed: `send` raises `ConnectionClosed`), which was the other half of F-940.
- **F-1012 verdict, real Chrome 155:** nothing in 0.50 or here sent `Target.setDiscoverTargets`, so the popup listener never fired (with discovery off `tests/test_e2e_background_tab_frames.py::test_a_driven_popup_in_the_background_keeps_painting` read `visibility: hidden`, 0 frames) and `python_binding`'s `targetDestroyed` watch never fired either. `tab_open.arm_popups` is now async and enables discovery, once per browser, then asks `update_targets` before arming (0.50 registers no target from an event).
- **Other 0.50 drift fixed:** `Page.navigate` answers a 4-tuple (`navigation_milestone`); `CSS.getComputedStyleForNode` answers `(properties, extra_fields)` (`cdp_element_cloner`); nodriver no longer sends `Page.enable` when a handler is added, so `navigation_milestone` and `python_binding.replay_contexts` send it (a navigation otherwise never raised `frameStartedLoading`: `navigate` read "accepted, never committed").
- Test fakes rebuilt from the library's own classes: `tests/fakes_wire.py` (a real `Connection` and `_listener` over a fake websocket; `BrowserSocket` answers the 0.50 browser handshake) replaces the `FakeConnection` doubles in `test_devtools_port.py`, `test_devtools_port_identity.py` and `test_browser_connect.py`, and `FakeBrowser` is a `FakeTab` (the browser is its own connection). The stale `TestTheCancelledFirstAsk` was rewritten on the real `Connection`.

## 2.1.45

### Tests: the hidden-tab fixture waits for the probe page and names an in-page exception (T-8597)

- `test_e2e_hidden_tab_input.py::test_the_fixture_drops_input_while_hidden[headed]` failed the v2.1.44 publish gate with `TypeError: ... not ExceptionDetails`: `POKE_JS` threw in the control tab, almost certainly because the poke beat the probe page's load (`#email` was still null), and `_poke` fed the exception object to `json.loads`, so the page's error text was lost. `_staged` now polls (15 s) until the control tab shows `readyState` `complete` and `#email`, failing with what was missing, and `_poke` raises an `AssertionError` carrying the in-page exception's description. No production change.

### browser_health names the step that hung, not the cleanup it triggered (T-6232)

- `probe_browser` appended `closeTarget` to its step list from the `finally` that closes the probe target, so a probe cut off while `Runtime.evaluate` hung was logged as `TimeoutError at closeTarget` and sent a reader to the wrong step. `closeTarget` is now named only after the evaluate answered; the close is still always tried, it just is not a step on the failure path. `test_browser_health.py::TestTheRealProbe` pins the step list and the `_describe` label of a hung evaluate.

### Docs: the env keys and CLI flags the docs never named (docs-only) (T-8497)

- README's env table now lists the `Settings` fields it omitted (`STEALTH_MCP_LOG_LEVEL`, `_LOG_DIR`, `_NO_AUTO_RECOVERY`, the five `_NETWORK_*` caps and switches, and the unprefixed `CLOSE_KILL_TIMEOUT`, `BROWSER_IDLE_REAPER_INTERVAL`, `BROWSER_ORPHAN_PROFILE_MAX_AGE`, `BROWSER_PROFILE_KEY`, `CDP_OPERATION_TIMEOUT_SECONDS`, `EXECUTE_SCRIPT_TIMEOUT_SECONDS`, `MAX_USER_SCRIPT_BYTES`, `BROWSER_STATE_TIMEOUT_SECONDS`, `XPOOL_SAFE_MODE`, `PORT`, `DEBUG`) with defaults and units read from `settings.py`, and the CLI section names `stealthy spawn --headless` / `--url` and the server's `--standalone`, `--singleton-port` and `--exit-if-unadopted`. No code change.

### The heal ends a browser the close path left running, once its identity is verified (T-4686)

- On 2026-10-21 (backend 46612) a heal was refused because `close_instance` left the old browser running, so the session stayed frozen until a human killed it. `browser_health.heal` now ends it itself, through the new `forced_end.run`: after the 15 s exit wait it kills the pid it took before the close only if that pid is the one the registry recorded for the instance, its start time matches the recorded one (a start time that was never recorded is a refusal), and its own command line carries this instance's `--user-data-dir` and `--remote-debugging-port` and no `--type`. Each check is the existing home's (`freeze_capture.identity_problem`, `browser_cmdline.browser_members` / `debug_port`), run off the event loop, with the start time asked again inside the kill's thread; the kill is `process_cleanup`'s ladder (terminate, then kill; a pid whose name is not a browser's is refused), never by image name, and the profile is checked free (`shared_session.holder_of`) before the relaunch. Any mismatch, unreadable command line or missing record leaves the browser running and the heal refused, with the reason in the ERROR line; the relaunch is otherwise unchanged. Pinned in `tests/test_forced_end.py` (each identity clause refuses on its own, nothing real is signalled) and `tests/test_browser_health.py` (read before the close untracks the entry, kill before relaunch, no kill when the close path ended it).

### Dependencies: pydantic 2.14.1, pydantic-settings 2.16.1, psutil 7.2.2, uvicorn 0.54.0, sentry-sdk 2.73.0, anyio 4.15.1, starlette 1.9.0, ruff 0.17.2, ty 0.0.91 (T-8493)

- Takes Dependabot #292's bumps except nodriver, which stays at `==0.47.0` on purpose: its internals are monkeypatched, so the 0.50 move is a migration tracked as T-8501, and `.github/dependabot.yml` now ignores nodriver minor/patch updates so it stops riding in the `minor-and-patch` group. The lock also moves pytest 9.1.1, pytest-asyncio 1.4.0, httptools 0.9.0, pydantic-core 2.50.1, typing-extensions 4.16.0 and typing-inspection 0.4.4 (range-pinned test deps and transitive requirements).
- ruff 0.17 formats the Python blocks inside markdown, which would reformat illustrative excerpts in `audit/` and the docs, so `*.md` joins `[tool.ruff] extend-exclude`. It also promoted `PLR0917` to stable (52 sites, the positional-only twin of `PLR0913`); it stays off like before, with the reason beside `ignore`. 17 `# noqa: BLE001` comments went because 0.17's `BLE001` accepts a handler that logs with `exc_info=True`, and one `sorted(...)[0]` in a test became `min(...)` (`FURB192`). No behaviour change.

## 2.1.44

### Tests: the two-browser dump pin no longer races the wall clock (T-8255)

- `test_browser_health.py::TestTheCaptureRunsBesideTheHealTiming::test_two_browsers_frozen_together_both_get_a_dump` queued two dumps with a 0.15 s stub inside a 5 s `budget`, so a loaded pre-push lane that held the first dump past 5 s made the second report `skipped: an earlier dump was still being written` and failed the pin. "Slow" is now an ordering: the first dump blocks on a `threading.Event` until the second capture has entered `write_minidump` and is queued behind it, then is released, and the budget is 600 s so only a second dump that is not queued at all can be skipped. It also asserts each record names a `.dmp`. Holding the first dump 6 s still passes; a queue that skips at budget 0 or 0.1 s fails. No production change.

### Tests: the heal's mark wait is pinned bounded and independent of the capture budget (T-8253)

- `test_freeze_capture.py::TestIncidents::test_a_mark_that_never_returns_is_cut_at_the_mark_budget` gives `before_heal` a `mark_healed` that blocks forever and a 0.1 s `HEAL_WAITS_FOR_MARK_SECONDS`: the heal must report `dump_not_marked_healed(TimeoutError)` instead of waiting. An unbounded mark wait (`timeout=None`) now fails the suite (the outer `wait_for` makes it a bounded failure, not a hang). `test_the_mark_budget_is_a_literal_not_a_reference_to_the_captures` reads the module source and requires `HEAL_WAITS_FOR_MARK_SECONDS` to be assigned a number: aliasing it to `HEAL_WAITS_FOR_CAPTURE_SECONDS` at import left the T-8241 pin green because that pin rebinds only the capture name. No production change.

### observability derives its package import name and directory (T-8254)

- `observability._IMPORT_NAME` and `_PACKAGE_DIR`, which decide whether a crash frame is ours (`_is_our_frame`, the foreign-hook drop), were typed literals. They are now read off the module: the name is the full parent package (`__package__`), matched as that name or a dotted child of it, so a vendored copy claims only its own package and a shared prefix (`pkg_evil`) is not ours. Loaded by path the name is empty and only the `abs_path` rule applies. Tests pin the values and both matcher cases.

### The job-escape pin retries and skips, loudly, when the scheduler is slow rather than missing (T-8308)

`test_the_backend_survives_the_clients_job_ending[close_handle]` failed once in a loaded 16-minute
pre-push lane with the message "the scheduler was unavailable on this runner". It was not: the task
was created and run, its pid hand-back took 60.9 s against the helper's 60 s budget, and the plain
spawn served. The pin now classifies the transcript (`_rung_verdict`): a plain-rung run is "slow"
only when `backend_launch.HANDBACK_TIMEOUT_PHRASE` is logged AND the measured hand-back reached the
budget. That line is logged for any created-and-run task with no pid (a hung intermediary included),
so a slow verdict is retried once on a fresh job, helper and state dir, and the test skips only when
both attempts are slow, naming both measured hand-backs and the budget. Every other plain-spawn case,
including a hand-back under the budget, still fails, and the breakaway/scheduler escape assertions
are unchanged. The phrase is now one constant in `backend_launch.py` that the production log call
and the test both use. Hermetic tests cover slow, under-budget, unavailable, escaped and the retry.
The shipped 20 s budget is not touched.

### Tests: two regression pins from the T-7509 and T-6904 reviews (T-8241)

- `test_freeze_capture.py::TestIncidents::test_the_mark_wait_is_its_own_budget_not_the_captures` shortens `HEAL_WAITS_FOR_CAPTURE_SECONDS` to 0.05 s and makes the healed-dump rename take 0.3 s, well under `HEAL_WAITS_FOR_MARK_SECONDS`: the heal must still report `dump_kept`. Reverting the mark wait in `before_heal` to the capture's budget used to fail only on a loaded host; it now fails every run (`dump_not_marked_healed(TimeoutError)`).
- `test_liveness_heartbeat.py::test_the_sweep_drops_a_session_the_sdk_discarded_from_last_seen` DELETEs a session over real streamable HTTP, so the SDK (not our code) unlists it from `_server_instances`, and asserts the next `sweep_once` drops its `last_seen` entry. Skipping that prune in `sweep_once` now fails the suite. No production change.

### The PR gate also runs the Windows py3.11 unit cell, advisory (T-8242)

- **A pull request now runs `unit-tests/Windows-X64-py3.11` too, and its failure blocks nothing (T-8242).** 2.1.41 never published because the publish gate's Windows py3.11 unit cell failed on
  `asyncio.run(loop_factory=)`, which exists only on 3.12+ (fixed in T-7495); the PR tier is Linux only, so no pull request ever ran that cell. The cell is declared in the one home,
  `tools/release_schema.py` (`PR_ADVISORY_KEYS`), and `plan_matrices` flags it `advisory` in the PR plan; `release-gate.yml`'s `unit-tests` job reads that flag through
  `continue-on-error: ${{ matrix.advisory == true }}`, so the cell shows red on a bad change while `release-gate` stays green. The PR aggregate neither requires nor reads its
  record, and the PR cell count in `RELEASE_CONTRACT.md` is still the owed cells. Pushes to main, tags and manual runs are unchanged: the cell is flagged on none of them and is still
  owed (and a red record still fails the aggregate). Promote it to required by moving it into `_in_pr_tier`.

### Docs: follow-up nits from the 2.1.43 reviews (T-8243)

- **Docs only (T-8243).** RUNBOOK gains "Upgrading on Windows while the stdio proxy runs": `uv tool upgrade` fails copying the shim (os error 32) and leaves the other shims deleted, with the copy-back fix. Two comments tidied: a fastmcp line cite now reads `3.4.x`, and `_HOOK_MECHANISMS` states the T-7828 accepted cost.

## 2.1.43

### A closed tab's python-binding watch is reaped (T-6561)

- **`Bindings.watches` no longer keeps every tab it ever watched (T-6561, #278 review).** A tab's `TabWatch` stayed in the registry, and kept a reference to its
  `Tab`, after the tab was closed, and a new connection to the same target replaced the watch while the old one's CDP handlers stayed attached to the old tab.
  The watch now also listens for `Target.targetDestroyed` on the browser's connection: when its target ends it forgets the tab's bindings (there is no page left
  to `removeBinding` on), takes its handlers off and leaves `watches`. A replaced watch detaches the same way. Handlers come off one by one, never through
  nodriver's `remove_handler`, which deletes an event type's whole list (on the browser connection that is nodriver's own target bookkeeping). The detach runs after the event's dispatch (nodriver walks the live handler list) and the new watch is attached before `_watch_for`'s first await, so a tab closed
  mid-install, or during the context replay, fails the install instead of leaking a watch. Closing an instance (`close_instance`) kills the browser process, so its tabs
  report no `targetDestroyed`: their watches, and the bindings in them, are reaped by the same method on the NEXT install on any tab (every watch whose browser connection
  is closed), not at close time; until then they stay in `watches`. Hermetic pins
  added to `test_python_binding.py`; `tests/test_e2e_python_binding_frames.py` (real Chrome, integration) also pins the reap on a real tab close, and who is answered: a same-origin `about:blank`
  frame calling `window.parent`'s binding is, a `srcdoc` frame and a cross-origin frame calling the binding from their own context are refused.

### Input reaches a tab Chrome would call hidden (T-5332)

- **A real-Chrome pin that F-1011's focus emulation delivers INPUT, not just frames (T-5332).** New `tests/test_e2e_hidden_tab_input.py` with `tests/fixture_app/hidden_input_probe.html`, whose key and click listeners drop everything while `document.visibilityState` is `hidden`. On a `new_tab` tab covered by a later tab, `type_text` must leave the field holding the typed text and `click_element` must register one click, each in its own node, with the page `visible` and `hasFocus()` true. A third node is a fixture self-test (a covered tab no tool armed reads `hidden` and the page drops in-page keys and a click). Headless and headed; the premise that a covered tab reads `hidden` is asserted everywhere except headed Linux on bare Xvfb, which skips by name. With `window_sizing.enable_focus_emulation` rebound to a no-op both the typing and the click nodes fail in both modes. Test-only.

### Fixed: three load-sensitive test pins no longer flake under a busy lane (T-7509, T-7518, T-7496)

- T-7509: `freeze_capture.before_heal` gave the thread hop that renames the healed dump the capture's `HEAL_WAITS_FOR_CAPTURE_SECONDS` as its budget, so a test that shortens the capture's wait to 0.05 s to cut a hung dump also cut the rename on a loaded host (`dump_kept` missing). The rename has its own `HEAL_WAITS_FOR_MARK_SECONDS` (same 10 s default, production unchanged), which that pin leaves alone.
- T-7518: the `devtools_port` pins that expect an answer (`_short_waits(patience=ANSWER_PATIENCE_SECONDS)`) no longer share the 1 s patience of the pins that expect the refusal: a loop stalled past 1 s before the first throwaway was asked turned the answer into F-1009. They end when the answer lands, so the long patience costs nothing.
- T-7496: the real-canary pin waits (10 s deadline) until the child has woken and the window has passed, instead of sleeping a fixed 0.8 s that a starved host spends before the child is scheduled.

### The session manager relies on mcp 1.30's own discard of ended sessions (T-6904)

`HygienicSessionManager._forget_if_deleted` (F-960) dropped a session from the
table when its client's DELETE landed. Since mcp 1.30 the SDK's
`_discard_session` does that for every way a session can end (client DELETE, idle
timeout, crash), so the local copy was a second way to do the same thing and is
gone; the sweep still prunes the manager's own `last_seen` entry for any id no
longer listed. The leak-control test now turns off only the SDK's discard.

### Changed

- Docs only: fastmcp line citations in `logging_setup.py` and `test_payload_log_floor.py` re-pointed to 3.4.11 (`mcp_operations.py`:212) and the argument-validation census note corrected (T-7456).

### A foreign interpreter's own crash is no longer reported as ours (T-7828)

- **`observability._scrub_event` drops a hook-captured event with no frame of ours in it (T-7828).** `sentry_sdk.init` installs `sys.excepthook` for the whole process, and the OSSF package-analysis sandbox runs our entry points inside its own `analyze-python.py`: that script's unrelated `ValueError: I/O operation on closed file` reached the hook and was reported under our release, one event per PyPI release. An event whose mechanism is `excepthook` or `threading` (the two process-global hooks the SDK installs) is now dropped when no frame of any exception in it is in this package, by module name or by file path (the backend runs `embedded/server.py` as `__main__` under `runpy`). Judged on the event, not on `argv[0]` or how the process was launched. A handled `capture_exception`, an uncaught raise through our code, and an exception with no frames at all are still reported. The accepted cost: a crash in a thread a LIBRARY started (the target and every frame outside our package, e.g. a websockets/anyio worker) is now dropped too; our own threads (`freeze_capture`, `serve_startup`, `singleton`, the proxy's error reporting) have targets in our package and are still reported. Pinned in `tests/test_observability_foreign_hook.py` through child interpreters that run the real `sentry_init` over a capturing transport.

## 2.1.42

### Fixed: the Proactor reset pins run on Python 3.11 (T-7495)

- `tests/test_proactor_accept_survives_reset.py` called `asyncio.run(scenario(), loop_factory=asyncio.ProactorEventLoop)` in `test_the_listener_survives_a_storm_of_resets` and `test_close_still_ends_the_accept_loop_without_spinning`. `loop_factory` on `asyncio.run` is Python 3.12+; the project supports `>=3.11`, so both raised `TypeError: run() got an unexpected keyword argument 'loop_factory'`.
- Measured in publish run 40046879814, gate / unit-tests (Windows/X64 py3.11): 2 failed, 5333 passed. 2.1.41 was tagged but not published because of it.
- Both calls now use `with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner: runner.run(scenario())` (`asyncio.Runner` exists since 3.11), which keeps the real `ProactorEventLoop`. Test-only; `src/` is unchanged.
- Verified on Python 3.11.14 with that file: before 2 failed, 10 passed; after 12 passed (3.13 venv: 12 passed).

## 2.1.41

### Security: fastmcp 3.4.11 (GHSA-7xgj-8392-5q4r, T-7399)

- **fastmcp and fastmcp-slim 3.4.8 -> 3.4.11 (GHSA-7xgj-8392-5q4r, medium: "Post-transform component authorization is skipped on direct calls").** The advisory covers `>=3.0.0,<3.4.10`; it failed the `python-audit` job. `pyproject.toml` pins both packages, so both pins move together.
- A grep of `src/` finds no `add_transform`, `require_scopes`, `AuthCheck` or `auth=` use, so the project does not configure the authorization path the advisory describes. The bump clears the audit; it is not a response to a reachable exploit.
- `uv.lock` changes only `fastmcp` and `fastmcp-slim` (versions, sdist and wheel hashes) plus a new `certifi` dependency edge on both, which 3.4.11 declares; `certifi` was already locked. No other package moves.
- Verified: `uvx pip-audit==2.10.1` on the exported lock reports no known vulnerabilities; the release-gate handshake journey against the installed launcher reports 97 tools; 480 targeted tests pass (tool registry, protocol surface, wire semantics, host/origin guard, error and logging pins).

### Script bodies, credentials and spill files stay off shared surfaces (F-I, F-J, T-6205, T-6534)

`execute_python_in_browser` logged the translated JavaScript, and its failure
path logged the Python source, at INFO on `stealth.backend`: the durable log
under `~/.stealth-mcp/logs`, and a Sentry breadcrumb on the next error event, so
a script such as `document.cookie='sid=...'` left the machine verbatim. Those
lines now carry a length and a short sha256 (`DebugLogger.fingerprint`), and
`execute_cdp_command` logs the parameter names rather than their values
(`Network.setCookie`, `Runtime.evaluate` and `setExtraHTTPHeaders` params are
credentials and script bodies by construction). The Sentry scrubber
(`observability._scrub_event`, still the one hook) gained the rule it lacked:
`Cookie:`/`Set-Cookie:`/`Authorization:` values, `token=`/`secret=`/`password=`/
`api_key=`/`apikey=`/`secret_key=` values (so also `access_token`, `refresh_token`,
`x-api-key`, `x-auth-token`), a bare `Bearer <token>` and JWT shapes are replaced
in every string it walks, which includes messages and breadcrumbs. A quoted value
runs to its closing quote, so `password: "two words"` goes whole. The rules are
not run on a stack frame's `context_line`/`pre_context`/`post_context`, which are
source code (`def login(self, password: str, token: str)` used to lose its
parameter list); the URL, JWT, bearer, email and home-path rules still are. The
value of a request header NAMED authorization, proxy-authorization, cookie,
set-cookie, x-api-key or x-auth-token is dropped whatever it looks like, whether
the headers are a mapping, a list of `["Name", "value"]` pairs or a list of
`{"name": ..., "value": ...}` entries, and the request's `cookies` entry is
dropped (T-6534). The spill directory for over-size tool results is created 0700
and each spill file 0600, on POSIX; the default `~/.stealth-mcp/element_clones`
is also narrowed if an earlier version made it looser, but a directory you set
with `STEALTH_MCP_CLONE_OUTPUT_DIR` that already exists keeps its mode (it may be
a shared group directory or your home). Not done: the same permissions for the
other state, lock and profile directories (F-K's general `ensure_private_dir`
sweep), `get_cookies` returning the whole jar (F-H), `log_error` rendering
`str(exc)` into the local log file, the dynamic-hook sandbox `print` and
compile/exec-error lines at INFO (a hook can print a header, and an error can
quote hook source), query strings in the URLs the hook and clone logs record,
and a sweep of every other free-text log line for secrets, which the scrubber
rules backstop only for Sentry, not for the local log file.

### Four CI integration flakes (F-1014, F-1015, F-1016, F-1022)

- **A slow Chrome is no longer refused as a stranger (F-1014, T-5899).** `devtools_port.confirm_ours` gave the browser 10 s to answer
  `SystemInfo.getProcessInfo`, and on a starved macOS runner our own healthy Chrome did not, so the spawn failed with "did not say which process it
  is". The 10 s stays as a floor; past it the SAME request keeps being waited on, up to `IDENTITY_PATIENCE_SECONDS` (60 s), for as long as the pid we
  launched is running. The proof is unchanged (the answer's `browser` pid must be ours or a descendant's, a stranger is refused the moment it answers),
  a launcher that is gone gets no extra wait, silence past the patience is still a refusal, and a late answer is logged with how long it took.
- **The SIGTERM pin waits for a server that is serving (F-1015, T-5901).** `test_sigterm_on_a_real_backend_is_a_clean_shutdown` sent SIGTERM as soon as
  `Application startup complete` was logged, which the lifespan writes BEFORE uvicorn binds the socket; a signal in that window makes uvicorn's
  `_serve` return without `shutdown()` and the log has no `Application shutdown complete`. The pin now also waits for an HTTP answer. Test-only: no
  product code changes (the same early return noises a stop sent in that few-millisecond window, which is left as is).
- **A failed tab close names its type (F-1016, T-5900).** `asyncio.wait_for` raises `TimeoutError()` with no text, so the warning read
  `Failed to close tab for <id>: ` and a CI failure said nothing. The line is now `...: TimeoutError` / `...: <Type>: <text>`. Diagnosis only: the
  race behind that one occurrence is not proven (`audit/stage2/finding_F1016_tab_close_failure_names_no_type.md`).
- **`close_instance` of a crashed browser answers `closed: True` whichever call noticed the crash (F-1022, T-5956, closes F-789).** A browser that died on its
  own was discarded by the next tool call, after which `close_instance` found nothing and answered `False`; when the failure surfaced first, the same close
  answered `True`, so `test_crash_recovery_after_the_owned_chrome_is_killed` flipped on macOS. The discard now records the id and the next `close_instance`
  claims it once (True; a second close, or an id never held, is False). The resilience pin asserts `True`; both orderings are pinned hermetically.
  The two orderings now also end in the same STATE, not only the same answer. The discard used to pop the spawn's `profile_selection` that `close_instance`
  reads, so a close arriving second skipped what the same close does when it notices the crash itself: it left the crashed clone's directory in
  `clone_protection.PROTECTED` (sweep-exempt until a backend restart, a disk leak), skipped the `default` seed refresh, and never refused an unnamed close
  of a crashed `fleet` or `default` browser. A crash discard now releases the clone directory itself (`clone_protection.release_selection`, the one rule for
  "is this a disposable clone", also used by `close_instance`), and keeps the selection until that browser is closed. The
  `close_instance` tool still does no instance lookup (a lookup discards a dead browser, F-966): the manager notes, as it claims an instance, that its
  process was already dead, so both orderings answer alike; because a discard already released the directory (which a respawn may since have reserved), a
  close of a discarded id never releases it again. **Decisions:** the seed is NOT refreshed from a `default` browser known to have crashed (its profile may be torn and master-profile
  loss is top severity): the answer is `seed_refreshed: false, seed_error: "default-crashed"` in both orderings; the shared-session refusal is kept (an unnamed close still names
  the `fleet`/`default` profile it was, and a refused close does not consume the claim, so `session="fleet"` still answers `closed: True`).
  **A discard record never unlocks the shared-session guard:** a re-attach reuses recorded instance ids (F-888), so a record for an id could outlive and outrank the LIVE
  selection under it (three `fleet` close-guard pins failed in the full lane for exactly that, green alone). The live selection is now authoritative, an unnamed close is refused when
  EITHER the live or the discarded selection is `fleet`/`default`, a stale record is dropped when a live browser's close succeeds, and the suite clears `tool_errors`' departed
  stores before each test.

### The path tools refuse secret locations, never overwrite unasked, write owner-only and redact credentials; `get_cookies` stops returning the whole jar (F-1025)

T-6207 (security sweep 2026-10-22, F-E / F-F / F-H): four tools take a path a hostile page can steer an agent into choosing, and `get_cookies` documented "current page" while returning every cookie of every site.
New `embedded/path_confinement.py` is the one home. **A deny-list, not an allow-root**, because `settings` has no allow-root to extend and inventing one would break every working upload/export until an operator configured it on a local single-user tool: `~/.ssh`, `~/.aws`, `~/.config/gcloud` (and `AppData/Roaming/gcloud`), `~/.gnupg`, the Chrome/Chromium/Edge/Brave/Firefox profile roots on all three platforms, `.env` / `.env.*` files (not `.example`/`.sample`/`.template`/`.dist`), this server's state directory and the browser-session root. It is checked on the REAL path (symlinks and Windows junctions followed) and the tool uses the path it checked; the refusal is a `ToolError` that names the rule, never the path (F-877).
`upload_file` refuses a denied path before the page ever sees it. `export_debug_logs`, `export_network_data` and `take_screenshot(file_path=)` refuse a denied destination, refuse to replace an existing file unless the new `overwrite=True` is passed (one atomic `O_EXCL`, on the FINAL path: the pickle formats rewrite `.json` to `.pkl`), and create the file `0600` on POSIX (a no-op on Windows). A failed screenshot removes only the empty file it made. **Behaviour change:** a repeat call to the same EXPLICIT path now needs `overwrite=True`. `export_debug_logs` with no `filename` is unaffected: it writes a new `debug_log_<UTC timestamp>_<random>.json` (O_EXCL) in the working directory each call and answers with that path (`filename` now defaults to `None`, not `debug_log.json`). It is the only tool of the four with a default output name.
`export_network_data` replaces the values of `Cookie`, `Set-Cookie`, `Authorization` and `Proxy-Authorization` (case-blind) and the request cookie map with `REDACTED`, the names kept; `include_credentials=True` keeps them. `get_cookies` with no `urls` now returns the cookies of the page the tab shows NOW (the live URL, the same `tab_identity.refreshed` that `set_cookie` uses; a tab with no http/https URL answers `[]`, never the jar); the whole jar, HttpOnly included, is the explicit `all_sites=True`. The doc already said "current page", so the behaviour moved, not the sentence.
The served surface changes on purpose: `upload_file`'s refusal is in its error only; `export_debug_logs`, `export_network_data` and `take_screenshot` gain `overwrite`, `export_network_data` gains `include_credentials`, `get_cookies` gains `all_sites`, so `tests/goldens/tool_surface.json` is regenerated with `tools/dump_tool_surface.py --write` in this same change. Not covered here: `import_network_data` (F-G, a read that echoes nothing), the `browser://{id}/cookies` resource (`server.py`), and `execute_cdp_command`, which can still read the jar by design.
Review pass (PR #274): **Windows spellings.** `os.path.realpath` keeps a `\\?\C:\...` prefix, so `\\?\<home>\.ssh\id_x` used to read and `\\?\<home>\.aws\credentials` used to be truncated past the deny-list; the prefix is now stripped before comparing, and UNC (`\\server\share`, `\\localhost\C$\...`, `\\?\UNC\...`) and device (`\\.\`, `\??\`, `\\?\GLOBALROOT`, a volume GUID) paths are refused outright by every path tool, as typed and as resolved, with the rule named and never the path. (A file on a mapped network drive is therefore refused too.)
**Deny-list widened:** `.netrc` / `_netrc` / `.git-credentials` / `.npmrc` / `.pypirc` by NAME wherever they sit (like `.env`), `~/.config/gh`, `~/.config/git/credentials`, `~/.docker`, `~/.kube`, `~/.azure`, `~/.claude`, `~/.stealth-mcp`, macOS `~/Library/Keychains`, Windows `AppData/{Roaming,Local}/Microsoft/{Credentials,Protect,Vault}`, the Chrome Dev/SxS/Canary/`google-chrome-beta`/`-unstable`, Edge Beta/Dev/SxS, Vivaldi and Opera profile roots, and the platform-default browser-session root in addition to the configured one (so redirecting `STEALTH_MCP_BROWSER_SESSION_ROOT` does not un-protect profiles left in the default place).
**Redaction widened:** with `include_credentials=False` the export also hides `x-api-key`, `x-auth-token`, `x-csrf-token`, `x-xsrf-token`, `x-amz-security-token` and any header whose name contains `token`, `secret`, `api-key` or `apikey` (case-blind; one home, `network_export.is_credential_header`).
**An unwritable destination** (missing folder, permission, a directory in the file's place, a folder that cannot be created) is a `ToolError` that names the file's basename and the OS reason, never the folder: `str(OSError)` embeds the absolute path (F-877), and the OSError is no longer chained.
Still deferred (follow-up task, not covered by F-1025): the `browser://{id}/cookies` resource, `execute_cdp_command` (`DOM.setFileInputFiles` and the cookie methods), `post_data`, query strings and bodies in a network export, truncation before the capture with `overwrite=True` (`take_screenshot`), hardlinks to a secret, autostart / shell-rc / `.git/hooks` write targets, and the check-then-use gap between `upload_file` and the form submit. `%APPDATA%` / `%LOCALAPPDATA%` redirected away from `<home>\AppData` are not read (env access has one home, `settings`).

### A refused loopback dial is retried, and the navigate bound counts only the main frame (F-1026, T-6363 part 2)

`backend_client.http_client`, the one transport every CLI verb and the stdio proxy's bridge ride, now builds its `httpx.AsyncClient` over
`httpx.AsyncHTTPTransport(retries=3)`, so a backend that is mid-restart and refuses (or times out) the first dial is dialled again instead of failing
the call. httpcore retries only connection establishment (`ConnectError`, `ConnectTimeout`), before a single request byte is written, so a tool can
never run twice because of it; `proxy_selfheal`'s replay is untouched. Pins drive the real client against a real loopback listener whose first dial is
refused (it fails with `retries=0`), and a request that WAS sent and whose connection was then dropped is seen by the server exactly once.
The cost is on a backend that is really down: it now takes about 1.5 s (backoffs of 0, 0.5 and 1 s) to report the refusal, on
every verb, and a dial that hangs rather than being refused can take up to four connect timeouts. Both are loopback-only.

Three follow-ups to the navigate bound above. Only the MAIN frame's `Page.frameStartedLoading` (the frame whose id is the tab's target id) lifts the
bound now; a stale page's iframe loading no longer counts as the navigation having started. The 10 s ceiling also applies when the budget is larger
(it is `min(10 s, timeout / 3)`), so a CPU-starved first navigation that is silent for more than 10 s is treated as stale: the tab is replaced and the
navigation retried once; a PINNED caller gets a `ToolError` after 10 s of silence and no retry. Once the main frame has started, the attempt keeps the
whole budget before it is called stale. The `Page.frameStartedLoading` listener is pinned to be removed however the attempt ends.

### The gated load page is a registered fixture route (F-1000, T-3102)

- **The F-1000 gated load page is an ordinary route (T-3102).** `/cov/gated_load.html` moved out of `test_e2e_load_milestone.py` (a second page builder registered by `monkeypatch.setitem`) into `fixture_routes_cov`, registered in `ROUTES` and `DYNAMIC_PAGES` like its `/cov/*` siblings. Test-only, behaviour unchanged.

### A 401 is its own heartbeat verdict, not a strike; the token regex is exact; Windows refuses a foreign-owned token file (F-1018, T-6367)

Follow-ups from the F-1018 bearer-token review. The watchdog's `Heartbeat` read a 401 as "dead", so a client that could not read the token file
(deleted, locked by antivirus, another user's) struck a HEALTHY backend three times, the confirmation probe 401ed the same way, and the backend was
condemned and replaced (one that owned browsers was spared by F-886, an idle one was killed), with only a debug line to show for it. `Heartbeat.verdict`
now answers `alive`, `unauthorized` or `dead`; `alive()` is False only for `dead`, so a 401 is never a strike, and the 401 sentence
(`backend_token.UNAUTHORIZED`) is logged at WARNING once per run of 401s instead of per beat. The readiness and identity probes (`ready`, `await_ready`)
are unchanged and still read a 401 as not ready. `backend_token`'s token pattern is `{43}`, not `{43,}`, so a file that was appended to is replaced
instead of trusted. On Windows `_refuse_a_foreign_file` now compares the file's owner SID (`GetNamedSecurityInfoW`) with the current user's and
refuses a token file owned by anyone else, or whose owner cannot be read, with the same sentence POSIX gives; before it returned at once on Windows, so
a pre-existing token file owned by another principal was accepted (it was only re-ACLed, and its owner keeps implicit WRITE_DAC). A token file made by
an elevated process is owned by the Administrators group (the token's default owner) rather than the user, so the token's user and its default owner are both accepted and any other owner is refused. A 401 to the heartbeat after an outage or a 200 logs the warning again. Not done: the cold-start and self-heal paths still read a 401 as not ready, so a client that cannot read the token can still have an idle healthy backend replaced (T-6550); and a
canary that an `Authorization` header never reaches a Sentry event (`observability._scrub_event` removes no headers by name; safety rests on the
SDK's defaults, and a real canary needs a live Sentry client).

### A python binding answers only the page it was made for, and the tool descriptions say plainly that hooks and bindings are host Python (F-L, T-6206)

`create_python_binding` runs the caller's Python in the backend process with real builtins and registers it with `Runtime.addBinding`, which
Chrome exposes to every frame of the tab, cross-origin iframes included, and keeps across navigations. `on_binding_called` ignored the calling
context, and the registry was one name-keyed dict shared by every instance (a second instance's binding of the same name replaced the first). So
any script a tab ever loaded after a binding was made could call host Python with arguments of its choosing. Now each binding is bound to its tab
(the registry key is `(target_id, name)`) and to the main frame's default execution context, learned from `Runtime.executionContextCreated`
(replayed for every existing context when the tab's watch disables and re-enables `Runtime` once, handlers attached first) and kept as BOTH
`id` and `uniqueId`, because ids are per-isolate counters that repeat across renderer processes. `bindingCalled`'s own `executionContextId`
must equal it. A call from any other context is dropped without running the function and without a reply, and logged at WARNING with the
binding, tab and both context ids but never the arguments (once per calling context, at most 16 per binding, so a page cannot flood the
log). The binding is dropped (its registry entry goes and `Runtime.removeBinding` is sent) on any of: `executionContextDestroyed` naming
its id or its `uniqueId`, `executionContextsCleared`, a context created with the same id but another `uniqueId` (or a new main-frame default
context), or a main-frame `Page.frameNavigated`. The context is read and the binding registered with no await between, and the creation
re-checks after `Runtime.addBinding` and after the wrapper is injected (in that context, by `uniqueContextId`), so a navigation in between
makes it raise and leave nothing registered. If Chrome reports no default context for the main frame the tool raises and registers nothing.
One handler set per tab, however many bindings: each tab has a single watch that dispatches by registry lookup, where each create used to
add three more handlers for the life of the tab. Re-creating a name on a tab replaces its binding. `get_function_executor_info` still lists
binding names. Not done: script in the creating context itself (the page's own scripts, same-origin frames included) can still call the
binding, because that is what a binding is for, so one should be created only on a page that is trusted; the Python is still unsandboxed
host code; and a closed tab's registry entry is not reaped. Part 2 of F-L: `create_dynamic_hook`'s `exec` of `function_code` and `eval` of
`custom_condition` use a trimmed `__builtins__` that reads as a sandbox and is not one (the injected `fnmatch` reaches `os`). No sandbox is
built. `dynamic_hook_system`'s docstring and comments, and the `create_dynamic_hook` and `create_python_binding` descriptions, now say it is host
Python exec. The `create_dynamic_hook` and `create_python_binding` entries in the SOFT golden `tests/goldens/tool_surface.json` change for those
descriptions (the latter adds "including same-origin frames") and nothing else.

### F-1025 follow-ups N1-N3: Windows trailing dot/space, wider header redaction, more secret locations (T-6403)

- **A trailing dot or space no longer hides a denied directory on Windows (N1).** Win32 drops them from every path segment, so a not-yet-existing
  `~/.kube.\config` or `~/.gnupg.` passed the deny-list and `precreate_private` created it under the denied name. `path_confinement._win_canonical`
  strips them per segment, applied in the one place the deny-list compares (and to the `.env` / `.netrc` name rules), on Windows only.
- **The export redacts more credential headers (N2).** `x_api_key`, `api_key`, `x-authorization`, `cf-access-jwt-assertion`, `x-session-id` and
  `password` (and their kin: `-` and `_` are read alike, markers `authorization`, `password`, `passwd`, `jwt`, `session`, `credential` added).
  `content-type`, `accept` and `user-agent` stay visible, pinned.
- **More secret locations are refused (N3).** `~/.pgpass` (and the Windows `postgresql\pgpass.conf`), `~/.vault-token`, `/proc/self/environ` and
  `/proc/<pid>/environ`, and a Chrome profile `spawn_browser(user_data_dir=<any path>)` put outside the session root: a directory carrying the clone
  marker or a `LOGIN_WITNESSES` file (`profile_seed`, the repo's own two definitions) refuses everything under it. N4 (a mapped network drive stays
  refused) is unchanged. Review round: a path the OS cannot resolve (`~/.pgpass::$INDEX_ALLOCATION`, a NUL byte) is a `ToolError` naming no path;
  `Access-Control-Allow-Credentials` stays visible; `x-auth-key`, `x-access-key`, `ocp-apim-subscription-key`, `x-functions-key`, `x-amzn-oidc-*` and
  `x-hub-signature[-256]` are redacted by name; a profile holding only `Local State` or `Profile N/` login files is recognised. Audit: `audit/stage2/finding_F1025_path_tools_secret_locations.md`, section "Follow-ups N1-N3".

### A 401 never condemns a healthy backend on the cold-start or self-heal path (F-1018, T-6550)

The T-6367 follow-up left two readers of the same probe reading a 401 as "not ready". `singleton._same_identity_backend_ready`, the reuse gate, builds on
`backend_probe.ready`, so a proxy that could not read the token file (deleted, locked by antivirus, another user's) got `None` from
`_find_running_server`, `_clear_stale_backend` saw `reusable()` False and TERMINATED an idle, healthy backend (only F-886's browser protection spared
one), and `proxy_selfheal._confirm_bridge_verdict`, which asks the same gate, answered DEAD after a lost connection. `backend_probe.probe` now answers
the heartbeat's own verdicts (`alive` / `unauthorized` / `dead`, no second vocabulary) for one `initialize`, and `ready` is `probe == alive` for the
callers that need "can I talk to it". The gate treats a 401 as alive, with three conditions that keep that from being a hole:

- **The 401 must be OUR backend's.** `backend_token.is_our_refusal` (the middleware's own body and `www-authenticate: Bearer`, from the same constants
  that write them) is judged in one place, `backend_probe`; a 401 in anyone else's words is a stranger and reads `dead`. The process listening on the
  port must also be our recorded backend (`_backend_pid_on_port(port) == the recorded pid`). Without both, a dead backend's port taken by another
  auth-protected server would have been adopted, and our bearer token bridged to it.
- **A 401 that never ends is cured by a restart, and only safely.** A token file regenerated under a backend that kept the old token in memory 401s every
  client for ever. Past `PERSISTENT_UNAUTHORIZED_SECONDS` (120 s of one unbroken run, any other answer ends it) the gate stops vouching for it, so
  `clear_stale` evicts and respawns it (the new backend loads a fresh token), and F-886 still spares one that owns browsers. The WARNING, the CLI's
  unauthorized message (`backend_token.UNAUTHORIZED`) and `status` now name the cure, `stealthy restart`.
- **A record without an integer pid vouches for nothing**, so a lookalike 401 is never adopted when both the record and a failed listener lookup say "no pid".
  A persistent 401 on a backend that owns browsers is spared for good, and the proxy's "unreachable" log line and event (`hint`) then carry the same
  `backend_token.UNAUTHORIZED` sentence naming `stealthy restart`. On macOS `psutil.net_connections` may need root; the listener lookup is then `None`, so our
  own 401 is not reused and the path falls back to the eviction attempts (fail-safe).
- **One `initialize` per gate pass.** `refusal` reads the answer the pass's ready probe just got instead of asking again.

`await_ready` logs the cause once per run of 401s while it keeps polling, and the legacy-heartbeat fallback reads a 401 the same way. `status`/`doctor` show a
backend that answers with its own 401 as `refusing` ("running on port N, REFUSING our token; run `stealthy restart`") instead of `wedged`; `kill-orphans`
treats it as a running backend. A dead (refused) backend is cleared and answered DEAD as before, and so is a stale-version one, which is still evicted
whatever it answers. Not changed: port selection and the release-gate probes still use `ready`.

### Security: certifi, Pillow 13 and mcp 1.30 (T-6750)

- **certifi 2026.4.22 -> 2026.10.19 (CRITICAL, GHSA-6q48-6c7w-9gw2).** The old bundle trusted emSign root CAs whose intermediate CA keys are compromised. certifi is
  transitive (httpx/requests), so only `uv.lock` moves.
- **Pillow 12.3.0 -> 13.0.0 (34 advisories, 5 high: GHSA-p4wg-p73j-c528, GHSA-65qm-jvmh-6pqg, GHSA-58r4-6rv3-gfh8, GHSA-g7cr-3p24-7wf7, GHSA-78g4-xqwv-q3g8).**
  The one use (`take_screenshot`'s `Image.open` / `new` / `convert` / `paste` / `split` / `save`) calls only APIs 13.0 keeps; no code change.
- **mcp 1.28.1 -> 1.30.0 (GHSA-84m7-p3x7-pcfv, unbounded session accumulation in the StreamableHTTP transport).** `fastmcp-slim` 3.4.8 declares `mcp>=1.24,<2`, so 1.30.0 is in range.
- **mcp 1.30 changes three server defaults,** none configured by FastMCP: a 30-minute idle-session timeout (an open GET stream counts as in flight, so a live proxy is exempt), a 4 MiB request-body cap (413 beyond it) and a 10,000-session cap (503). A census of the tool signatures found no tool that carries a single inline argument near 4 MiB (file tools take paths).
- `uv.lock` changes only those three packages. `uvx pip-audit` on the exported lock reports no known vulnerabilities (it reported 37 before).

### CI takes at most about 9 runners at once: 3 unit-test cells, 2 per other matrix, in two waves (T-6909)

The org runner pool is shared (28 runners) and one run once held 15 of them.
Each `release-gate.yml` matrix now sets `max-parallel: 2` (unit-tests 3), and integration, transport,
offline-stealth and install-smoke wait for unit-tests and coverage. Cells are unchanged.
A run takes about 60 min instead of about 30. A unit-tests or coverage failure now skips the
wave-2 jobs (integration, transport, offline-stealth, install-smoke), so a red run shows only
the wave-1 failures.

### The pre-push lane's deadlock and job-escape pins no longer race a loaded host (T-6907)

Two tests failed in the local pre-push lane under host load and passed alone.
`test_export_to_file_paginated_does_not_deadlock` joined its export thread for
5 s, which a starved thread can miss; the join is now a 60 s hard bound (a real
deadlock never finishes, so any finite bound still fails it). The F-867
job-escape pin ran the shipped 20 s scheduler pid hand-back, so a slow task
dispatch fell to the plain spawn and read as a missing scheduler rung; the
helper process now widens `PID_READY_TIMEOUT` to 60 s (the product constant is
unchanged), and the announce join (90 s to 120 s) and helper exit wait (15 s to
60 s) were widened to sit outside it. Tests only; each pin was re-proved RED
under mutation (a plain `Lock`; no scheduler rung).

### Pull requests run a smaller CI tier; main, tags and manual runs still run every cell (T-6910)

A pull request now runs the PR tier of the release gate: Linux only (unit-tests on
3 Pythons, coverage, integration, transport, offline-stealth, the wheel install-smoke)
plus quality, known-gaps, build-dist and package-verify, 12 of the 28 ledger cells
(Windows, macOS and the sdist smoke wait for the merge). Pushes to main, tags and
`workflow_dispatch` run all 28, and any event the tier table does not name falls
back to all 28. The tier is a named subset of `REQUIRED_CELLS` in
`tools/release_schema.py`, re-exported by `tools/release_evidence.py`: a new `plan`
job asks it which matrices to run, and the `release-evidence` aggregate derives the
same tier from the same event, so a PR is never credited with a cell it did not run
and a tag can never be qualified by the smaller ledger. `release-gate.yml` no longer
carries its own cell lists.

Benefit: a PR uses 12 of the 28 cells and none of the slow Windows/macOS runners, so
it finishes sooner and takes far less of the shared runner pool. Cost: a PR can be
green and still break only on Windows, macOS or in the sdist; that is caught on the
push to main, after the merge. The required check name (`release-gate / release-gate`)
is unchanged. A PR's own code computes its tier, so the tier is only as trustworthy as the
merged code: pushes to main and tags run the merged tier table, not the PR's.

### A lost F-1009 identity query is asked again (T-7014)

- **A healthy spawn is no longer refused after 60 s of silence on one lost request (T-7014).** `devtools_port.confirm_ours` sent `SystemInfo.getProcessInfo`
  once and waited on it; nodriver's `send` can lose a request without raising (the websocket send task fails, the listener dies, a close ends the
  listener without failing the pending futures), so a macOS CI spawn waited the whole patience and failed with "did not say which process it is". The
  read-only query is now asked again once per `IDENTITY_TIMEOUT_SECONDS`, each time over a throwaway connection to the same browser endpoint that is closed
  however the request ends; the launch's own connection is never dropped, because Chrome scopes `Target.setDiscoverTargets` to the websocket and the
  launch's popup handling would lose its target events. The first answer counts, a request that failed is logged and skipped, and an answer naming a pid
  that is not ours still refuses. Silence past `IDENTITY_PATIENCE_SECONDS` is still a refusal.

### The idle-canary pin waits for the child's exit, not the product's 2 s reap budget (T-7028)

`test_the_real_child_wakes_and_is_gone_after_stop` asserted the IDLE-priority child had
exited the instant `stop()` returned, but `stop()` waits only `CANARY_REAP_SECONDS` (2 s)
and logs `not reaped yet` past it, which is correct. On a starved pre-push lane the child
took longer and the pin failed. It now waits up to 30 s for the exit itself. Test only.

### Dependabot config and a PR-time dependency audit (T-6750)

- **Dependabot now watches `uv` (pyproject.toml + uv.lock), `npm` (the husky root) and `github-actions`**, weekly, minor and patch grouped, security updates in their own group. `uv` alone covers the Python lock; there is no second `pip` entry.
- **`.github/workflows/security-audit.yml` runs on PRs that change `uv.lock`, `pyproject.toml`, `package.json`, `package-lock.json` or the workflow itself, and weekly**: an inline `npm audit` of the npm lock, dev dependencies included because husky is the only one (the org workflow lives in a private repo, which a public repo cannot call), plus `pip-audit` over `uv export` of the locked requirements, since the org workflow does not read `uv.lock`. On 10-23 the locked set (104 pins) audited clean and `npm audit` found 0 vulnerabilities.

### resolve_chrome no longer writes an empty Chrome version on a cold Linux runner (T-6555)

`tools/resolve_chrome.py` ran `<chrome> --version` once with a 30 s bound and
swallowed the timeout, so a cold runner wrote `"version": ""` and
`release_records` rejected the evidence later. On Linux it now reads the dpkg
package version and still runs `--version` (one retry, 2 x 45 s), because the
cold-start probe counts on this step having started the binary once (F-870). The
dpkg value wins when it answers, so a hung `--version` costs up to 90 s there but
never empties the version. The step exits non-zero naming the cause (timeout,
launch failure or no version in the output) only when dpkg gave nothing and
`--version` also failed. Windows and macOS are unchanged.

### Test harness: `release_gate_harness` split by concern (T-6148)

- `tests/release_gate_harness.py` (2313 lines) is now the entry point (`run_release_gate_journey`, `gate_workspace`, `RawStdioWire`) plus a re-export of five siblings: `_consts`, `_fixture`, `_env`, `_journey`, `_soak`. Code moved verbatim (all 97 top-level definitions AST-identical); every importer is unchanged except `test_release_gate_harness_ports.py`, which now patches `_os_assigned_port` on `release_gate_harness_env`, where `_pick_free_port` looks it up. `fixture_routes.py` (908 lines, already split) is left alone. Test-only, no product change.

### A client reset during accept no longer closes the backend's listener on Windows (T-6363 part 3)

- On Windows uvicorn serves on asyncio's Proactor loop, whose accept loop closes the LISTENING socket on any accept `OSError`. A client that reset while its
  connection was pending in `AcceptEx` (`WinError 64`) therefore left a backend that was up, held its established sessions, and refused every new connection;
  the 12-session startup herd died of it (CI run 39833151221, "connection ... broke while 'tools/list' was in flight", `Accept failed on a socket`).
  `proactor_accept.install()` (called by the backend only, before `mcp.run`) wraps `IocpProactor.accept` so a reset-class error re-arms the accept and logs a
  WARNING; close, cancellation and every other error behave as before. Pinned against the real `ProactorEventLoop` with a 200-connection RST storm.
  The reset WARNING is throttled (the 1st, then every power of ten from the 100th) and a connection accepted for a loop that has gone is closed at once.
  A run of more than 10,000 consecutive resets with no real connection (the 10,001st) still surfaces the error and closes the listener (only a local RST flood can do that, and it is no worse than before).
  The throttle covers this WARNING only: asyncio's own "Task exception was never retrieved" line for each reset is unchanged, and the failed connection socket is still left to garbage collection, as before.
  Not fixed here: the proxy does not replay an idempotent in-flight `tools/list` after a break (`PendingCalls` fails all, by design).

## 2.1.40

### CI cancels a pull request's superseded runs (T-5430)

`test.yml` now has a `concurrency` group keyed on the PR number (or the ref)
with `cancel-in-progress` true for `pull_request` events only, so a new commit
stops the previous full 3-OS gate. Pushes to main/dev, `v*` tag runs and manual
runs are never cancelled. A test pins the shape.

### CI runs the not-integration suite once per cell (T-6149)

`release-gate.yml` ran `pytest -m "not integration"` twice on py3.12 on every OS,
once in `unit-tests` and again in `coverage`. The `coverage` job (floor, per-OS
`coverage-*` artifact, evidence record) is now the py3.12 run and `unit-tests`
covers py3.11, py3.13 and the Linux py3.14 cell, so three full suite runs per
gate are gone. The required check (`release-gate / release-gate`) is unchanged;
the evidence ledger's `unit-tests/*-py3.12` cells are now `coverage/*`. A test
pins that no (OS, python) cell runs the suite twice.

### `click_element` lands where it aimed under a device-metrics override, and a miss raises (F-1017)

Under `Emulation.setDeviceMetricsOverride` with a `scale` (what DevTools' device mode sets to fit an emulated screen into the window), `click_element`'s
mouse input reached the page at `x / scale`: aimed at CSS (100, 290) it arrived at (80, 232) at `scale: 1.25` and at (125, 362) at `0.8`, and hit
`<body>`. The tool's own hit-test is `document.elementFromPoint` at the unscaled point, so it still named the button and the miss was silent
(T-5907, seen on a 360 px walk of unotes.net). Nothing in CDP reads the scale back, so `click_target.click` (the one coordinate click, `dom_handler`'s
only caller) now MEASURES it: a `mouseMoved` is observed by a capturing listener in the page, the point is rescaled by the ratio and the correction is
confirmed by another observed move before anything is pressed (a probe beyond the emulated viewport is dropped, so it is retried at half and a quarter of
the aimed point). The press is observed between `mousePressed` and `mouseReleased`, and a `mousedown` whose real target is outside an element the
hit-test named, or a press the page never reported, raises `ToolError` instead of returning `reason: null`; a disabled control, which Chrome sends no
`mousedown`, is exempt. The point dispatched is the first content quad's centre in the top-level viewport (as `Element.mouse_click` always used), so an
element inside an iframe is still clicked where it is, and a closed shadow root's host counts as the element. Once `mousePressed` has gone out nothing
falls back to the synthetic `el.click()`: a page that navigates on the press used to take a second, untrusted click. The probe adds no string-named
global to `window` (a `Symbol.for` handle, visible only to `getOwnPropertySymbols`, disposed at once on a failed arm and by the next arm otherwise).
The button is never left held: a press that times out, is cancelled or fails, a cancelled read and a release that fails each send a best-effort
bounded `mouseReleased`, and a cancellation stays a cancellation; that release (and the probe's disposal after a failed press) is shielded, so a second cancellation arriving while it runs cannot skip it, is waited out for at most two input budgets and is then re-raised. A release whose reply was lost may have been delivered, and the retry then gives the page a second `mouseup` (accepted: the alternative is a button left held, and the two cannot be told apart). A page whose own capture-phase `window` listener calls `stopPropagation()` hides
the `mousedown` from the probe, so a click that worked is reported "could not be verified" there. A disabled form control (itself `:disabled`, or inside a disabled `button`, `input`, `select`, `textarea`, `optgroup` or `option`, or disabled by an ancestor `<fieldset disabled>` outside its first `<legend>`) or one under
the point exempts the click from press verification; a plain `<div>` or `<span>` inside a disabled fieldset is NOT disabled (Chrome delivers its `mousedown`), so its press is still verified and `reason` stays `null`. With no scale the cost is one extra move. `type_text`, `paste_text` and
`select_option` send no pointer input and are unaffected. Mobile auto zoom-out (`visualViewport.scale` 0.8 from a 450 px layout), the page scale factor and
a differing `screenWidth` were measured and do NOT misplace input: only the override's `scale` does. `document.elementFromPoint` answers the shadow host for an element inside any shadow root, so
`hit_is_target` now treats the host as the element (an open-root element used to read `covered`). Not fixed: `execute_cdp_command` still sends whatever
coordinates it is given, a touch override's `Input.dispatchTouchEvent` is not used by any tool, and inside an iframe under a scale a probe can fall outside
the frame, in which case the click raises rather than missing (`audit/stage2/finding_F1017_click_under_device_metrics_scale.md`).

### An unanswered `Page.navigate` no longer starves the stale-tab recovery retry (F-1026, T-6363)

`navigate` caps the whole call at `timeout + 5` s, but when Chrome never answered the first `Page.navigate` the attempt waited the full
`timeout` (30 s), so F-824's one stale-tab recovery retry had ~5 s and was cancelled mid-send (`CDP operation timed out after 35s`, seen on
main CI in `test_list_tabs_after_close_tab`). `navigation_milestone.navigate` now gives up on a tab that shows NO sign of life:
no `Page.frameStartedLoading` within `ACCEPT_SECONDS` (10 s, and at most a third of the caller's `timeout`). The `TimeoutError` it raises is
the one the existing recovery already retries, so no second retry path exists. The bound is on silence, not on the reply, because Chrome
answers `Page.navigate` only when the response headers arrive (measured: a server that sleeps 12 s gets `frameStartedLoading` at +9 ms and the
reply at +12.04 s), so a slow server keeps the whole budget, pinned or not. Pins cover a silent stale tab (the retry gets a real budget) and a
slow server (one navigation, no retry).

### A CPU-starved launch is no longer reported as "out of process capacity" (F-1024)

F-811's spawn diagnostic counted every process whose name contains `chrom` against a fixed 120, so a launch whose Chrome DID start and was merely
late under CPU load (nodriver's connect deadline is fixed) was reported as a machine out of process capacity and sent the operator to reap browsers
that were not the problem. On the maintainer's box the count included 29 `stealth-chrome-devtools-mcp.exe` proxies beside 243 `chrome.exe`;
`chromedriver`, `ChromeSetup` and Electron helpers matched too. `spawn_exhaustion` now counts exact Chromium browser names only, and
`exhaustion_hint` takes a `LaunchEvidence` (the attempt's own Chrome was running, the launch failed on its DevTools deadline, and the machine CPU over
that launch): a started Chrome at >= 90% CPU gets a CPU-starved paragraph that says not to reap.

Review of PR 269 changed three things. (1) The starved verdict is made ONLY for a launch that missed its DevTools deadline (nodriver's
"Failed to connect to browser", or the launch stage's own budget); a failure after the launch (first page, post-launch setup, hooks) on a busy
machine keeps its own error, because the CPU reading explains nothing about it. (2) A process count AT the limit now wins: it keeps the
"out of process capacity" answer and the CPU reading is added to it ("the machine CPU also read N%"), instead of the CPU relabelling a real capacity
failure as "not capacity-limited". A machine at the 120-process cap is usually pegged too, so the earlier rule (a started Chrome on a hot CPU beat the
count) hid the one decisive fact behind a global reading a neighbour process can also cause; the test that pinned the opposite is rewritten to pin this.
(3) The CPU is no longer sampled with `psutil.cpu_percent(interval=0.2)`, a synchronous sleep on the backend's event loop inside the failure handler:
`spawn_leak.Attempt` records the machine CPU times when the attempt begins and the handler subtracts them, so the reading is the average over THIS launch
and nothing sleeps. `tests/test_spawn_exhaustion_hint.py` pins each branch, including a real `spawn_budget` stall and nodriver's own source.

### A backend the cold start spawned for a proxy that never came exits instead of idling forever (F-1023)

A proxy closed before the backend it spawned finished booting (51 s on a swapping machine) left that backend listening with no client and nothing to end
it (~139 MB, measured in an isolated HOME); the browser idle reaper reaps browsers and the liveness machinery judges backends someone is talking to. A
spawned backend now carries `--exit-if-unadopted`, and `session_hygiene.exit_if_unadopted` (the module that already owns "a client never came / is gone")
stops the process after 300 s when no request ever reached `/mcp` and it hosts no browser. A backend that was reached even once, or hosts a browser, is
never touched.

Which launches carry the flag: every backend `singleton._start_server_process` spawns, that is the proxy cold start, the `proxy_selfheal` heal (both through
`ensure_server_running`), and the operator `stealthy restart` verb (`restart_backend`), on every platform. A backend an operator starts by hand
(`serve --http`, or a Task Scheduler entry that runs it) does not get the flag and is never touched. `restart` carries it on purpose: it is the same spawn
sequence as the cold start (no second spawn path), it is run while clients exist, and a restarted backend nobody connects to inside five minutes is
re-spawned by the next proxy in seconds. It is safe for a spawn a live proxy waits on, because that proxy polls `initialize` for 120 s and the heal
backoff is at most 60 s, so it reaches the backend inside the 300 s grace. `tests/test_singleton_backend_logging.py` pins the restart path.

Review of PR 269 closed three races. The exit re-reads "was a request served" and "is a re-attach pass running" after the browser question's await and
immediately before stopping, so a proxy that connects while the backend is listing its browsers aborts the exit (a request counts from the moment it
ENTERS the handler, so one still in flight protects the backend too). A re-attach pass still running (`browser_reattach.in_progress()`, the pass lock) is
waited out first and checked again, because its browsers are not in `list_instances` until adopted. Any request to `/mcp` counts as a client, an
`initialize` probe included; that fails safe (the backend stays) and is the documented rule, while the `/_stealth/health` heartbeat does not count.
`tests/test_unadopted_backend_exit.py` pins the race, the in-flight request, the re-attach cases, the health route and the `__main__` stamp
(`_EXIT_IF_UNADOPTED = args.exit_if_unadopted`) by executing `server.py` as `__main__`; `tests/test_lifespan_reentrancy.py` pins the lifespan wiring. The
pinned launch-cmd shape in `tests/test_singleton_backend_logging.py` gains the flag deliberately.

### The stealthly.io liveness probe moved from a workflow to Uptimely (T-6150)

`.github/workflows/site-liveness.yml` (a 15-minute cron that curled stealthly.io and opened an issue on failure) is deleted.
Uptimely (project Devino Team) now watches the same seven URLs as Website monitors: stealthly.io (`231089a7-0132-4d9d-9c31-67ea08ea809a`),
/bot-detection (`5e4e8b91-7e81-4bb8-9e5f-2a3f85cd4652`), /sitemap.xml (`29d7d1be-d28a-4699-91ec-ea218f473606`),
www.stealthly.io (`ac763235-cd0c-4582-96cc-3b55ebd82210`), stealthy.now (`fd7ca022-8e5f-48a4-a5f8-fb52b74fffeb`),
www.stealthy.now (`0848d85b-8d92-441d-96af-6dea8e2f7b0b`) and http://stealthly.io (`d8cd4c48-48c2-4e0a-a8ea-9ea48e3d0ea4`).
Uptimely checks reachability, not the exact 301 and its Location, so the four redirect hosts are now watched for being up rather than for redirecting.

### The HTTP backend demands a per-user bearer token (F-1018)

F-1013 refused a web page's Host and Origin, but any other local process or OS user could still `initialize` a session and call any tool, including
`create_python_binding` (`exec` in the backend) and the cookie readers. The backend now keeps one random token per user in `~/.stealth-mcp/backend.token` and answers
`401` to every request, `/mcp/` and the health route alike, that does not carry `Authorization: Bearer <token>`; a foreign Host is still `421` and a foreign Origin `403` first.
The file is readable by the current OS user only: POSIX mode `0600`; on Windows a protected DACL with one ACE for the user's SID (measured with `icacls`; the default ACL
inherited Modify for other groups). One token per user, not per backend, so sibling backends and every client share it. A backend that cannot secure the file does not serve.
Every first-party client sends it through two seams (`backend_client.http_client` for the proxy's bridge and the CLI, `backend_probe` for the readiness poll, the identity gate, `doctor`/`status` and the
heartbeat), so nothing changes for a user. Upgrade: a new client against an old backend works (the extra header is ignored); an old proxy against a new backend gets 401 and, if its
idle backend was replaced, reconnects after its Claude Code session restarts. A raw `curl` must send the header. `--allowed-host NAME` (repeatable) is the new explicit opt-in for an extra Host name (T-5727),
and `RELEASE_CONTRACT.md`'s authentication row now says so. Not fixed: the token is a shared secret for a loopback socket, not a channel binding, and the same user's own processes can read it
(`audit/stage2/finding_F1018_backend_bearer_token.md`, DESIGN section 2.10).

### A background tab a tool is driving keeps its frames: it is held as captured while driven (F-1019)

T-5903: on 2.1.38/2.1.39 a tab left behind another tab read `visible` with normal timers (F-1011) but fired `requestAnimationFrame` about 3 times per 3 s against
about 185 in the foreground tab. Root cause, measured on Chrome 155: focus emulation changes what the PAGE believes, not the compositor of a hidden widget, and that
compositor makes no frames for a page that has something to paint. A page that changes nothing is not held back (a bare `rAF` counter measured 181 per 3 s in the same tab,
which is why F-1011's own measurement missed it); a page that writes the DOM every frame (an animation, a progress bar, anything waiting for a paint) got 2-4 frames per
2-3 s, headed and headless alike, also with the window minimized. The new `paint_hold` module sends `Page.startScreencast` with an `everyNthFrame` of 2**31-1 for a tab a
tool is acting on (from `tab_binding.tab_for_caller`, the one resolver every page tool uses): Chrome counts the tab as captured and keeps the compositor producing, yet no
frame is ever due, so nothing is encoded and no `Page.screencastFrame` event is sent. A driven painting background tab makes 100-120 frames per 2 s (foreground ~120). The hold
ends 10 s (`paint_hold.LINGER_SECONDS`) after the last call on the tab, and on `close_tab`; a tab that closed any other way (the page closing it, `close_instance`, a browser crash, backend shutdown) is released when its timer expires, at most one linger later (the expiry's stop to a dead tab fails and is logged at info, and `close_instance` does not call `forget` because `browser_manager.py` is at its LOC cap); one timer task per tab, cancelled on release, one start however many
concurrent calls.
It is NOT given to every tab because painting is the cost: held, 3 painting background tabs cost ~140% of a core against ~5% unheld, 10 tabs ~138% against ~10%, and a hold
is not confined to its tab (holding 1 of 4 painting tabs took it from 1 to 50 fps and the other three from 1 to ~20 fps each), so while a tab is driven the painting tabs of
its window run too. Other levers measured and not used: `Page.setWebLifecycleState`, re-toggling focus emulation, `enableBeginFrameControl=False` (no effect);
`Emulation.setDeviceMetricsOverride` (some frames, but it changes the viewport); `Page.bringToFront` and a tab in its own window (work, but steal the visible tab or open a
window); the Puppeteer backgrounding flags (no effect on this, and they stay stripped). New `tests/test_e2e_background_tab_frames.py` (real Chrome) and `tests/test_paint_hold.py`.
The linger is 10 s everywhere (the constant, the docstrings, this entry); the first commit's subject said 30 s, which was the design's first choice and was not shipped.
The served tool surface changes on purpose: `new_tab` and `switch_tab` gain one sentence telling a caller that, while a tool drives a background tab, Chrome repaints every painting background tab in that window for up to 10 s (that cost is real and caller-visible, and these are the two tools that put a session on a background tab), so `tests/goldens/tool_surface.json` is regenerated with `tools/dump_tool_surface.py --write` in this same change; only those two descriptions differ.
Tests that read what a tool sent to a tab ask for that command (`FakeTab.sent("Network.setCookie")`) instead of frame 0, because every page tool's tab is held first, as on a real tab.
Each hold command is bounded at 2 s (`paint_hold.SEND_BUDGET_S`): a hold runs ahead of every page tool, so a wedged renderer costs the call two seconds and a warning, never a hang.
Review fixes: a hold cancelled while its start is in flight (client cancel, an outer timeout) no longer leaves an entry without a timer, which kept the tab painting until it closed: the cancelled or timed-out start may still reach Chrome (the transport shields it), so its entry keeps the release timer, and that also means a wedged tab pays the 2 s once instead of on every call. A start Chrome refuses removes only its own entry (by identity), so it can no longer drop a newer re-hold's. A re-hold for a rediscovered target now sends a bounded `Page.stopScreencast` to the old session if its connection is still open, instead of assuming the screencast died with it. A caller's own `Page.startScreencast` through `execute_cdp_command` (the one place a caller's CDP command is dispatched, `paint_hold.note_command`) takes the tab over: the hold neither starts over it nor stops it 10 s later, until the caller sends `Page.stopScreencast`.
Review fix (macOS CI): `test_an_undriven_background_tab_stays_throttled_until_a_tool_acts` assumed Chrome throttles a background tab no tool touched, which is a platform fact: on the macOS runner (no display, `CVDisplayLinkCreateWithCGDisplay failed`) an untouched background tab counted 62 frames headless and 121 headed per 2 s, while the driven-tab test passed there. The test now measures that premise first. On Windows and Linux an unthrottled untouched tab FAILS (a product regression, not a platform fact); on macOS only, the node skips with the measured count, because without a throttle there is nothing for a hold to lift: a second macOS run measured the held tab at 17 frames per 2 s after the call against 62 untouched, the runner's rate rather than the hold's. The product claim (a tool-driven background tab paints) is the other two nodes', which run and pass on macOS. No product change. Review fix (Linux CI, Chrome 156): the first run on the runner image that moved to Chrome 156 painted 0 frames in EVERY headed tab of two nodes, the foreground control included, on the bare Xvfb cell (no window manager), while four earlier runs on Chrome 155 painted all six nodes and the headed popup node in the same job painted. Whether the display paints is now measured first: a foreground tab no tool touches is polled for up to 15 s, and only a headed Linux node whose display paints nothing skips, by name and with the count; where it paints, a held tab that does not still fails. The control's single 2 s sample became the same bounded poll the popup node uses. In the throttle node the probe now runs AFTER the undriven reading and stops its loop once measured: the first CI run that probed first, leaving the loop running, read the undriven tab at 120 frames headless on Linux, where every earlier run read it throttled (cause not isolated; the order that passed is restored).

## 2.1.39

### A popup the page opens is armed when it is created, not when a tool first switches to it (F-1012)

F-1011 keeps every tab the backend drives visible (`Emulation.setFocusEmulationEnabled`) while its window is minimized or another tab is in front,
but a tab the PAGE opens (`window.open`, `target=_blank`) was only reached through `switch_tab`, so until a caller moved onto it the popup was hidden:
no `requestAnimationFrame`, timers clamped to 1 Hz, and it also missed the headers, timezone override and network capture the spawn tab had.
`tab_open.arm_popups` now listens for `Target.targetCreated` on the browser connection, once per browser (a spawn and a re-attach), and for a page
target with an `openerId` calls the same `BrowserManager._arm_tracked_tab` that `new_tab` and `switch_tab` use. A tab the backend opened itself has no
opener and is armed by its caller, so nothing is armed twice; a later `switch_tab` re-arms harmlessly (network capture is keyed by target id). On a
real headed spawn, a popup in the background reads `visible`, 172 frames and 30 timer ticks in 3 s, against `hidden`, 1 frame and 4 ticks before.
Best effort: a popup that closes first, a refused command or an arming that takes over 5 s is logged, never raised. Measured on a real headed spawn for `window.open()` and `<a target=_blank rel=noopener>` (both carry an `openerId`), and a tab `open_tab` makes carries none. Each popup now costs a websocket and, with capture armed, `Network.enable` plus entries in `network_data`; nothing caps that. See `audit/stage2/finding_F1012_popups_armed_on_creation.md`.

### The HTTP backend refuses DNS-rebound and foreign-origin requests (F-1013)

The backend binds 127.0.0.1 and has no login, and its tools can `exec` in the backend process (`create_python_binding`) and read every
cookie. Binding loopback keeps other machines out and does nothing about a web page: a page whose domain is DNS-rebound to 127.0.0.1 is
same-origin with `/mcp` and could `initialize` and call any tool. fastmcp's Host/Origin guard is off by default
(`http_host_origin_protection=False`, fastmcp 3.4.8) and `backend_env` scrubs `FASTMCP_*`, so an operator could not enable it either.
`mcp.run(transport="http")` now passes `host_origin_guard(args.host)`: protection on, allowed Hosts are `127.0.0.1`, `localhost`, `::1` and the
`--host` the operator bound (a wildcard bind adds nothing). A foreign Host answers `421` and a foreign web Origin `403`, on `/mcp` and the health
route alike; a request with no Origin (the stdio proxy, `stealthy`, `doctor`, the liveness probes, a url-transport client) is unchanged, and every
first-party client already sends `Host: 127.0.0.1:<port>`. Not fixed: another local user or process can still connect (no auth; a per-user bearer
token is the follow-up), and a page served from a loopback origin passes fastmcp's same-origin allowance
(`audit/stage2/finding_F1013_http_backend_dns_rebinding.md`).

## 2.1.38

### Every tab the backend drives stays visible when its window is minimized or another tab is in front (F-1011)

A minimized window or a background tab is hidden to its page: `visibilityState` is "hidden", `requestAnimationFrame` stops and a 100 ms timer
clamps to 1 Hz (measured on Windows, Chrome 155, headed: 49 timer ticks in 5 s in the foreground, 5 ticks hidden). A tab the backend
drives is now told `Emulation.setFocusEmulationEnabled(true)`, from the one place that already arms a tab's per-target overrides
(`BrowserManager._apply_tab_overrides`): the spawn's first tab, every tab opened or switched to afterwards (`new_tab`, `switch_tab`, a replaced main tab) and the tab of a
re-attached browser. The page then reads `visible`, `hasFocus() == true` and keeps its timers (47 ticks in 5 s on a minimized window; on a real spawn,
171 frames and 30 ticks in 3 s in a background tab, against hidden, 0 frames, 4 ticks for a tab the backend did not arm). Best effort: a refusal is logged and
never fails a spawn or a tab. Not fixed: focus emulation does not change the renderer's OS priority, so a background tab's renderer stays at Idle priority on a
starved machine (only `--disable-renderer-backgrounding` would, and it stays stripped as an automation signature, F-1010); the active tab of a minimized window paints
about one frame per second; a popup opened by the page (`window.open`) is armed only once a tool moves onto it (`switch_tab`)
(`audit/stage2/finding_F1011_focus_emulation_keeps_background_tabs_visible.md`).

## 2.1.37

### A spawn can no longer attach to a sibling's browser through a stolen DevTools port (F-1009)

nodriver chose the DevTools port by binding and releasing a socket (`util.free_port()`) and only then launched Chrome on it.
A process that took the port in that gap, most often a sibling Chrome from a concurrent spawn, answered `/json/version` in
place of the Chrome we had launched, and the spawn registered the SIBLING's browser as its own, so a later `close_instance`
could kill it (on the shared `fleet`/`default` session, the logins). The delegated headed launch (F-810) picked its port
seconds before Chrome bound it. Both launches now go through `devtools_port.confirm_ours`: the connected browser is asked
which process it is (`SystemInfo.getProcessInfo`, read-only) and its `browser` pid must be the one we launched or below it.
A mismatch fails the spawn naming both pids, drops the connection without sending `Browser.close`, and registers nothing,
so `close_instance` has nothing to close and only our own pid is reaped. A browser that never answers the question is named
after 10 s, and one that cannot answer it at all (an Electron or CEF app on the port) is refused; a cancelled spawn still drops
the socket. The argv keeps the concrete port: `--remote-debugging-port=0` made the offline-stealth gate report
`navigator.webdriver == true` on all three OSes (cause not established), and Chrome writes no `DevToolsActivePort` for a
concrete port, so that file could not be the witness. Not fixed: nodriver's own `Browser.start` already sent read-only target
discovery to the foreign browser before the check, and a launcher that daemonizes, or a browser in a separate pid namespace (flatpak), is refused as foreign (`audit/stage2/finding_F1009_devtools_port_race.md`).

### A window Windows judges covered is no longer backgrounded (F-1010)

On Windows, Chrome asks the OS which of its windows another window covers (`CalculateNativeWinOcclusion`, on by
default) and treats a covered one as hidden: the page reports `visibilityState == "hidden"` and its renderer drops to
Idle priority, so pages ran 50-1000x slower and `navigate` timed out at 30 s. A headed window on a person's own desktop is
the one that gets covered. Every Windows spawn now launches with that feature turned off (`platform_utils.default_disabled_features`,
added by `merge_browser_args`), through the ONE `--disable-features` switch Chrome honors: `login_persistence.merge_disable_features`
folds it with nodriver's own names, the caller's and the DBSC ones, and the delegated headed launch carries it too.
It is a feature name, not the Puppeteer `--disable-renderer-backgrounding` / `--disable-backgrounding-occluded-windows`
switches, which stay stripped from caller args, so no automation switch joins the argv; nothing is named on Mac or Linux.
`STEALTH_MCP_NO_DISABLE_DBSC` used to return the args untouched, which now would have left two `--disable-features`
switches (Chrome keeps the last, dropping nodriver's site-isolation pair); it still adds no DBSC feature but folds
a switch already in the args. Not fixed: a second tab is still a background tab until `switch_tab` activates it, and
Mac/Linux were not measured (`audit/stage2/finding_F1010_covered_window_renderer_backgrounded.md`). No real-Chrome
measurement was run for this change.

### The fixture harness explains a page that was not wired when `navigate` returned (T-4709)

Test-only. The F-1006 evidence for "does `navigate(wait_until='load')` return before load?" was a fixture hit list that
could not tell "Chrome never asked for `app.js`" from "asked, then cancelled": a request whose handler raised a connection
error was dropped from the list. The hit list now records a request when its line is parsed and marks how it ended:
`[unfinished]` while it is being served (or if the handler died), `[reset]` when the client went away, plain when served.
The settle probe (`fixture_routes.FIXTURE_STATE_JS`) now also reads each `script` tag's src, the document's
`domContentLoadedEventEnd` / `loadEventEnd` (0 until its `load` ended) and the resource timing of everything it fetched
(status, size, start, duration), and both the "never settled" failure and the "navigate had already returned" warning name
the FIRST page state they saw, with probe and unanswered-probe counts, so the next occurrence says which of the three it was.
A census of the 16 CI runs since F-1006 shipped found no warning and no failure; no product change.

### The health probe no longer heals a browser that is only starved (F-1007)

`browser_health` probes a background `about:blank` target, and Chrome runs a renderer nothing is looking at at IDLE
priority. On a CPU-saturated host a healthy browser's `Runtime.evaluate` therefore timed out (measured: 60 s with 48
spinners), and two such rounds closed and relaunched a browser a person was signed in to. A failed probe is now put to
one more question before it counts, and is excused only when ALL of these hold: it was a `TimeoutError` (a browser that
answered with an error is unhealthy whatever the host is doing), the browser PROCESS, which runs at normal priority,
still answers a fresh connection's `Browser.getVersion`, and an IDLE-priority canary child, run for the whole probe
window (`start` waits up to `CANARY_READY_SECONDS`, 5 s, for it to announce itself, so the window covers the full probe;
no announcement, no reading; on POSIX it runs at Chromium's own background nice, 5), was starved (`scheduling_lag.idle_canary`: `IdleCanary.factor()` at or above `REPORT_FACTOR`, no machine-wide CPU
poll). The canary is the witness because the backend's own `asyncio` sleeps cannot see this: measured on 32 CPUs with 64
normal-priority spinners, a normal-priority sleep read 1.05x late while an IDLE-class counter ran at 4.3% of its
unloaded rate, so a self-measured loop lag stays under `REPORT_FACTOR` exactly when the renderer is starved. An excused
round is logged as "starved, not frozen", is not counted, and still starts the F-993 evidence capture. The excuse is
bounded (`scheduling_lag.ExcuseBudget`): after `STARVED_CEILING_SECONDS` (300 s, the F-967 ceiling) of consecutive
excuses the failures count again and an ERROR says so, so a freeze that happens to coincide with a busy host is healed
late and never skipped; a passing probe, a heal or a same-id relaunch restarts the clock. Anything else keeps the old
verdict (a canary that never started or could not be read is no evidence), so a dead process, an error the browser sent,
or F-963's freeze on an idle machine heals exactly as before. The `default`/`fleet` classifier, the profile-holder
witness and the relaunch options moved verbatim out of `browser_health.py`, which stood at exactly its 1000-line budget,
into `embedded/shared_session.py`.

### The freeze-capture loop test no longer flakes (T-4713)

`test_a_dump_that_outlives_its_budget_does_not_block_the_loop` counted loop ticks (`>= 5`), which flaked on loaded runners. It now takes a liveness witness inside the writer thread (the loop must have ticked while the dump ran), which still fails for a dump that blocks the loop but no longer depends on runner speed.

### CI runs the unit suite on Python 3.14 too (T-4804)

CI-only. F-1005 (2.1.36) gated an `__annotate__` fix to Python 3.14, but the gate ran 3.11-3.13 only, so its pin never executed on CI. `release-gate.yml` gains ONE `unit-tests` cell, `Linux-X64-py3.14` (same hermetic `-m "not integration"` selection), declared in `tools/release_evidence.py`'s `REQUIRED_CELLS` so the evidence aggregate requires it, and listed in `RELEASE_CONTRACT.md`. Linux and unit tests only: no Windows/macOS, coverage, integration or transport cell on 3.14.

### A profile reads as held while our own browser is still starting on it (F-1008)

`profile_hold` answers "is this profile in use" from the process table and Chrome's `SingletonLock`. Neither can see a
browser that is still starting: on Linux the launcher `exec`s the real binary under the same pid, and the pid reads an
empty argv meanwhile, and Chrome writes `SingletonLock` 0.1-0.6 s after that. F-998's review measured 4 FREE polls inside
one launch. For that window a second spawn, a seed copy or a storage trim could act on a profile a browser was starting
on, which is the master-profile-loss class. Our launcher now writes a launch marker, `stealth-launch.lock`, in the
profile for as long as it is starting a browser there, and `profile_hold` reads it as held. The marker holds
`<hostname>-<pid>` like Chrome's lock and is read by the same code. It is never copied into another profile, and it stops
counting once its backend has exited or once it is older than a launch may last (120 s). A launch that fails or is
cancelled keeps the profile held until the failed spawn has killed the Chrome it may have started, or for 15 s when
nothing can say whether one is running; before, the profile read free while that Chrome was still alive. A second
launch on the same profile re-dates the marker, so it is not dropped under that launch, and a marker that a Windows
reader has open is removed on a retry instead of being left behind. Three lock reads were also
fixed in the same direction: a `SingletonLock` that exists but cannot be read now reads as held (it used to read as no
lock), a lock owner that `/proc` hides under `hidepid=2` is asked of the kernel, and a lock pid too large for an `int`
reads as no pid, as Chromium reads it, instead of raising `OverflowError` out of the spawn. One cost: while `default` is
being launched, an unnamed spawn that would copy its live cookies is refused for those seconds, as it is for any
`default` held by a browser this backend does not drive.

### The docs say Python 3.14 is tested (T-4836)

Wording only. The `release-gate.yml` unit-tests comment, the generated `RELEASE_CONTRACT.md` sentence about where the unit lane runs, and `CONTRIBUTING.md` still said 3.11-3.13 after T-4804 added the Linux py3.14 cell; `pyproject.toml` gains the 3.14 classifier (`uv.lock` is unchanged).

### A clone's page no longer has its cross-origin POST aborted by the rotation guard (F-999)

The F-939 rotation guard stopped a clone from rotating Google cookies by sending `Fetch.enable` to every target. Fetch interception on a page also aborted that page's own CORS `POST` (`net::ERR_ABORTED` after its preflight) on a fraction of runs: 25 of 216 armed macOS runs against 0 of 216 with no guard, 29 of 366 against 0 of 366 pooled with Linux (Fisher p=2e-9), and the same 0 of 366 with the guard intact but `Fetch.enable` withheld. The guard now sends `Network.enable` and `Network.setBlockedURLs` per target with the same `*://host/path*` patterns, so both schemes and every path spelling are still blocked (`blockedReason: "inspector"`), and attach, auto-attach and resume are unchanged. A refused `Network.enable` or `Network.setBlockedURLs` is counted as an unguarded target exactly as a refused `Fetch.enable` was. Requests a page makes (fetch/XHR, redirect hops, a dedicated worker's requests) are blocked, which the CI e2e asserts on all three OSes; a frame's document navigation to a rotation URL is no longer failed (the old interception failed it), which the same e2e pins. A narrower, Document-only `Fetch.enable` was measured to bring the abort back (16 of 216 runs although it paused nothing), so the navigation gap is an accepted, documented residual: the POST that the `RotateCookiesPage` script makes is what the guard stops. The residual covers every document load of a pattern URL, not only an iframe's: popups, new tabs, top-level navigations and form-POST navigations to one are not failed either. Not established: whether a document load of RotateCookiesPage rotates the pair by itself. The guard also skips Chrome's `Network.*` event frames before parsing them, and is pinned for service and shared workers and for coexistence with the page's own network capture.

## 2.1.36

### The backend starts on Python 3.14 (F-1005)

On Python 3.14 the backend died while registering its tools: `KeyError: 'instance_id'` out of fastmcp's schema build, so
`--list-sections`, `serve` and every `spawn_browser` failed. PEP 649 made `functools.wraps` copy `__annotate__` instead of
`__annotations__`, and `tab_binding.scoped` (F-962) assigned `__annotations__` to add `tab_id`, which leaves `__annotate__`
None; the `with_correlation_id` layer every tool gets then came out with no annotations. `scoped` now also sets a real
`__annotate__` on 3.14. A newer pydantic, fastmcp or mcp does not change this (pydantic 2.14.1, fastmcp 4.1.1 and mcp 2.3.0
fail the same way). Python 3.11-3.13 are unchanged, and 3.14 is still not in the release gate matrix.

### The release-gate harness waits for the fixture app to be wired before it interacts (F-1006)

Test-only. `_settle_dom` and `navigate_and_settle` returned once `body` was queryable, but `app.js` (end of `<body>`) attaches the
listeners and `window.__actions` later, so on a slow Windows runner click/type/select were silently lost and the oracle read
`None` (`json.loads(None)` `TypeError`, PR #243 install-smoke). `app.js` now sets `window.__fixtureReady` after wiring, and both settle
helpers wait for a `complete` document with it set (`fixture_routes.wait_fixture_ready`, one definition, 15 s, a failed probe is
retried). A page that never wires fails naming the last page state it saw, including whether `app.js` was ever fetched.

### A backend started by Task Scheduler no longer starves every Chrome it launches (F-1004)

A backend started on the scheduler rung (F-867) inherits the task's I/O priority Low and memory priority 2, and every
Chrome it launches inherits them in turn. F-932's `NORMAL_PRIORITY_CLASS` only touches the CPU class. Measured on
2026-10-18 while a chkdsk scan held the disk: a fresh-profile Chrome at those levels answered `/json/version` after
111 s, against 0.54 s for the same launch at Normal. Every `spawn_browser` attempt, on the master profile and on
clones alike, missed the 30 s connect ceiling and failed with `Failed to connect to browser`. The backend now raises
its own I/O and memory priority to Normal in `app_lifespan`, before anything can launch or adopt a browser, and a
delegated headed Chrome is raised as soon as its pid is known, together with the child processes it has already
started (crashpad, the GPU process and the network service exist within 0.15 s and inherited the Low levels). The raise only ever goes up and never fails a
backend or a spawn.

### A launched Chrome that has not opened its first page yet is waited for, not killed (F-1003)

`spawn_browser` took its tab with `browser.main_tab` the instant the launch returned. nodriver reads the target list
exactly once, right after `/json/version` answers, and on a large real profile (275-871 MB, extensions,
restore-on-startup) Chrome answers that endpoint before it has created its first page target. `main_tab` then raised
`IndexError: list index out of range`, the attempt was torn down, F-860 killed a Chrome that was coming up fine and
`_SPAWN_ATTEMPTS` relaunched from cold: a live `spawn_browser` on a copy of a 275 MB profile reported two such retries
and succeeded on the third attempt. The same read could also hand back a non-page target (`background_page`,
`service_worker`) as the instance's tab when no page existed yet. `browser_connect.first_page` now re-reads the targets
until a page exists, for up to `CONNECT_PATIENCE_SECONDS` (a second wait after the endpoint wait, as its own
spawn phase sized by the post-launch budget), and ends at once if the launched Chrome has exited. The F-810 delegated launch gets the
same wait; the re-attach of an already-open Chrome (`browser_reattach`) is unchanged.

### `networkidle` no longer spends the whole navigation budget on its fixed sleep (F-1002)

`wait_until="networkidle"` is F-787's fixed 2 s sleep after commit, clipped to what is left of the caller's `timeout`. It was clipped to ALL of what was left, so the landing read that follows had no budget: a page that had already committed answered `Navigation to ... timed out after Nms (accepted, committed)` whenever the commit plus the sleep came within one landing read of `timeout` (a `timeout` of 2 s or less could never succeed). The sleep is now at most half of what is left, the rule the `ERR_ABORTED` grace already follows; with a `timeout` comfortably over 4 s it is still the full 2 s, so F-787 is unchanged (at exactly 4 s it is 1.99 s: half of what the commit left). This is also what made `test_networkidle_returns_before_the_transfer_completes` flake on the Windows integration cell (CI runs 38909588568 and 38979395414, the first failing the release gate: its 4 s deadline left it the sleep's 2 s as the only slack, and a Windows runner spends that on one slow operation. The pin now uses a 20 s deadline of its own (the route never completes, so a success inside any deadline is what shows `networkidle` did not wait for the body), and a hermetic node pins the clip with the same `(accepted, committed)` signature.

### The lost-port pin no longer requests a port the OS can hand out (F-1001)

`test_a_port_the_browser_did_not_take_is_flagged` requested port 65500 and asserted the fake browser's banner port
differed, but the fake binds an OS-assigned ephemeral port and Windows assigns from 49152-65535, so about 1 run in
16k got 65500 and failed `assert 65500 != 65500` (CI run 38994785816, Windows py3.12, which blocked the v2.1.35
publish). The pin now requests port 1, below every platform's ephemeral range; the probe only compares and
connects to the requested port, never binds it, so what the test asserts is unchanged.

### The `domcontentloaded` ordering pin no longer decides on the runner's clock (F-1000)

`test_domcontentloaded_comes_back_before_that_same_load` (F-881) asserted that `navigate(wait_until="domcontentloaded")` took under 1.5 s over a page whose `load` is held for 1.8 s, and failed a correct tool on slow Windows runners: 2.27 s on PR #232 (release/2.1.35, run 38987189254), 2.52 s on PR #238 (run 38979395414) and 2.20 s on fix/F997-deterministic-timing-pins (run 38937141979, no PR) (3 of 45 Windows integration jobs over the last 40 CI runs, 0 of 92 on Linux and macOS). The property is an ordering, so the node now holds the image that blocks `load` on the fixture's fault controller until the test releases it, and asserts that `navigate` returned while the page read `interactive` with its `load` listener unrun and the fixture still holding the image; releasing the image then lets the same page reach `load`. The only clock left is a 15 s hang guard, which a `domcontentloaded` that waited for `load` would hit. Test-only.

## 2.1.35

### `close_tab` reported a tab Chrome had already closed as a failure (F-996b)

`close_tab` sends the same `Target.closeTarget` as `close_instance`, and when Chrome had dropped the tab first it
logged the `No target with given id found [code: -32602]` answer as a WARNING and returned `False`: the lying
failure F-775b removed, for a tab that was in fact closed. It now asks `tab_close` the same question
`close_instance` does (F-996): that answer is logged at debug level and `close_tab` returns `True` and repoints the
active tab as after any close. Every other failure still warns and returns `False`.

### `close_instance` warned about a tab Chrome had already closed (F-996)

`close_instance` closes each tab over CDP before it closes the browser, and logged a WARNING
(`Failed to close tab for <instance>: No target with given id found [code: -32602]`) when Chrome had dropped
that tab first, which is the state the close wanted. The six-browser fleet test counts any such warning as an
unrepaired fault and failed on it in CI run 38919791742. A `ProtocolException` saying `No target with given id`
is now treated as closed and logged at debug level; every other failure in that loop still warns.

### Two timing pins no longer decide on the runner's clock (F-997)

`test_a_retry_selection_keeps_the_loop_turning` (F-967) asserted that the event loop's longest gap stayed under 0.2 s and failed on a loaded macOS cell at 0.28 s and 0.30 s on code that never blocked the loop; `test_a_healthy_spawn_is_not_cut_off` (F-969) ran a healthy spawn under 0.3 s phase budgets and failed on Windows py3.11 with "stalled in the post-launch setup stage" (its sibling failed the same way on release/2.1.34). The loop pins now block the stand-in for slow disk until the loop has turned three times and fail only if it cannot (a verdict a slow runner cannot change), and the spawn pins give every phase a test does not stall an ample 20 s budget, so only the phase under test can time out. Test-only; both still fail against the defects they guard (blocking work back on the loop; no bound, a wrong budget, a zero budget).

### `set_cookie` without a `url` read a cached page address, and the settings-page bound was too short for a loaded machine (F-995)

`release-gate / integration (macOS/ARM64)` went red on `main` and on pull requests from 2026-10-16 04:55Z: 5 of
the 8 runs on the macOS image that ships Chrome 155 (20261012.601, first seen 04:28Z) failed, while the runs
sampled on the earlier image (20260828.587, Chrome 152) all passed. Two independent causes, told apart by the
runner's core count.

`set_cookie` with neither `url` nor `domain` took the cookie's url from `tab.url`, nodriver's cached
`TargetInfo`, which is only as fresh as the last `Target.targetInfoChanged` event. Right after a `navigate` it
could still be `about:blank`, and Chrome refused the cookie: "URL must have scheme http or https [code: -32602]".
It now asks Chrome (`Target.getTargets`, through `tab_identity.refreshed`, the same read `get_active_tab` and
`list_instances` use), bounded by the usual CDP budget, and only when the caller gave neither `url` nor
`domain`. The failing nodes (runs 38882922648 and 38890560391, `tests/test_e2e_cookie_listener.py`) left their
browsers open, which turned one failure into three: the fleet node's `list_instances` timed out on those two
browsers, and the re-attach node found them in the pid record (their `create_time`, 10:59:21Z, is the cookie
nodes' own failure time). The cookie nodes' setup now closes its browser when it fails.

`login_persistence.PREF_TIMEOUT_SECONDS` was 8 s. On the 3-vCPU macOS cell, with three named spawns in flight at
once, one or two of them overran it in each of runs 38853069247, 38897999560 and 38898031227, so the spawn logged
"setting session.restore_on_startup took over 8.0s" and that named session's session cookies would not survive
its close; the same wave on the 5-vCPU cell finished in 7.7 s with no overrun, so the exchange is slow under
contention, not hung. The bound is now 20 s, and it is ONE deadline for the exchange and the close of its tab
together (the exchange gets 85 % of it, the close the rest; after a timed-out exchange the close is given exactly that held-back share rather than a figure read off the clock, which on Windows ticks in 15.6 ms steps and let a stuck pair overrun), so a stuck exchange followed by a stuck close costs
20 s and not 40 inside the 60 s post-launch phase it shares with the rotation guard, the version reconcile, the tab
overrides and window sizing; a test reads the timeouts handed to `wait_for` and holds the sum. No 3-vCPU timing of
the exchange exists behind the number, so the timeout warning now names the stage it stalled in (opening the tab,
loading `chrome://settings`, waiting for the bindings, reading, writing, re-reading), and the next overrun says
where.

### A frozen long-lived browser is now captured before the heal kills it (F-993)

The six hard freezes of `default` and `fleet` (2026-10-11..13: `/json` answering, `Runtime.evaluate` dead in
every tab, sometimes a force kill that did not end the process for seconds) are still unexplained, because
everything the sampler keeps (threads, handles, GDI, RSS) stayed flat across the onset and the heal destroyed
the process before anyone could look at it. At the FIRST failed probe of an incident, before anything is closed
or killed, `browser_health` now starts a capture as a task beside the loop (the first-miss WARNING says
`evidence@probe1(capturing)`; the round, and the two-minute spacing of the heal, are not delayed, and two
browsers frozen together are captured together). The record arrives on its own WARNING and on the `healing it`
ERROR line that reaches Sentry, labelled `evidence@probe1(...)` because it is about two minutes older than the
heal: the CPU-time delta of the browser and its renderers over 3 s (spinning or blocked), `psutil` status, thread
count and priority class, whether `Browser.getVersion` answers a FRESH connection within 5 s, and the timing of
each probe step (`createTarget=..ms attachToTarget=..ms`). Counts only; no URL, title or cookie. Just before the
heal the loop waits for it for at most 10 s, so it normally lands before the kill and never holds the heal longer.
On Windows it also writes a **minidump** of the browser process to `<log dir>/freeze-dumps/` through
`MiniDumpWriteDump` (`dbghelp.dll`, ctypes), so the UI thread's stack and the handles it waits on can be read in
WinDbg after the fact. The type is thread stacks + handle data + thread info + process thread data + unloaded
modules + memory info and **no heap** (1.4-1.6 MB measured on a fresh Chrome, against ~600 MB for the full-memory
dump `rundll32 comsvcs.dll, MiniDump` always writes, which Defender also blocks). It runs on its own thread under a
45 s budget so a stuck write cannot hold the health loop; two dumps asked together are written one behind the
other instead of the second being skipped; never below 2 GB free. The dump of an incident that **reaches the
heal** is renamed `...-healed.dmp` and kept ahead of benign ones: rotation evicts unhealed dumps first and keeps
2 healed plus 1 unhealed, and a browser that is slow but alive takes at most one unhealed dump per 30 minutes (a
dump it was refused is taken at the heal if the incident then heals). A pid is opened only after its start time
matches the registry record, so a reused pid is never dumped; a failure, a skip (`skipped: platform` off Windows)
or a late write is words in the record, never an exception. `STEALTH_MCP_LOG_DIR` relocates the dumps with the
logs, so it must not point at a synced or shared folder. Thresholds, order and the heal are unchanged.

A shared-session browser that **exited** (F-964) now has its exit code in the relaunch line
(`exited unexpectedly (...; exit_code=15)`), which separates an outside `TerminateProcess` (1, 15), a crash
(`0xC0000005`) and an initialisation failure (`0xC0000142`): nodriver's process object for a browser this
backend launched, and for one it re-attached after a restart (which `default` and `fleet` usually are, and which
has no process object) a Windows handle held since the first probe round, since Windows keeps an exit code only
while a handle is open. See the RUNBOOK section on F-963 for reading the record.

### A relaunch of `fleet` right after its browser was killed walked to `fleet-2` (F-998)

`spawn_browser(session="fleet")` is meant to come back on the same directory after the browser is closed or
killed, and never to walk to `<name>-2`. When the Chrome process was SIGKILLed and the spawn arrived before
the kernel and this backend had finished with it, the spawn answered `fleet-2`, seeded from the dead browser,
with `cookie_handoff_error: "the source browser is no longer driven by this backend"`: the session name was
substituted and the login lost. A killed browser is first tearing down (it has released its memory, so its
command line already reads empty, and its state is still running) and then a zombie until its parent collects
it, and `psutil.pid_exists` is True throughout. In that window the `SingletonLock` naming its pid read as a live
holder (`profile_lock._pid_alive`), while the backend's own view of the instance (asyncio's `returncode`) still
said alive. "Held, and we drive the holder" is the rule that walks and hands over the jar, so it walked, and the
hand-off then found nothing to read from. A pid in either state is now read as not running, by one witness
(`browser_cmdline.command_line_is_gone`) shared by `profile_lock._pid_alive` and `browser_cmdline._still_running`.
The relaunch lands on `fleet` itself, with the login on disk. Seen in 2 of the last 40 Linux transport CI runs
(`test_the_fleet_comes_back_after_every_way_of_losing_it`); reproduced on real Chromium under CPU contention,
and pinned hermetically with a real zombie (`tests/test_fleet_relaunch.py`).

The witness is deliberately narrow, because the opposite mistake is two browsers on one profile. An EMPTY
command line is not by itself a dead process: Chromium's and Chrome's launchers are `#!/bin/sh` scripts that
`exec` the real binary under the same pid, and across that `execve` a LIVE browser reads an empty argv, before
its lock exists (measured on real Chromium 155: 11 of 40 launches; a first version of this fix that trusted it
showed a live profile free in 2 of 11,194 polls, against 0 of 11,033 before). On Linux an empty argv now counts
as gone only when `/proc/<pid>/exe` is also `FileNotFoundError` (the link was readable on 81 of 81 live mid-exec
samples and unreadable on every sample of a dying browser); a zombie counts everywhere; anything else, including
`PermissionError` on the link, and any platform but Linux for the empty-argv half, stays held.

### The F-866 real-process test read its marker file before the child had written it (F-994)

`test_the_spawned_backend_has_no_redirector_no_job_and_no_console` polled until the child's marker file
existed and then unpacked its two lines at once, so a child that had created the file but not yet filled
it failed the test with `ValueError: not enough values to unpack (expected 2, got 0)` (one pre-push run on
2026-10-16; a retry passed). The child now writes `<marker>.tmp` and `os.replace()`s it into place, and the
test polls until the file holds both lines, treating a transient Windows `PermissionError` on the open as "not ready" too, and failing with what it last read on timeout. Test-only change.

### `AutomationControlled` in a combined `--enable-blink-features` list slipped past the stealth filter (F-992)

`filter_stealth_args` blocked `--enable-blink-features=automationcontrolled` by `startswith`, so a caller
passing `--enable-blink-features=Foo,AutomationControlled` got through untouched and Chrome then exposed
`navigator.webdriver = true`, while `=AutomationControlled,Foo` was dropped whole and took the caller's `Foo`
with it (as did `=AutomationControlledSomethingElse`, a different feature). The list is now matched by entry,
comma-separated and case-insensitively, as Chrome reads it (`;` is part of a name, so `Foo;AutomationControlled`
is one unknown feature and is left alone): `AutomationControlled` is removed, the other entries are kept
verbatim under the caller's own spelling of the switch (`--enable-blink-features=Foo`), and a list holding nothing else is dropped as before.
The warning says what was removed and what was kept. `--disable-blink-features=AutomationControlled` is
deliberately not stripped: it is the caller's explicit choice and makes `navigator.webdriver` false, though the
flag is itself detectable.

### CI artifact steps no longer depend on the floating `DevinoSolutions/artifact@v1` tag (F-971)

Every `DevinoSolutions/artifact/upload` and `download` step used the floating tag `v1`, which still pointed
at a commit with no retries and with dl.min.io as the only source for the `mc` binary. MinIO archived the
project and dl.min.io now answers `410 Gone` for good, so when the org mirror blipped on 2026-10-14 every
upload step in a gate run failed with "Could not download the MinIO client: HTTP 410", though the tests
themselves had passed. v1.2.1 retries with backoff and falls back to the GitHub release assets, checked
against a pinned sha256; the `v1` tag had not been moved to it (it was moved on 2026-10-14, after this change). All 22 refs are now pinned to the v1.2.1 commit
by full SHA like every other action here, and `test_every_third_party_action_is_pinned_to_a_full_sha` fails
on any third-party `uses:` that is not.

### The hang-timeout test measured the navigate deadline from the wrong moment (F-970)

`_assert_hang_times_out` in `tests/test_resilience.py` asserted that the tool waited at least its own
`NAV_TIMEOUT_MS` before giving up, but timed that wait from the moment the fixture server saw the request,
while the product's deadline runs from the call. On a loaded Windows runner Chrome sent the request late, the
tool correctly timed out 4 s after the call, and the test measured 1.84 s and failed (CI run 38589181013,
`test_load_wait_against_a_hang_times_out_with_the_pinned_message`). The lower bound is now measured from the
call. Test-only; no product change. No other node had this shape.

### The PyPI Homepage link points at https://stealthly.io

`[project.urls] Homepage` was the GitHub repository, the same URL as `Repository`, so PyPI never linked the
brand site and search engines had nothing tying the name Stealthly to its domain. Homepage is now
`https://stealthly.io`; `Repository` and `Issues` still point at GitHub. Packaging metadata only; no code change.

## 2.1.34

### A browser that stalled after launching hung `spawn_browser()` for as long as the caller would wait (F-969)

`spawn_browser()` awaited nodriver's `Browser.start` and then the post-launch setup with no bound. Both
end in a reply from a Chrome that is already running (target discovery, the window size, the dynamic-hook
setup), and nodriver gives a CDP transaction no deadline, so a Chrome that stalled at that point left the
tool call waiting indefinitely and the Chrome running beside it. On 2026-10-14 the v2.1.33 publish gate's
macOS cell sat in exactly that state until pytest-timeout ended it at 300 s: one node out of 277, the event
loop idle, every worker thread parked, one live child process. It is rare (the same node failed the same way on the 2.1.28 release gate on
2026-10-10, before F-967 existed, and passed its rerun) and not new: the unbounded awaits predate F-967.

Each of the three phases (`_launch_browser`, `_apply_post_launch`, `_setup_dynamic_hooks`) now has a named
budget, in the new `embedded/spawn_budget.py`: 120 s for the launch, 60 s for each post-launch phase, both
several times the slowest spawn measured in CI. Past it the phase is cancelled and a `ToolError` names the
stage and the budget ("Browser spawn stalled in the launch stage: no answer within 120 s"). That failure takes
the path every other spawn failure takes: the Chrome that was launched is killed by its own pid
(`spawn_leak`), a held `Browser` is stopped, its record and disposable clone go with
`kill_browser_process`, and the tool body's `_SPAWN_ATTEMPTS` loop retries on a fresh clone. There is no
second teardown. A healthy spawn costs what it always did.

On Python 3.11 the bound could be silently lost: `asyncio.wait_for` there swallows a cancellation that arrives in
the same loop iteration its inner work completes (gh-86296, fixed in 3.12), the post-launch phase is full of
`wait_for`s, and the first version of the bound delivered its expiry as exactly one `cancel()` through
`asyncio.timeout`. A swallowed one left the phase running past its budget with nothing left to fire, so the next stalled
exchange hung unbounded (the Windows py3.11 cell of the 2.1.34 gate caught it). The phase now runs as a child task the
caller waits on with `asyncio.wait`, is re-cancelled every 2 s until it ends (at most five times), and the `ToolError`
is raised whatever it did; a cancelled caller cancels the child the same way.

For the integration suite, the `instance` fixture and `_assert_fresh_spawn_works` in
`tests/test_resilience.py` go through `e2e_helpers.bounded_spawn` (240 s, under the gate's 300 s): on overrun
it prints every pending asyncio task and the await it is parked on, so a recurrence names its cause.

## 2.1.33

### A burst of concurrent `spawn_browser()` calls froze the shared backend for ~106 s, and a proxy then killed it while it owned every chat's browser (F-967)

On 2026-10-14 (2.1.32) about ten chats called `spawn_browser()` with no session at once. Each one
copies the ~100 MB / 666-file seed, and `clone_storage.resolve_profile_selection` did that copy,
the seed freshen and a process-table walk (one `cmdline()` read per `chrome.exe`, 80-200 of them)
directly on the event loop, so the copies ran one after another and the backend answered nothing
for 106 s: no tool call, no probe, no heartbeat. Every proxy's watchdog condemned it, and a proxy's
heal then terminated it (a TerminateProcess leaves no shutdown line) while it owned the shared
browser, the fleet browser and about a dozen clones. The replacement was killed the same way a
minute later, and the third backend re-attached what it could and reaped the rest.

Two fixes, because it was two defects.

* **The event loop is never held by a spawn.** The blocking work of profile selection (the clone
  copy, the seed freshen, the named-session copy, the `default` open's refresh, every hold walk, and
  the same in a retry's fallback selection) runs on worker threads through the new
  `embedded/profile_offload.py`, at most three at a time. A cancelled or failed selection waits its
  worker out (a thread cannot be interrupted) and only then removes what the worker built and
  releases what it reserved, so cancellation can no longer leave a complete, marked clone that
  nothing owns and that the sweep protection shields for the life of the process. The clone
  directory is still protected before it is copied, and choosing it and protecting it are one step
  under a lock now that the choice runs on a thread. `directory_gate`, whose holds are per-context,
  stays on the loop. The protected-clone registry moved to `embedded/clone_protection.py` and the
  roots-based seed name to `embedded/client_roots.py` (verbatim; `clone_storage.py` stood at exactly
  1000 of its 1000 lines and now has headroom); the old names are re-bound in `clone_storage`.
* **A proxy no longer kills a backend that is starved but alive and owns browsers.** The kill site
  (`singleton._clear_stale_backend`) now spares an identity-matching backend of ours that owns a
  live browser while its loop heartbeat is no more than 300 s old (`backend_eviction.protected`'s
  new `silence` witness, from `backend_liveness.silence`). Past 300 s it is a wedge and is
  evicted as before; a backend that owns no browser is evicted as before; the operator verbs
  (`stop`, `restart`) and the port-bind site are unchanged. `backend_eviction.terminate` and
  `clear_stale` now log the pid, the port and the reason, which is what this incident could not
  show.

Not moved, and named in `audit/stage2/finding_F967_clone_copy_blocks_event_loop.md`: the saved-tab
removal on a named session, the manager-lock discard in `list_instances`, the failed-spawn teardown
and the cookie translation in the hand-off.

## 2.1.32

### An unnamed `spawn_browser()` never opens the shared `default` browser, and `close_instance` will not close it unnamed (F-966)

A chat (SafeMeet, backend 2.1.27) called `spawn_browser()` with no session twice; both answers
were `profile_role: "default"` on `<root>/master`, the shared browser every other chat's copies
are seeded from. It then called `close_instance` on them, which closed the shared browser, and
every later copy lost its live seed. An unnamed spawn now ALWAYS gets a disposable copy and never
opens `default`: from the seed when master is free (or from master at rest when there is no
snapshot yet), with the live jar handed over when a browser this backend drives holds master, as
before. Only `session="default"` (or master's own path) opens `default`. On a brand-new install
(no seed, no master) the answer is a fresh empty profile with a `seed_warning` that names
`spawn_browser(session="default")` as the way to sign in once; master is neither created nor
opened. The F-931 rule that handed an unnamed spawn a re-attached `default` browser is gone with
it.

`close_instance` takes `session`. For a `default` or `fleet` instance it raises unless `session`
is exactly that name, says other chats depend on it, gives the exact call, and leaves the browser
alone; every other instance closes as before and `session` is ignored. The classifier is the one
the heal and relaunch paths use, so it also covers a re-attached browser, and the in-process heal
passes the session name (it still reopens `default` explicitly). `stealthy close --session NAME`
passes it through. The tool count stays 97; the `tool_surface.json` golden is updated.

## 2.1.31

### `navigate(referrer=...)` no longer blocks the page and every navigation after it (F-965)

A `navigate` with a `referrer` to a site other than the referrer's own failed with
`net::ERR_BLOCKED_BY_CLIENT` (the postify chat on 2026-10-12 could not open
`app.usepostify.com/signup`; the uprank chat on 2026-10-01 could not even open `example.com`), and
the tab then refused every later `navigate` too, with or without a referrer. The referrer was
applied as a `Referer` extra header: Chrome cancels a request whose full-URL `Referer` its referrer
policy would not send to that target, and the header stayed on the tab afterwards. It also replaced
the whole extra-header set, so headers installed with `spawn_browser(extra_headers=...)` or
`modify_headers` were silently dropped. The referrer is now sent as `Page.navigate`'s own
`referrer`, exactly as given and for that one navigation only: the page's `document.referrer` is
what the caller passed, a later navigation carries none, and the tab's extra headers are untouched.

## 2.1.30

### The default and fleet browsers are relaunched when they exit, and Chrome keeps its own log (F-964)

On 2026-10-11 the shared `default` browser, the `fleet` browser and one disposable copy, all driven
by one backend, exited within seconds of each other. The backend log said only "Removed stale
browser instance ...: browser process is not running", and nothing started them again until
someone asked, five minutes later. The backend now notices a browser it drove that died on its own
(not one closed with `close_instance`, by the idle timeout or at shutdown) and, for the `default`
and `fleet` sessions only, starts it again on the same profile with the same `instance_id`,
headless setting and window size, within the two-minute check round. Any other named session and
every disposable copy is left alone. It does not relaunch when a live browser already holds the
profile (the next `spawn_browser(session=...)` adopts that one), when the same instance was healed
or relaunched in the last 15 minutes (a crash loop is an error line, not a retry loop) or while the
backend is stopping. A failed relaunch is an error line and the end of it. The warning line carries
counts only (uptime, Chromium process count, free RAM) and the path of the browser's log. A
headed `default` or `fleet` window that you close by hand comes back at the next round: the backend
cannot tell that from a crash.

A browser on a saved profile (a named session, or `default`) is now started with Chrome's own log:
`--enable-logging --log-level=1 --log-file=<log dir>/chrome-<session>-<instance id>-<UTC time>.log`,
one file per launch, newest 20 kept per session. Its path is `spawn_diagnostics["chrome_log"]` and
is named in the relaunch and heal log lines. Crash dumps (breakpad) stay off. Disposable copies get
no log. Pages cannot see the flags (measured: same navigator and user agent), and Chrome does write the
file. The log can contain what Chrome logs at warning level and above, which includes the page
URLs it mentions in console messages; it stays on this machine and only its path is ever logged.

## 2.1.29

### A frozen named-session browser is detected and relaunched, and a closed tab no longer fails a spawn (F-963)

Two long-lived named-session browsers (the shared `default` one and `fleet`) froze after about
26 hours: Chrome still answered its web endpoints, but no page in it ever ran any script, and
closing it did not end it. Callers saw every tool hang, and new sessions copied from it got no
live cookies. The backend now checks every browser on a saved profile (a named session or the
shared `default` one; disposable copies are skipped) every two minutes, over a fresh connection of
its own: it opens a blank background tab, runs `1+1` in it and closes it. A browser that fails
that twice in a row is closed through the normal close path and started again on the same
profile, with the same `instance_id`, headless setting and window size, so callers and saved ids
keep working. The old tabs are gone: the first chat to use a page tool afterwards gets the new
browser's tab, and the others open their own with `new_tab`. A spawn that names the same session
while this happens waits for the relaunch and is handed that browser. A browser is healed at most once every 15 minutes, and if the relaunch fails the session
is left closed, so the next `spawn_browser(session="<name>")` starts it, as after any close.

The first failed check writes a warning, and the heal writes an error, both with counts only (how
long the browser has been up, how many pages and other targets it has, its processes by kind and
their memory, how many Chromium processes the machine has, and free memory; never a URL, title or
cookie), so the next freeze is explained as well as cured. If the browser answers a fresh
connection but this backend's own connection to it does not, that is logged as "backend
connection wedged" and nothing is relaunched.

Separately, `spawn_browser(session="fleet")` on a session that was already running could fail
with "Failed to setup network interception: server rejected WebSocket connection: HTTP 500".
When a chat had closed the tab the backend was tracking for that browser, Chrome refused the
connection to the vanished tab. The spawn now checks that the tab still exists and, if not,
opens a fresh blank one for itself; it never closes a tab that belongs to another chat.

## 2.1.28

### Each chat's page tools stay in that chat's own tab (F-962)

Several chats can share one browser, such as the signed-in `fleet` session, each working in its
own tab. Until now every page tool (`execute_script`, `click_element`, `type_text`, `navigate`,
`get_page_content`, `take_screenshot` and the rest) acted on one tab per browser: whichever tab
the browser had last switched to, by any chat. When another chat switched tabs, your next read
landed on its page. Two chats read another chat's GCP console and MinIO login pages this way, and
a click or a keystroke would have landed there too.

Now each chat has its own tab, and its page tools act on that tab:

* `spawn_browser` answers with a `tab_id`. A chat that gets a browser another chat is already
  using (`already_running: true`) gets a fresh tab of its own, not the other chat's tab.
* `new_tab` and `switch_tab` make the tab they open or pick that chat's tab. Another chat
  switching tabs no longer moves yours.
* Every page tool takes an optional `tab_id` to act on a particular tab for one call.
* A chat whose tab was closed is told so and asked to open a new one; it is never quietly moved
  into another chat's tab. A chat with no tab of its own in a shared browser is refused rather
  than pointed at someone else's; it calls `new_tab`, or names a tab from `list_tabs` with
  `tab_id` (for example to check on a browser whose chat has exited).
* `get_active_tab` reports the calling chat's tab.

A chat is told apart from the others by its MCP proxy, so this needs the proxy from this release:
chats still running an older proxy are told apart by their MCP session instead, which a backend
replacement changes. Restart them after upgrading.

### The backend no longer fills up with thousands of throwaway sessions (F-960)

With about 38 chats open, the shared backend listed roughly 5,600 sessions, cleaned out about 560
of them every 30 seconds, and had around 2,200 TCP connections sitting in `TIME_WAIT`. None of
them were real work. Every chat's proxy checks every 2 seconds that the backend is still alive,
and that check opened a brand new connection and a brand new session on the backend each time,
then deleted the session. The delete only marked the session finished; it stayed listed for five
minutes until the cleanup removed it.

Now the check does not create a session at all. The backend has a small health address that
answers "yes" only while its session machinery is really running, and each proxy asks it over one
connection that stays open, so the 2-second check costs one tiny request and nothing is left
behind. A backend that is stuck or still starting still fails the check, exactly as before. A new
proxy talking to an older backend (which has no health address) falls back to the old check, so
mixed versions keep working. Opening a chat and deciding whether to reuse a backend still use the
full check, since those happen rarely.

Proxies that are already running keep using the old check until their chat reconnects. For them
the backend now removes a session from its list the moment the proxy deletes it, instead of five
minutes later, so their checks stop piling up too. A deleted session still answers "not found".

### The shared `fleet` browser comes back after anyone closes it, and two chats asking at once get one browser (F-961)

Several chats share the signed-in `fleet` browser, each working in its own tab. When one chat
closed it by mistake (`close_instance`), or someone closed its window, or Chrome crashed, the
others had to work out what to do. Now the next `spawn_browser(session="fleet")` from any chat
simply starts it again from its saved profile: same folder, the logins still in it, no
`fleet-2`, no copy, and no `already_running` for a browser that is gone. Chrome's leftover lock
files from a killed browser do not stop it. An advisory lock someone held on `fleet` when it
closed does not stop it either, and stays theirs afterwards.

Two things were actually broken. If two chats asked for a just-closed `fleet` at the same
moment, each saw "nothing is running" and each started a browser, so one signed-in profile was
driven by two browsers that then fought over it. A spawn that names a session now waits for any
other spawn of the same session to finish launching, and then gets that browser back
(`already_running: true`) instead of starting a second one. Spawns of different sessions never
wait on each other. And a chat that still held the old `instance_id` was only told "Instance not
found"; for a named session it is now also told that the browser is gone but the session and its
login are saved, and to call `spawn_browser(session="<name>")` to get it back (or to be handed
the one another chat already started). Disposable copies and the shared profile get the plain
message as before.

## 2.1.27

### A chat whose backend was replaced keeps working instead of answering "Session terminated" (F-959)

When the backend behind a chat died or was replaced, the chat's proxy reconnected
("backend healed") and the next calls worked. But about five minutes later, once the chat had
been quiet for a while, every stealth call answered "Session terminated", and only reconnecting
the MCP server in that chat fixed it. The reconnect sent the backend the chat's opening
`initialize` and skipped the message that follows it. Without that message the new connection
never opened the stream that marks a session as alive, so the backend's cleanup of abandoned
sessions removed it after five quiet minutes. Nothing then opened a new one.

Now the reconnect sends both messages, so a healed session is a whole one. As a second line of
defence, whenever the backend answers a call with "unknown session" (HTTP 404), for any reason,
the proxy opens a fresh session on the same backend and sends that call once more. A 404 means
the backend never ran the call, so resending it is safe; if the fresh session refuses it too,
the error reaches the chat as before. A chat already showing "Session terminated" is running an
older proxy and needs one reconnect (`/mcp`, then reconnect stealth-chrome-devtools-mcp) after
upgrading.

### Agents waiting for a shared session now take turns in the order they asked (F-956)

Waiting on `acquire_session_lock` used to be a free-for-all: every waiter checked back every
quarter second and whoever happened to check first after a release got the session. Now each
session has a queue. A waiter joins the back of it, and when the holder releases (or the lease
simply runs out) the agent at the front gets the session, right away, in the order agents asked.
Nobody can cut in: a call that does not wait (`wait_seconds=0`) is refused while others are
queued, even if the lock has just become free, and the refusal names the holder, when the lease
expires, and how many are waiting ahead of you. An agent that gives up, runs out of wait time,
or disconnects leaves the queue and the next one moves up, so a dead caller cannot block the
line. The holder renewing its own lease still works at once, and one owner label can wait in a
queue only once (a second try says it is already waiting, and at which position).

`get_session_lock_status` now also lists who is waiting (`queue_length`, and `waiting` with each
owner, position and seconds waited, in order), and takes an optional `owner` so it can answer
`your_position`: 0 if you hold the lock, 1 or more for your place in the line, null if neither.
The same fields appear in the `session_lock` block `spawn_browser` returns for a session that is
already running. The wait cap stays at 60 seconds.

### A closed tab no longer logs a false "not guarded" warning (F-957)

The Google cookie-rotation guard warned `Chrome refused Fetch.enable on a target; it is
not guarded` when a tab closed in the instant between opening and being guarded. That
tab no longer exists, so nothing was unguarded, but the warning looked like a hole and
failed tests that forbid warnings. It is now silent for a closed tab. A target that is
still open and refused is still reported.

### Reopening a named session no longer says it was just created (F-958)

Asking for a session that is already open (for example a second Claude session asking for
`fleet`) correctly hands back the running browser, but the answer still carried "Named session
created — it is NOT auto-cleaned ...", although nothing was created. That warning now says "Named
session reused, not created" when the session already existed or its running browser is handed
back, and keeps the original wording only for a session this call actually made. A new release
test starts one backend, signs in to `fleet` from one Claude session, and checks that a second,
independent session gets the same browser, the same directory and the same login.

## 2.1.26

### A shared signed-in browser that survives restarts, plus a lock for taking turns (F-952)

Several agents can now work from one signed-in browser. Name it `fleet`:
`spawn_browser(session="fleet")` creates it, or `spawn_browser(session="fleet",
seed_from="<a running session>")` turns a browser you are already logged in to into it
(the name of a walked copy such as `upup-b9be57135713-84488-27` works too; its live
cookies are carried over when this backend drives it).

`fleet` is a normal named session, so closing it keeps the profile and a backend restart
re-attaches the same browser under the same `instance_id`. What is new: it is restored
before every other browser, and if re-attaching it fails the browser is left running and
recorded rather than killed (every other profile still takes the old remedy). Asking for
`fleet` while it is open now returns that browser with `already_running: true` and the
current lock status, instead of reading like an ordinary spawn. When that running (or
re-attached) browser's headless state is not the one asked for, the answer carries
`headless_mismatch` with both values and the remedy; `headless=False` is the default, so a
bare call is told too instead of silently receiving an invisible browser. A seed whose live
cookie hand-off did not complete (`seeded_via: "copy"`) now also puts `seed_warning` at the top
level of the answer, not only inside `spawn_diagnostics`.
A cookie hand-off Chrome only partly accepted (`cookies_rejected > 0`) gets its own, distinct
`seed_warning` naming the refused count (never a name or value). A retry clone after a failed
first spawn now honours `STEALTH_MCP_SEED_SESSION` instead of quietly copying the snapshot.

Three new tools take turns on a session: `acquire_session_lock(owner, session="fleet",
lease_seconds=300, wait_seconds=0)`, `release_session_lock(owner, session="fleet")` and
`get_session_lock_status(session="fleet")`. The lock is advisory: tool calls carry no
caller identity, so it cannot block anyone, but a refused acquire names the holder and when
the lease expires, leases expire on their own, and only the holder can release. Leases are
in memory, so a backend restart clears them. The tool count is now 97.

Lock keys are one per directory (`Fleet` and `fleet` share a lock), `wait_seconds` is
capped at 60 (waiters are not served in order), owner and session-name lengths are bounded,
and expired leases are swept on acquire. A new named session seeded from a live browser keeps
the Google rotation guard (F-939). If the seed session is unusable, an unnamed clone falls back
to the snapshot with a `seed_warning`; an explicit `seed_from` or a new named session is
refused by name, and a retry never replaces the original spawn error.

New opt-in setting `STEALTH_MCP_SEED_SESSION=fleet` copies every new clone and new named
session from `fleet` (with its live cookies) instead of `master-snapshot`. Off by default.

## 2.1.25

### Logins made in the shared browser no longer get lost in a throwaway copy (F-950)

What happened: after a restart, the backend re-attaches to the shared `default` browser
you are logged in to. A request that named that session (`session="default"`) was then
refused by the rule that stops two backends driving one Chrome, because that rule read
the backend itself as "another backend". The request got a throwaway copy of the
session instead of the browser that was already open, you logged in there, and the
copy was deleted when it closed, taking those logins with it. The shared browser itself
never had them, which a cookie-by-cookie comparison of its jar confirmed.

The check now asks whose the live owner is: this process is not a second backend, so a
request for the shared session gets the open browser. A genuinely different live
backend is still refused. A re-attached shared browser is also reported as the
`default` session, so closing it refreshes the seed that new sessions are copied from
(it used to be reported as `explicit` and skipped the refresh).

Separately, a copy made from a running browser lost the whole cookie jar if Chrome
refused any single cookie in it (`Storage.setCookies` accepts all of them or none). The
spawn answer did say so (`seeded_via: "copy"` plus `cookie_handoff_error`), but nothing
else did, so a caller reading only the session it got back would not notice. One refused
cookie now costs only that cookie: the rest are carried, and the answer reports
`cookies_rejected` as a count (never names or values). Only Chrome's own refusal is
treated this way; a timeout or a closed connection still fails the hand-off as before.

### The stdio proxy no longer crashes at startup on an import race (F-949)

Intermittently a session failed to start: Claude Code reported CONNECTION_CLOSED, and
the proxy's log ended in `KeyError: 'mcp.server'` (or, on other runs, a
`_DeadlockError` on `mcp.server.lowlevel`) while importing `mcp.server.stdio`. One
launch worked and the next died. The proxy starts its error reporting on a background
thread so it does not delay the handshake. That thread's Sentry setup auto-enabled
Sentry's integrations, and the MCP one imports `mcp` and `fastmcp`, the same packages
the proxy's main thread was importing at that moment. Two threads importing one
package is not safe. The proxy serves no MCP server, so its Sentry setup now asks for
no auto-enabled integrations, which also makes it cheaper. The backend and the ops
CLI are unchanged.

### Security — fastmcp 3 clears the last three advisories (F-946)

`pip-audit` over the locked set now finds no known vulnerabilities. The three that
2.1.24 still carried are gone: two in `fastmcp` that were fixed only in 3.x, and one in
`diskcache`, which no longer installs.

* **Pins:** `fastmcp` 2.14.7 → 3.4.8, plus `fastmcp-slim` 3.4.8, which is where
  the `fastmcp` module now ships. `mcp`, `starlette`, `anyio`, `pydantic` and
  `uvicorn` are unchanged. The lock drops `diskcache`, `pydocket`, `redis`, `typer`
  and 14 other packages that fastmcp 2 pulled in, and adds `aiofile`, `caio` and
  `griffelib`.
* **What changes in `tools/list`:** two things, and nothing else in that answer moves.
  * Each tool's input schema now says `"additionalProperties": false`. An unknown
    argument was already refused on every call; the schema now says so.
  * fastmcp's own metadata key on each tool and resource template is renamed from
    `_meta._fastmcp` to `_meta.fastmcp`.

  The answer grows from 89,263 to 91,895 bytes (+2.9%). Tool descriptions are
  unchanged word for word, and so are names, types, defaults, required parameters
  and output schemas. Left alone, fastmcp 3 would have cut every description down
  to its first paragraph and also copied each `Args:` line into its parameter's
  schema, so every client would load that text twice (+28%). The full docstring is
  still the description, and only the description.
* **What changes in `tools/call`:** two things, measured on a live backend.
  * A successful result of each of the 31 tools whose output fastmcp wraps in
    `{"result": …}` now also carries `"_meta": {"fastmcp": {"wrap_result": true}}`.
    2.14.7 sent no `_meta` there.
  * An unknown tool's error now quotes the name: `Unknown tool: 'no_such_tool'`,
    where it read `Unknown tool: no_such_tool`.

  Nothing in `src/` or the stdio proxy reads either, so no caller is affected.
* **Unchanged:** errors from a failing tool read as before on the wire (`Error calling tool '<name>':
  …`). A caller's mistyped argument is answered and not reported, a crash in a tool
  is still reported, and MCP is still served at `/mcp/`. There are still 94 tools.
* **Idle MCP sessions are still cleaned up.** fastmcp 3 builds a different session
  manager class, so the backend's sweep for sessions a client abandoned (F-862)
  would have silently stopped running. It now extends fastmcp 3's class.
* **A caller's arguments stay out of the logs.** fastmcp 3 adds a WARNING that
  quotes a bad call's arguments in full. Left alone, it would reach the backend's
  boot log and Sentry breadcrumbs. It is held back, so the logs say exactly what
  they did under 2.14.

## 2.1.24

### A call cut off by a broken connection no longer says the backend died (F-944)

When the proxy's connection to the backend ends, every call still in flight is
answered with an error at once, before the proxy has checked whether the backend
survived. That error always said "the backend on port N died", including when the
backend was alive and only the connection had broken. It now says which: "the
backend on port N stopped answering and was condemned" when the watchdog concluded
it, otherwise "the connection to the backend on port N broke". The call is still
not retried, and the error code is unchanged.

A failing end-to-end test that runs its own isolated backend now prints that
backend's and its proxies' logs in the failure report. Before, they were deleted
with the test's workspace, so a CI failure like this one could not be explained.

## 2.1.23

### Security — the pinned dependencies no longer carry 63 known advisories (F-943)

`pip-audit` over the locked dependency set found 63 published advisories in 12
packages, among them `fastmcp`, `mcp`, `starlette`, `anyio`, `pillow`,
`python-dotenv`, `cryptography`, `pyjwt` and `urllib3`. The package pins its MCP
stack EXACTLY, so every install got those versions and no resolver could lift them.
GitHub showed no alerts only because its dependency graph does not parse this
repository's manifests.

* **Bumped pins:** `fastmcp` 2.11.2 → 2.14.7, `mcp` 1.27.1 → 1.28.1, `starlette`
  1.0.0 → 1.3.1, `anyio` 4.13.0 → 4.14.2, `pillow` 11.3.0 → 12.3.0, `python-dotenv`
  1.1.1 → 1.2.4, `pydantic` 2.11.7 → 2.12.5 (which `mcp` 1.28.1 needs). The lock was
  regenerated, so `cryptography`, `joserfc`, `pyjwt`, `python-multipart` and
  `urllib3` moved to fixed releases too.
* **What is left, 3 advisories, none reachable here:** two in `fastmcp` that are
  fixed only in 3.x (command injection through `fastmcp install` on Windows, and a
  consent check in its GitHub OAuth proxy), and one in `diskcache`, which has no
  fixed release and is loaded only by fastmcp's OAuth token store. This package
  never runs `fastmcp install` and configures no auth provider. Moving to fastmcp
  3.x clears them and is the follow-up.
* **A crash in a tool is still reported.** fastmcp 2.14 stopped logging a pydantic
  `ValidationError` raised inside a tool, so a bad `STEALTH_MCP_*` setting, which
  fails every spawn, would have reached neither the log file nor Sentry. The tool
  wrapper now reports it the way fastmcp 2.11 did. A caller's mistyped argument is
  still answered to the caller and not reported.
* **The backend still serves MCP at `/mcp/`.** fastmcp 2.14 moved its default
  path from `/mcp/` to `/mcp` and redirects the old spelling. The proxy's readiness
  probe does not follow redirects, so on the bumped stack every proxy timed out
  ("backend did not become ready within 120s") against a backend that was up. The
  path is now set explicitly in one place and used by both ends, so a proxy and a
  backend from either side of the bump still agree.
* fastmcp's loggers are now named `fastmcp.*` rather than `FastMCP.fastmcp.*`; the
  Sentry noise filter follows.
* Tool errors read exactly as before on the wire: `Error calling tool '<name>': …`.
  The one visible change in `tools/list` is that the parameter schemas no longer
  carry a `title` (the parameter name in title case, which fastmcp 2.14 prunes).
  Names, types, defaults and descriptions are unchanged.

## 2.1.22

### Fixed — tabs open again after the browser connection reconnects (F-940)

Once the backend's browser-level websocket had dropped and reconnected, no tab could
be opened for the rest of the instance's life: `new_tab` failed with "Failed to
create new tab: coroutine raised StopIteration", and `navigate` failed with
"Browser has no usable page target (it may be shutting down or its last tab was
closed)" whenever its tab went stale and on the 25th navigation — and, because the
counter resets only when the tab is replaced, on every navigation after that
(Sentry -B4, -B5, -B0, and -2K before the message was reworded). The browser was healthy; the advice
to spawn a new instance was wrong.

nodriver's `Browser.get(url, new_tab=True)` finds the tab it opened in a list only
the `Target.targetCreated` event fills, and nodriver asks Chrome for that event once,
at start. A reconnected session never asks again. Measured on Chrome 154: 0 of 40
opens failed on a fresh browser, 3 of 3 after one forced reconnect.

* **One home for opening a tab.** `new_tab`, the navigation tab recycle and the
  session-restore settings tab all open through a new `tab_open.open_tab`. It sends
  the same `Target.createTarget` and uses the tab the event registered when there is
  one; otherwise it asks Chrome with `Target.getTargetInfo` and builds the tab the
  way nodriver does. It always returns a real tab, and never lists a tab twice.
* The "no usable page target" message is gone. Any other failure to create a tab now
  keeps its own error.
* Not done, deliberately: asking Chrome for target events again after a reconnect.
  Chrome answers with an event for every open tab and nodriver would list each one
  twice.

### Fixed — `execute_script` now says when the page navigated under the script (F-942)

When the page navigated or its tab closed while a script was running (the script
submitted a form or set `location`, or the page redirected on its own), Chrome
answered "Inspected target navigated or closed" and `execute_script` reported
"Failed to execute script". That reads as "the script did not run", so a caller
would run a side-effecting script a second time. It was the most frequent live
Sentry issue (-8J, 100 events from 2.1.9 to 2.1.21; -AY).

* The tool now says that the page navigated or closed, that the script's result
  was lost, that the script may have run (so its click or submit may already have
  happened), and to check the page before running it again. It recognises the
  error with the same code-and-message test navigation already uses
  (`navigation_milestone.document_swapped`). Every other failure still reads
  "Failed to execute script".
* This outcome is explained to the caller and no longer reaches Sentry. Every
  other CDP failure under a script still does.

### Fixed — an abandoned CDP reply that fails is no longer logged as an error (F-941)

When a CDP command outlived its time budget, the caller moved on and the reply was
left for the connection to finish (F-883). If Chrome then answered it with an
error, usually "Inspected target navigated or closed" for a `Runtime.evaluate`
after the page moved on, asyncio logged "Transaction exception was never
retrieved" at ERROR, and every one reached Sentry (-8W, 14 events from 2.1.12 to
2.1.21). `asyncio.shield` does not read the abandoned outcome, contrary to what
our docstring claimed: cancelling the outer future removes the callback that
would have. Every reply we shield now reads its own outcome when it arrives.

## 2.1.21

### Fixed — simultaneous clones can no longer kill the Google session (F-939)

On 2026-10-05 about ten clones spawned within 30 s and each went to Google; within
minutes the account was signed out everywhere, master included (Apple and every
non-Google site stayed signed in). A clone is a copy of the master's jar, so N
clones are N independent holders of one session, each rotating
`__Secure-1PSIDTS` / `__Secure-3PSIDTS` from the same starting cookies (the seed
was also hours stale, so those cookies were already rotated away). Google reads
the forked chain as cookie theft and revokes the session.

* **Clones never rotate Google cookies.** A new `google_rotation_guard` opens one
  browser-level CDP connection per clone, sets `Target.setAutoAttach`
  (`waitForDebuggerOnStart`, `flatten`) and, on every attached target, enables
  `Fetch` for the rotation URLs and fails a match with `BlockedByClient` before
  the target is resumed. Tabs, popups, out-of-process iframes, dedicated and
  service workers are all attached the same way (measured: top frame, iframe,
  popup, new tab and a service worker are all blocked, and all five reach the
  server with the guard off). Blocked: `accounts.google.com` and
  `accounts.youtube.com` `/RotateCookies*` (includes `RotateCookiesPage`) and
  `/RotateBoundCookies*`, both path spellings. Only clones are guarded; the
  master and named sessions rotate as before. Opt out with
  `STEALTH_MCP_ALLOW_CLONE_GOOGLE_ROTATION=true`.
* **Clones seed LIVE cookies when the master runs.** When the shared session is
  open in a browser this backend does not drive (the normal case), its jar is read
  with `Storage.getCookies` over the master's own loopback
  `--remote-debugging-port` (read off its command line and joined to the profile)
  instead of the F-914 refusal or the stale `master-snapshot`. Falls back to the
  old behaviour when no port is found. Opt out with
  `STEALTH_MCP_NO_LIVE_MASTER_SEED=true`.
* Not done, deliberately: spawn jitter. With the block and live seeding, N
  simultaneous clones no longer fork anything, and a delay would tax every spawn.

## 2.1.20

### Fixed — Google no longer signs the master out within a minute of a fresh sign-in (F-938)

2.1.19 fixed the relaunch half, but Google still died about a minute after a
sign-in. `chrome://signin-internals` showed why: every Chrome here runs Account
Consistency `DICE`. A clone or seed carries the Google cookies but "No token in
Token Service", so Chrome's account reconcilor logs the Gaia cookies out
server-side, and that kills the SAME session in the master (measured: signed in
06:37:25Z, a clone seeded from the running master at 06:37:40Z, master signed out
by 06:39Z, cookies still on disk). Every spawn now launches with
`--allow-browser-signin=false`, which gives Account Consistency `None` and an
`Inactive` reconcilor on Chrome 154 (master, named sessions, auto-clones and the
delegated desktop launch all share the one launch-arg resolver). Web sign-in to
Google still works. A caller's own `--allow-browser-signin=...` wins and is never
duplicated. Opt out with `STEALTH_MCP_ALLOW_BROWSER_SIGNIN=true`.

The F-937 `--disable-features` list also names the features that keep an
already-bound Google session alive, read from Chromium 154.0.8037.97 and present
in the shipped `chrome.dll`: `EnableBoundSessionCredentialsContinuity` (on by
default on Windows) rebuilds the legacy service and re-initialises a bound
session saved in the profile's `Preferences` even with
`EnableBoundSessionCredentials` off, which is how a master kept rotating
`__Host-GAPS` through `RotateBoundGaps`; `EnableChromeRefreshTokenBinding`,
`EnableChromeRefreshTokenBindingUpgrade` and `EnableCookieBindingCookieUpgrade`
bind the DICE refresh token and the Gaia cookies minted from it. The existing
`STEALTH_MCP_NO_DISABLE_DBSC` opt-out covers them.

## 2.1.19

### Fixed — logins survive a close and a relaunch, by default (F-937)

Two things signed a persistent profile out on every relaunch, in the `default`
session and in every session copied from it. Both were proven by hand on
Chrome 154 / Windows 11 and are now built-in behavior, each with an opt-out.

**Session cookies are kept.** Apple ID / App Store Connect, Xero, Walmart Seller
and SaaSHub log in with session cookies (no expiry). Chrome writes those to the
Cookies database only when the profile pref `session.restore_on_startup` is `1`
("Continue where you left off"); the default, `5`, drops them at every close. The
pref is MAC-protected, so editing `Preferences` is reverted; every spawn of a
persistent profile (the `default` session and named sessions, not a disposable
auto-clone) now sets it through the one door Chrome accepts, `chrome://settings`
and `chrome.settingsPrivate.setPref`, reading first and writing only when it
differs. The side effect, Chrome reopening the previous run's tabs (clones were
inheriting about 30 of the master's), is removed at both ends: `Default/Sessions`
and `Default/Sessions_Encrypted` are deleted before each launch, and joined
`profile_copy.REGENERABLE_NAMES` so no clone or seed carries them. Session
cookies do not depend on those files: measured, the cookie survives with the
directory deleted, and a relaunch that kept it opened two tabs where the cleaned
one opened one. The settings exchange is bounded to 8 seconds (a warning, never a
failed spawn), and saved tabs are never deleted while a live process holds the
profile (`profile_lock`). Opt out with `STEALTH_MCP_NO_PERSIST_SESSION_COOKIES=true`;
the opt-out does not enable the pref, but a profile whose pref an earlier run
already set to 1 still has its saved tabs removed, so the opt-out does not
leave it reopening every old tab.

**Google stays signed in.** Device Bound Session Credentials bind
`__Secure-1PSIDTS` / `__Secure-3PSIDTS` to a TPM key, and Chrome on Windows runs
them by default although `chrome://flags` calls the legacy flag "Not available on
your platform" and the standard flags, already disabled, did nothing. Chrome now
launches with `--disable-features` naming `EnableBoundSessionCredentials`
(`components/signin/public/base/signin_switches.cc`), `DeviceBoundSessions`,
`DeviceBoundSessionsFederatedRegistration` and
`DeviceBoundSessionsForRestrictedSites` (`net/base/features.cc`), the identifiers
read from Chromium 154.0.8037.97 with `BASE_FEATURE`'s `k` prefix dropped. Chrome
keeps the LAST such switch and nodriver already emits
`--disable-features=IsolateOrigins,site-per-process` first, so the final argv
carries two. Ours goes last and is a superset (nodriver's names, any the caller
passed in `browser_args`, and the DBSC ones), so it wins without dropping
anything. The start
page is still the final argument (F-936). Opt out with
`STEALTH_MCP_NO_DISABLE_DBSC=true`.

New module `embedded/login_persistence.py` is the one home for all of it;
`tests/test_login_persistence.py` pins the merge, the pref setter against a mocked
CDP surface, the saved-tabs removal and the opt-outs, and
`tests/test_e2e_login_persistence.py` proves the switch reaches `chrome://version`,
a session cookie survives a quit and a respawn, and the respawn opens on one
`about:blank`. Both opt-outs were run against the end-to-end test and each makes it fail.

## 2.1.18

2.1.17 was tagged but never reached PyPI: its publish gate went red on the
defect fixed below. Its changes (F-935) ship in this release.

### Fixed — a spawned browser opens on `about:blank`, so its first navigation cannot be lost (F-936)

Chrome launched without a URL opens its own start page, `chrome://newtab/`, and
was still loading it when `spawn_browser` answered. A `navigate` issued in that
window could lose to the start page's navigation. The tab stayed on the start
page, the caller's request was never sent, and the capture held only the start
page's own `data:image/png` requests. The spawn now names `about:blank` as the
page to open, so there is nothing to race. A URL the caller passes in
`browser_args` is still the only start page. Every spawn used to start on
`chrome://new-tab-page/`; `tests/test_e2e_spawn_start_page.py` pins that it now
starts and stays on `about:blank`.

### Tests — a capture miss now says which layer lost the request (F-936)

The v2.1.17 publish gate went red on all three attempts, on macOS and Windows.
Each time, a freshly spawned tab's first request was never captured, while the
page itself loaded and answered. This corrects the 2.1.17 entry below: the
gate reds it attributes to the unarmed replacement tab continued with that fix
in place. F-935 is a real defect, proven against real Chrome, but it is not
what these runs hit; the start page above is.
`tests/e2e_helpers.py` now spies on nodriver's event parser and on the
interceptor's request handler. `capture_miss_report` puts the following into
every capture assertion that missed on the gate:
- what was parsed and handled;
- the tracked tab's handler table, enabled domains, listener and websocket
  state;
- the browser's targets.

## 2.1.17

### Fixed — a tab the tools move onto is captured like the first one (F-935)

Network capture, `extra_headers` and `timezone_id` were applied to the tab
`spawn_browser` launched with and to no other tab. When the tools moved onto a
new tab, the page loaded and `navigate` answered success, but
`list_network_requests` stayed empty for the rest of the instance's life. The
spawn's headers and timezone were gone too. Five paths move the tools onto a
new tab: `navigate`'s stale-tab recovery, its 25-navigation recycle, its retry
after a failed attempt, `switch_tab`, and the re-point after `close_tab`. The
Windows integration gate went red this way on 3 of the 6 runs before 2.1.16
shipped, in three different tests. Each found its first request "never
captured" right after the page had loaded.
`BrowserManager._arm_tracked_tab` is now the one place a newly tracked tab is
prepared. It re-applies the spawn's headers and timezone and runs
`NetworkInterceptor.arm_tab`, which repeats the instance's own
`setup_interception`, including `block_resources`. It registers the handlers
once per target. The handler tasks are now held by a strong reference.
Pinned against real Chrome in `tests/test_e2e_replaced_tab_capture.py`, which
drives recycle, a failed tab health check and `switch_tab`, and hermetically in
`tests/test_network_interceptor.py`.

## 2.1.16

### Fixed — a failed `navigate` names Chrome's own reason instead of three guesses (F-933)

When Chrome could not perform a navigation, `navigate` raised
`Chrome loaded an error page (chrome-error://chromewebdata/). The host may not
resolve, the connection may have been refused, or the TLS handshake may have
failed.` Chrome had already said which: `Page.navigate` answers with an
`errorText` such as `net::ERR_CONNECTION_REFUSED`, and
`navigation_milestone.navigate` received it and only compared it with
`net::ERR_ABORTED`. Two Windows integration gates (runs 36268702476 and
36280896091) failed this way in `test_e2e_fleet.py`, and their messages could
not tell a refused connection from a DNS miss. The refusal now ends
`Chrome's reason: net::ERR_CONNECTION_REFUSED.`, and a navigate timeout after
Chrome gave a reason carries it too. `Progress.error_text` holds the reason and
`navigation_milestone.answer` builds `BrowserManager.navigate`'s payload, which
adds `error_text` only when Chrome gave one; an ordinary landing still answers
exactly `{url, title, success}`. `net::ERR_ABORTED` is excluded: our document
never commits under it, and the page the tab shows afterwards is someone
else's. `go_back`, `go_forward`, `reload_page` and `new_tab` never see
`Page.navigate`'s answer, so they keep the list of likely causes. Pinned
hermetically in `tests/test_navigate_milestone.py` and
`tests/test_tool_errors.py`, and against real Chrome in
`tests/test_truthful_success_flags.py`: a bound port that never listens gives
`net::ERR_CONNECTION_REFUSED` on Windows and Linux and
`net::ERR_CONNECTION_TIMED_OUT` on macOS, whose kernel drops the SYN instead of
refusing it. The `.invalid` host gives a `net::ERR_*` code.

### Fixed — F-934: the fixture server queued five connections, and a six-browser fleet opens up to thirty-six

`tests/test_e2e_fleet.py`'s six-browser node went red on the release gate's
`integration (Windows/X64)` cell in 3 of the last 6 runs and passed on rerun:
one `navigate` landed on Chrome's error page (runs 36268702476 and
36280896091, attempt 1). The fixture origin it points all six browsers at was a
stdlib `ThreadingHTTPServer`, whose listen backlog is 5, and six browsers can
open up to 36 connections to one host. Measured on Windows 11: while the accept
loop is not taking connections, the 6th connect is refused after 2.03 s. When
36 arrive during a 2.5 s stall, 30 are refused. Stalls of 1 s or less refuse
nothing, because the client retries the SYN for about 2 s. The fixture
server now listens with a backlog of 128 (`FIXTURE_ACCEPT_BACKLOG`), which
refuses none of those 36. A unit-lane pin binds an origin without serving it
and requires the whole fleet's 36 connections to queue. It is RED at the old
backlog, failing on connection 6 with `ConnectionRefusedError`. That the CI
loop really stalled is not proven. F-933 makes the next failure, if any, name
Chrome's own code. No product code changed.
`audit/stage2/finding_F934_fixture_server_accept_backlog.md` carries the
measurements.

## 2.1.15

### Added — agent onboarding: one sentence installs and registers the server

The README now carries an **Onboard your agent** block: a single copyable
sentence that points any AI coding agent at
`agent-setup/prompt.md` (served raw from `main` on GitHub). The prompt walks the
agent through the requirements, `uv tool install stealth-chrome-devtools-mcp`,
registering the stdio server in Claude Code (`claude mcp add --scope user …`),
Codex (`codex mcp add …`), Cursor (`~/.cursor/mcp.json`) or any other MCP client,
verifying with `stealthy status` / `stealthy doctor` and a headless
`spawn_browser` → `close_instance` round trip, and printing a completion message
that tells the **user** to run `stealthy spawn --headed` and sign in themselves.
Signing in, entering credentials and CAPTCHAs are stated as human-only.

There is no docs host or app domain for this project, so the fleet spec's
`/faq` and `faq.<domain>` redirects, `llms.txt` and page analytics have no
surface to land on; the raw GitHub URL is the one public address.
`tests/test_agent_setup.py` pins the sentence, the file's location, the absence
of template placeholders and the per-agent sections hermetically, and checks
every URL in the prompt answers 200 in the integration lane.

### Fixed — a Task Scheduler launch no longer runs the backend or a delegated Chrome at BelowNormal priority (F-932)

Both launches that go through `schtasks` — the backend's F-867 `scheduler`
rung and F-810's delegated headed Chrome — created their task without a
priority, and a task created that way runs its processes at priority 7:
measured on Windows 11 10.0.26200, the process it started read
`PriorityClass = BelowNormal`. Under CPU load that starved the scheduler rung
past its 20 s pid deadline, so the backend fell to the `plain` rung and was
left inside the MCP client's job, and the backend that did start competed at
a lower priority than everything the operator was running. The child now asks
for Normal itself: `backend_launch`'s launcher creates the backend with
`NORMAL_PRIORITY_CLASS`, and the delegated launcher sets
`$p.PriorityClass = 'Normal'` on Chrome before it publishes the pid. That
raise is best-effort, so a Chrome that has already exited cannot cost the
launch its pid.
`desktop_launch.TASK_CHILD_PRIORITY_CLASS` / `TASK_CHILD_PRIORITY_NAME` are
the one home for the value. `/Create` is unchanged — only `/XML` takes a
priority, and that would move the 253-character `/TR` budget — so the
short-lived launcher process itself still runs at BelowNormal.
`tests/test_scheduled_task_priority.py` pins both launchers' text.

## 2.1.14

### Fixed — F-919: a failed spawn no longer reaps a sibling spawn's browser

A spawn that fails after Chrome launched reaps what it left running (F-860), and
it used to decide what that was from a **start time**: everything on the
attempt's `--user-data-dir` that started within one second of it. Concurrent
unnamed spawns all select the shared profile by design (F-834), so when one
loses Chrome's process singleton and fails **because** the other holds it — the
exact case that reap promised to spare — the winner's Chrome was inside the
loser's window and was terminated. On the shared profile that browser is the one
the operator is logged into, and the kill arrives from another call's failure
handler, so nothing in the surviving caller's answer says it happened.

Measured on this machine: two concurrent `spawn_browser` calls stamp their
launches **9.9-86.4 ms apart** (10 rounds through the real orchestrator), and
the shipped fence terminates the sibling at **every** one of those separations —
driven directly against the code as it shipped, which logs the winner as a leak
while killing it. It spares the sibling only past 1001 ms.

**Shrinking the window was rejected and the arithmetic is why.** The tolerance
exists to absorb the kernel's rounding of a process start time, which its own
comment puts at 10 ms on Linux and ~16 ms on Windows; sparing the sibling needs
it below 9.9 ms. No value does both — the two quantities are the same size — so
a smaller window is the same guess with a smaller blast radius.

The fence is an **identity** now. `spawn_leak.Attempt` is a handle the
orchestrator creates before the fallible launch and passes **into**
`_launch_browser`, which stamps the `uc.Config` object it built onto it before
awaiting `uc.start` — passed in rather than returned, because the moment it is
needed is the moment that call raised. `spawn_leak.launched_pid` then reads the
pid off the `Browser` nodriver registered for that exact object (identity, never
a field match: two concurrent spawns build configs equal in every field),
through `process_exit.browser_pid`, which already owns "which member of the tree
is the browser" and refuses a handle asyncio has already collected.
`_CLOCK_TOLERANCE_SECONDS` and `_started_after` are deleted.

**Two claims in the first version of this entry were wrong and are corrected
here.** It said the `returncode` refusal is a *stronger* recycled-pid guard than
a stored `(pid, create_time)` pair, and then that such a pair is not obtainable
at all. Neither holds. On Windows the pid is pinned, but by the open PROCESS
handle (`subprocess.py:1575`) rather than by `returncode`. On POSIX the guard is
open for two loop iterations and open deterministically: `os.waitpid` frees the
pid on the watcher thread (`asyncio/unix_events.py:1443`) while `returncode`
lands two `call_soon_threadsafe` hops later, and `base_events._run_once` drains
a fixed `ntodo` (`:2033-2034`) so a callback queued mid-step cannot run before
the next iteration — in that band a stored pair would have done better. The pair
is ruled out on WORTH, not on impossibility: it would differ only inside that
band and only for a recycled pid already carrying our own `--user-data-dir`,
which the second witness excludes. F-919 §4 and §4.1 carry the source lines, and
§4 records that three absolute claims here have been refuted in sequence — which
is why the finding is now written in magnitudes.

**What it costs is stated rather than implied.** A Chrome that genuinely leaked
but whose launch cannot be named is left RUNNING until the next backend start's
orphan reap. That is the direction `profile_lock` and F-886/F-888 all chose, and
the alternative is killing a process on a guess, which is this defect.

**A first version of this entry added that no path is known to leave a real
process behind today. That was wrong and is withdrawn.** The **delegated**
(F-810) headed launch is a real regression against the old fence. Its own
cleanup is conditional — it kills only when it managed to stamp a `(pid,
create_time)` pair — and the finding's §6 names three paths that reach it with a
live Chrome and no kill: the 20 s pid-file deadline expiring, the create-time
probe answering `None` (its `except psutil.Error` swallows `AccessDenied`
alongside the exited process it was written for), and the kill itself refusing on
an identity mismatch or a psutil error. In all three the Chrome is untracked,
invisible to `list_instances`, and ends only at the next backend start's orphan
sweep.

The old fence did cover them, by guessing, at a **wider** aperture than the one
this entry closes: a delegated launch takes seconds, so every sibling Chrome that
started in that span sat inside its window. Restoring the coverage would restore
this defect on that path, so it is given up rather than reinstated. The residual
is Windows-only, needs a launcher that started Chrome plus one of those three
conditions, and ends at the next backend start. **F-924** carries the cheap fix:
`desktop_launch` already computes the pair this fence wants.

`audit/stage2/finding_F919_spawn_leak_fence_reaps_a_sibling.md` has the
measurements, the run against the shipped code, and the open items.

### Fixed — F-916 / F-917 / F-918: startup recovery no longer kills what it could not establish

Three defects on one path, and one sentence holds them: **an answer we could not
establish must resolve toward NOT killing.** Startup orphan recovery runs on
every backend cold start, and what it decides about may be a human's logged-in
Chrome — the one piece of state reconnecting cannot rebuild, because a killed
browser does not flush its session.

**F-916 — an entry we could not CLASSIFY was reaped.**
`browser_reattach._adoptable_entry` answered a bare `None` both for "this is not
one to adopt" and for "we could not establish whether it is", so an entry that
is alive, ours and on a PERSISTENT profile fell outside `Classified.spare` and
was killed. Measured on the pre-fix source, five different entries produced one
verdict: a 2.1.8/2.1.9 record carrying no `cdp_port`, one with no `create_time`
and one with an unreadable `pid` were all `REAPED`, indistinguishable from a
disposable auto-clone and from a Chrome that is provably gone. The first of
those is not hypothetical — 2.1.8/2.1.9 recorded no port at all, and those are
the records holding today's stranded logins. Those three now answer
`reap_guard.UNDECIDED` and land in `.spare`: not adopted, and not ended.
"The Chrome this entry names is gone" stays a DECISION, so a dead entry can
still leave the record and `browser_pids.json` cannot grow without bound.

**F-917 — the reap was DIRECTORY-matched while the spare was INSTANCE-ID-matched.**
Recovery skips by `instance_id` and the reap it then performs kills every
browser on the entry's `user_data_dir`, so on a SHARED profile — which is what
the master is — one stale entry's reap reached a browser another entry had just
been spared for. Measured: with `i-live` (pid 7777, adoptable, spared) and
`i-stale` (pid 7778, Chrome gone) on one directory, the reap of `i-stale` called
the kill path **with pid 7777**, and the record still listed `i-live`
afterwards — so the record claimed a live adoptable browser whose process had
just been ended. The spared entries' pids now travel with the spare and are
subtracted at the one place the kill set is spent. The same filter is applied to
`browser_reattach.run`'s failed-adoption reap, which had the shape from the
other door.

**F-918 — an UNVERIFIABLE process was terminated.** `_kill_process_by_pid`
logged "Could not verify process {pid}" from a blanket `except` and then fell
through to `terminate()`. Measured: a `psutil.AccessDenied` on `.name()` — what
Windows answers for a process this account may not open — and a plain `OSError`
both terminated the pid and returned `True`, so the caller counted an
unidentified process as successfully reaped and dropped its record entry. Both
now refuse and answer `False`, with a line that states the decision. A zombie
was already correct (`ZombieProcess` subclasses `NoSuchProcess`) and is
unchanged; it is pinned because it looks like it should have changed.

This makes orphan recovery uniform with the places in the tree that already
resolved an unreadable witness toward safety: `profile_lock._browser_pids`
(`None` for "could not be asked", distinct from `()` for "asked, nothing
running"), `backend_eviction`'s refusal to evict what it cannot prove is idle,
and `spawn_leak._started_after`, which spares a pid whose start time it cannot
read. `_kill_process_by_pid` is also what a failed spawn's reap kills THROUGH,
so the two layers interlock: that fence decides WHICH process a failed spawn may
end, this guard whether a pid may be ended at all.

**Two more readings of the same sentence landed in review.** `browser_reattach.run`
built its failed-adoption reap's protected set from the ADOPTABLE entries rather
than the SPARED ones, so a browser this fix had just refused to reap could be
ended by a sibling's failed attach, under the other entry's instance id — the
same two-sites-disagree shape F-917 fixed, on the path F-916 added. And an entry
recording NEITHER persistence key was treated as an established disposable and
reaped: measured killing a LIVE Chrome on the shared profile, through the
recorded-pid fallback that the directory-scope rule does not stand in front of.
An absence is not an answer, so such an entry is spared — but only on a POSITIVE
liveness witness, both halves of the pid's identity, so one whose Chrome is gone
still leaves the record.

**What it costs, stated rather than hidden:** a browser we can neither adopt nor
reap is left running and left recorded, and an orphan whose pid we cannot
identify is left alone. **How long that lasts depends on which witness could not
be read.** Where the answer comes after the liveness check — no recoverable
endpoint, or unstated persistence — the entry is re-classified on every cold
start and reaped the moment its Chrome exits. Where it comes BEFORE — an
unreadable `pid`/`user_data_dir`, or a missing `create_time` — it can never
become an established negative and the record entry is PERMANENT. That is the
owner's ruling read literally rather than a defect: we do not kill what we
cannot establish, so what we can never establish we can never reap. Bounding it
would need a bare-pid liveness check, and `(pid, create_time)` is stamped on
every entry precisely so a recycled pid cannot fool us. `browser_pids.json` has
no age prune at all; that is filed as its own finding rather than fixed here.
`kill-orphans --force` still skips the whole classification by design. A growing
JSON file is recoverable; a killed login is not.

New leaf `embedded/reap_guard.py` carries the rule and its three pieces
(`UNDECIDED`, `spared_pids`, `killable`). Two files were at their LOC caps and
caps ratchet down only, so each fix paid for itself: the CDP **endpoint ladder**
moved out of `browser_reattach` into a new leaf named for the question it
answers, `embedded/cdp_endpoint.py` — "where is the CDP endpoint of the browser
this RECORD ENTRY describes" — taking that file 999 → 991, and
`_kill_process_by_pid`'s two near-identical escalation rungs became one table,
taking `process_cleanup` 1009 → 1007 with its grandfather row ratcheted to
match. No behaviour changed in either move. `cdp_attach` is untouched and
remains a leaf: it owns the DOOR, and it never calls the ladder — both callers
are `browser_reattach`'s.

Full measurements, the before/after tables and the residuals are in
`audit/stage2/finding_F916_unclassifiable_entry_is_reaped.md`,
`…finding_F917_reap_matches_directory_while_spare_matches_instance.md` and
`…finding_F918_unverifiable_process_is_terminated.md`.

### Fixed — F-922: a named profile is reaped by the RECORD, never by its directory

The fourth reading of the same sentence, and an owner ruling rather than a
judgement call. Orphan recovery built its kill set by scanning the entry's
`user_data_dir` whatever KIND of profile it was — so a Chrome the owner had
started **by hand** on one of their own named sessions was killed by a stale
entry's reap. No record entry names such a browser, so no spare can reach it:
F-916's classification and F-917's `protected_pids` both protect RECORDED pids,
and this one is not recorded at all.

Measured before the fix: a stale entry on a named profile killed the owner's
unrecorded Chrome, through recovery **and** through the close path; and even a
fully justified reap — the entry's own browser, correctly identified — took the
bystander with it, because both were on the directory.

**The ruling:** directory-wide reaping stays only for DISPOSABLE auto-clone
directories; on a named or shared profile a reap may end only pids the record
actually names. The asymmetry is the point. An auto-clone directory is ours by
construction — a human never opens one by hand — while a named profile is
exactly what a human does open, and since F-888 a browser on one is meant to
outlive its backend. Explicitly not chosen: "record-only everywhere", which
would let orphaned clone browsers accumulate forever.

It is one conditional on the one line that BUILDS the kill set, reading
`browser_pid_registry.on_persistent_profile` the other way round — the same
predicate F-888's adoption rule and the profile-deletion guard already ask, with
no second notion of "ours". The recorded pid then supplies the kill, identity-
checked and start-time fenced exactly as it always was. It applies to the close
path as well as to recovery, because a named profile is a named profile
whichever caller arrived.

**What it costs, and the owner chose it:** a leaked Chrome on a named profile
whose record entry was lost is never reaped automatically. It stays visible in
`stealthy profiles` and is cleared deliberately. The alternative is a scan that
cannot tell a leaked browser of ours from the one the operator is logged into,
ending both.

It also closes F-917's defect through a **second door**, which F-917's own
filter could not reach. When an adoption fails, `browser_reattach.run` falls
back to a reap that protects its ADOPTABLE candidates' pids — and an entry
F-916 SPARED is by construction not one of them, so a spared browser sharing
that profile was ended. Measured: `[6666, 7777]` before, `[7777]` after. What
closes it is the scope rule rather than a second subtraction, because `run`
hands that reap a metadata dict that must declare the profile persistent — the
profile-delete guard reads those same two keys.

`process_cleanup.py` was at 1007/1007 — this lane's own ratchet — so the change
paid for itself: four sites that logged a declined pid in four spellings became
one `_skip_note`. 1007 → 1006.

Details, the before/after table and the defect this fix created in F-917's own
pins are in `audit/stage2/finding_F922_named_profile_reaped_by_directory.md`.

### Fixed — F-913: a tool answer no longer rides a validation error into Sentry

When the stdio proxy cannot parse a frame the backend sent it, the MCP SDK logs
`logger.exception("Error parsing SSE message")`
(`mcp/client/streamable_http.py`:240, and the same shape at `:394` and `:574`).
The message is static and carries no arguments — but the exception it logs is a
pydantic `ValidationError`, whose text quotes the input it refused. On that leg
the input is the serialised answer to a `tools/call`, so a piece of a
`get_cookies` jar or a `get_page_content` document travelled out as a **full
Sentry event**.

All three of the mechanisms this tree already had are blind to it by
construction: F-908's WARNING floor on `mcp.client` sits *below* ERROR,
F-907's rule finds no argument to shape, and F-911's would withhold the one
part of the record that is safe — the static message — while leaving the
payload exactly where it was.

**What now happens.** A record made by a site that renders a payload into its
exception has that exception replaced by a restatement that quotes none of the
input and keeps everything else:

```
<pydantic_core._pydantic_core.ValidationError for JSONRPCMessage: 1 error(s),
 text withheld: 283 chars; json_invalid at <root>>
```

The pydantic error type, the model, the error count and up to eight distinct
field paths survive — with a count of how many more there were, because the cap
is a bound and a 4-arm union overflows it by one. They are what an operator acts
on, and they are read from pydantic's own `errors(include_input=False, …)`
accessor rather than cut out of its rendered sentence. The traceback is handed
through unchanged, so every frame is exactly as before and Sentry's default
stacktrace-first grouping does not move; the exception's type and value do
change, which is named in the finding. The live exception is never touched: the
SDK still sends the object it caught downstream. The chain is walked through
`__cause__`, `__context__` **and a group's own `exceptions`**, so a quoting
error inside an `ExceptionGroup` — which carries none of its leaves in its own
text, while Sentry serialises every one of them — is restated too.

**How much was actually leaking, measured.** pydantic caps each echo at 50
characters of the input — the first 24 and the last 23 — so a whole JSON-RPC
frame's head is always the envelope. What escaped was the frame's **last 23
characters**, which is the end of the tool answer; **any value shorter than 50
characters, whole**, which is the sharp edge because a cookie value or a
session id frequently is; and one echo **per union arm**, measured at 9 errors
and **276** echoed characters for a single 273-byte frame. The finding's original
claim that "a cookie jar's first entries and its last are both rendered" was
wrong and is corrected in place.

Three things were deliberately not done, each for a measured reason. pydantic's
own `hide_input_in_errors` works, and is rejected because it changes what the
SDK sends downstream and covers only the models we enumerate — not on cost, a
third ground that was offered and is withdrawn, because the rebuild measures
0.298 ms. The rule is gated on the SITE as well as the
exception's structure, because `expected_events` recognises that same exception
type on FastMCP's own records and an ungated rule would have re-opened the
`caller-input` noise class. And no second record factory or `before_send` hook
was added — a factory chain is ordered by install time, so two installs make
the outcome depend on call order.

Details, including the SDK's adjacent `Raw result:` pair and why it is out of
scope, in `audit/stage2/finding_F913_validation_error_echoes_tool_result.md`.

### Fixed — F-914/F-915: a session that is already open hands its cookies over, or refuses

**This is the whole of "the master profile was erased / I have to set up the
credentials again", and on disk it was never a deletion — it was
SUBSTITUTION.** Ask for the shared session while anything held it and 2.1.12
handed back a fresh clone of the seed; ask for a NAMED session while anything
held it and it handed back `<name>-2`, seeded from that same seed. Both reported
success, both were logged out, and `profile_role` / `walk_reason` were the only
tells — fields a caller has to go looking for before trusting a login.

**The rule now has exactly two outcomes.** When the profile you asked for is
open in a browser **this backend drives**, the new session is seeded from that
browser's LIVE cookie jar over CDP (F-898's `cookie_handoff`) and the answer
says which holder it came from. When it is open in a browser we cannot reach —
another backend's Chrome, or your own — the spawn is **REFUSED BY NAME** and
nothing is created. There is no third answer: substituting a different profile
and reporting it was considered and rejected.

The refusal names the session and the holder's pid, never a path (a profile path
names the operating user, and that message reaches the client, the durable log
and Sentry at once), and it carries both remedies — close that browser and spawn
again to get that session, or pass `session=<a free name>` for a new one.

**Measured, which is why this was ranked first.** On the reporting machine the
shared profile's cookie jar was written at 1:17 PM and the seed every substitute
was copied from at 7:42 AM — the seed is refreshed only while the shared session
is CLOSED, so a machine whose browser stays open freezes it at the last clean
close. And seventeen directories carried a numeric walk suffix, one of them
`-22`: one session name substituted at least twenty-two times.

**Those seventeen directories are left exactly where they are** — not deleted,
not merged, not renamed. Some may hold a login typed by hand into a walked
directory, deleting profile directories is the act this whole family of findings
exists to stop, and `stealthy profiles` still lists them. What changed is that
no eighteenth one is created.

**What a walk MEANS changed with it.** A walk to `<name>-N` now happens only
when we drive the holder, and the new directory is copied FROM that holder with
its jar handed over — so `spawn_browser`'s `warning` no longer says the walked
profile holds "none of the cookies or logins the requested one holds", which was
true of the old unconditional walk and false of this one. It says what is still
true: a separate directory from here on, and that whatever the original keeps
outside its cookie jar (localStorage, IndexedDB, service workers) did not come
with the cookies.

**`spawn_diagnostics.profile_selection` gains `handed_over_from`** — the NAME of
the session whose jar came over, a word you can pass straight back as
`session=`, beside `seeded_via` and its counts. That key is not a schema change:
it lives inside the free-form diagnostics dict.

**The SOFT tool-surface golden IS updated here, by one line, deliberately.**
`spawn_browser`'s own description promised that a session held by another live
backend's browser costs you "a normal spawn plus `reattach_declined`" — which
this finding makes false, since that spawn is now refused. A tool description
that survives a change to what the tool DOES is this same defect one layer up, so
`tests/goldens/tool_surface.json` was regenerated (`tools/dump_tool_surface.py
--write`) in this commit and the diff is that sentence and nothing else. The two
other operator-facing sentences that said it were corrected with it:
`browser_reattach`'s no-endpoint refusal used to end "and a new browser was
started instead", which would now be glued to a refusal reading "Nothing was
created", and RUNBOOK's "Recover a stranded login" said you land on a different
directory.

**The retry door answers the same way.** F-834 widened
`_fallback_profile_selection` to all three roles, so it is the second way into
the same substitution — left alone it would have answered a held shared session
with exactly the clone the resolver now refuses, one spawn failure later. It
asks the same rule, and it carries a hand-off the previous attempt was making
onto the retry, dropping it when that source is no longer ours.

**What this costs is named rather than hidden.** A concurrent unnamed spawn that
loses Chrome's profile singleton to a browser we do NOT drive now fails with
that refusal, where 2.1.12 gave it a disposable clone of a stale seed. When the
winner of that race is a sibling spawn of this backend — the common case — the
loser still gets its clone, now with the shared jar handed over.

**F-920 is folded in**, because it is the same branch: the no-seed
`live-default-fallback` path carried a comment asserting cookies "transfer
successfully even while Chrome has it open", which `profile_copy.copy_file`'s
own docstring contradicts — a held file is skipped and the gap cannot be
enumerated afterwards. That branch is now reachable with the shared session open
only once the hand-off has been allowed, so the jar arrives over CDP; with it
closed it is a copy of a directory at rest.

**Two files were cut to pay for it, because caps ratchet down only.**
`embedded/profile_target.py` is the new home for the rule itself — the
target-side twin of `profile_source`, which answers the same question about the
session a spawn copies FROM; it is a policy where `profile_lock` is a fact, and
the two sat welded together until the rule was needed in two branches at once.
`embedded/clone_trash.py` is the new home for what an EVICTION means — an
over-cap auto-clone is moved aside and purged only after a retention window —
which left because the rule alone did not pay for itself against
`clone_storage.py`'s 1000-LOC budget. Both are internal moves with no behaviour
change; `clone_storage.py` keeps the policy around a copy and its
`PTH105`/`SIM105` suppressions SHRANK by exactly the two codes that went with
the trash mechanism.

**A walk we DO take now lands on a directory that does not exist yet.** The
target came from the `<name>-2`, `-3`, … ladder, which skipped a candidate a
live browser or an in-flight spawn held and never one that merely EXISTED —
while the copy and the hand-off are both gated on the target being new. So a
closed `<name>-N` an earlier walk left behind was handed back verbatim: nothing
copied, no cookies carried, and the caller given whatever that directory last
held, under a warning saying the holder's jar had come across. The ladder now
skips what exists on this path only, so the copy and the CDP hand-off always
happen and that warning is true on every path a walk can take; its timestamp
rung carries the per-spawn attempt token, so it cannot land on an existing
directory past `-99` either. A pin pre-creating a closed leftover with a
distinct jar covers it, and asserts the leftover is left untouched.

Full detail, including the measurements and every residual, is in
`audit/stage2/finding_F914_unnamed_spawn_substitutes_seed_clone.md` and
`audit/stage2/finding_F915_held_named_session_walks_and_reseeds.md`.

### Fixed — F-921: `kill-orphans --force` could end a logged-in browser and said nothing

`--force` overrides two guards, not one. The documented one is the live-backend
refusal; the undocumented one is F-888's persistent-profile spare, which is what
keeps a human's logged-in Chrome alive through every other reap in the tree. So
`--force` was the one verb left that could end a browser holding a profile with
logins in it — and it said so **only in `cli.py`'s source docstring**. The
`--help` text read "override the live-backend guard and reap anyway": true, and
not the harm. There was no summary, no count and no dry run.

Measured on the developer machine the day this was written, through the
product's own readers and without running the verb: **six browsers recorded,
three of them on persistent profiles resolving to two directories — `master`
(the shared logged-in session) and `nvidia-nim-signup` — both open in a live
Chrome.** `--force` would have ended both, and neither name appeared anywhere in
the command's output or help.

Now the verb says what it is about to do, before it does it:

```
$ stealthy kill-orphans --force
profiles    : 2 persistent profile(s) in the record, 2 open now (master, nvidia-nim-signup)
              --force ends EVERY tracked browser; these keep logins that must be re-entered BY HAND
orphan recovery triggered: reaped any browsers left over from a dead backend.
```

and without `--force` the same line ends "only --force ends them", because
F-888 spares them — a pre-flight that overstates is one nobody reads twice.
`--help` now names both overrides and the cost in the operator's vocabulary, and
there is a new **`--dry-run`** that prints the persistent pre-flight and
reaps nothing (`--force --dry-run` previews a forced reap). Its help says that
and not "print what would be reaped", which would over-claim in the same
direction: the flag prints the profiles at risk, and the reap is wider.

**It says nothing when there is nothing to say.** An empty record prints
`none tracked on a persistent profile`, and profiles recorded with none of
them open print `... none open — this reap ends no logged-in browser`, with the
harm sentence withheld in both. A warning that fires when nothing is at stake is
how a warning stops being read.

**And it does not over-claim.** The reap kills by DIRECTORY, so a profile the
record calls disposable has every browser on it ended too — including one a
human started there by hand, which no record can see. So the line names the
record's SCOPE ("in the record", "ends EVERY tracked browser") rather than a
death toll. **F-922** narrows directory-wide reaping to auto-clone directories,
after which only recorded pids are killed on a named profile.

**A printed line, deliberately not a prompt.** This CLI is driven by agents as
well as humans, and a blocking `input()` on a non-tty hangs them — a `y/N`
confirmation would trade a loud destruction for a silent stall. `--force` is
already the explicit opt-in, the same argument `backend_eviction` makes for its
own ungated act; what was missing was never the consent but the disclosure.

Both readers are the reap's own, so the warning cannot drift from what the reap
does: persistent-vs-clone is `browser_pid_registry.on_persistent_profile`, the
very predicate `--force` skips, and whether a profile is OPEN is
`profile_lock.profile_hold` through `clone_storage`'s established adapter —
never a presence test (F-871). One record read, no new probe pass, counted by
DIRECTORY so that two entries on one profile count once — since F-922 a
persistent profile's reap ends only the pids the record names, and those two
entries are that one profile's logins. No message names a path: counts and
session names only.

The counting is a new leaf, `embedded/persistent_profile_risk.py`, which takes
the entries and the hold predicate as arguments and imports nothing of the
lifecycle graph — so the counts have a home a test can reach without building a
CLI parser. `cli.py` keeps the printed shapes and lands at 998 of the 1000-LOC
default (from 952); no cap padded, no golden moved (`dump_tool_surface.py
--check` reports the tool surface identical). Twelve hermetic pins in
`tests/test_cli.py::TestKillOrphansForceWarning` and eight pure ones in
`tests/test_persistent_profile_risk.py`. Full reasoning, the measurements and the
residuals — including why the count is a floor and not an exact death toll — are
in `audit/stage2/finding_F921_kill_orphans_force_warns_nobody.md`.

### Fixed — F-925: refreshing the seed could destroy the seed

The directory every new session is copied from — `master-snapshot`, the
`default` session's copyable form — was refreshed by deleting it and rebuilding
it in place. For the whole of a ~101 MB copy it was absent, then partial, and
it carried no marker until the last statement. Anything that killed the process
in that window — a crash, `stealthy stop`, an eviction, a reboot — left it that
way.

That window is entered on **every open and every close of `default`**, and it
does not heal: the repair is another refresh, and a refresh is refused while
the `default` browser is open (`default-in-use`), while every consumer asks
`snapshot.exists()` — which an empty directory passes. So the seed stayed
broken and every session created afterwards was copied from it and came up
logged out.

Measured on the unfixed code, interrupting the real copy: the seed directory
exists and its cookie jar is already gone, and a session spawned afterwards has
no jar at all.

The copy is built in a sibling directory now and published with a single
rename, so the seed is only ever the old copy or the new one, complete. The
marker is written into the staged copy before the swap, so a complete profile
can never appear without one. The displaced copy is kept as a single previous
generation (`master-snapshot.stealth-previous`) rather than deleted — insurance
against a copy that silently skipped a file Chrome held open. That costs one
extra profile on disk, and `.trash` was deliberately not reused for it: the
seed is not in the clone root, so a trashed seed would land where the storage
sweep never looks.

No new setting, and nothing about how a session is selected or named changes.

### Fixed — F-931: an unnamed spawn can re-attach, and a dead browser's children no longer hold its profile

`spawn_browser()` — no `session`, no `user_data_dir`, the call you make by
default — could not re-attach to a browser already open on the shared session,
while `spawn_browser(session="default")`, the other spelling of the *same*
directory, could. The re-attach was gated on the string the caller typed, and an
unnamed spawn types nothing, so it went to the resolver instead, where F-914
refuses a holder this backend does not drive. Two spellings of one profile, two
outcomes, and the one that lost is the default. The re-attach is now asked about
the directory the selection **will land on** — for an unnamed spawn, the shared
session, which is what F-834/F-896 already say it selects.

Under it was a second defect that made the refusal fire against a profile
nothing was using. A profile is held by a whole process TREE and
`profile_hold` reported `min(pids)` of it, with no `--type` filter — so a
renderer, a GPU process or a crashpad handler counted as the holder and was
NAMED as one in the refusal. `close_instance` waits for and kills the BROWSER
only (a `--type=` child is deliberately never waited on, F-910), so for a window
after every close a surviving child is enough to make the profile read held.
Release gate run 35689647688, `integration (Windows/X64)`: an unnamed spawn
refused with "the 'default' session is open in a browser this backend does not
drive (pid 8084)" immediately after the previous test closed its own browser on
that profile. That log is the symptom and not the proof — it does not say
whether 8084 was the browser or a child — so both defects are established by
reading the code and the shape is pinned hermetically.

`browser_cmdline.browser_members` is the one rule now —
`browser_reattach.held_by` has asked its structural half since F-888 and
`profile_lock` never did, which is how the two witnesses came to disagree — and
it answers the third thing neither had: whether a member's argv could not be
**read**. So a tree whose members are all readable children does not hold the
profile; a tree with a browser in it is held by that browser, named; and a
member we could not read still holds it, with a reason that says so instead of
claiming a browser we never saw. What cannot be established resolves toward not
acting, as it does in `reap_guard`, `_pid_alive` and `backend_eviction`.

Waiting for the whole tree on close was rejected: it costs close latency, it
contradicts F-910 at the same file, and it closes one door of several — a
browser killed by a crash, by `kill-orphans` or from Task Manager leaves the
same orphans.

**One place the two spellings still differ, on purpose.** The first version of
this fix made them identical, and the release gate caught what that costs: an
unnamed spawn was handed the browser this backend was *already driving* on the
shared session. In gate run 35763223617 the same four tests failed on all three
`integration` cells. A fleet of six unnamed spawns came back with four distinct
instance ids. A second unnamed spawn reported `profile_role: "default"` where it
should have got a clone of its own. And closing one of two browsers left none,
because both were the same instance. A caller who names nothing is asking for a
browser of their own. So a holder this backend drives — or a sibling spawn of
ours still launching, which has a Chrome but no instance yet — is never
adopted; only a browser whose backend is gone is. What the resolver then does
with that holder is unchanged from before F-931: a REGISTERED one is copied
and its live cookies handed over; one still launching gets F-914's refusal,
because the resolver's witness is the instance table read once at the top of
the spawn, which cannot hold it yet. That refusal calls the shared session
"open in a browser this backend does not drive", which is wrong about whose
browser it is — read off the code, not measured, and a window `main` already
had, since an unnamed spawn used to go straight to that resolver. The in-flight
check counts ANY spawn in flight, not just one on this profile, because nothing
narrower is recorded. The named cost: while any spawn is launching, an unnamed
spawn will not adopt a stranded holder of the shared session either; a retry
once the other spawn finishes re-attaches. Two more windows, read off the code
and named in the finding: an adoption in progress and a `close_instance` still
waiting for Chrome to exit are visible to neither the count nor the table, so
a concurrent unnamed spawn in either window keeps the "a live backend of ours
already owns … Stop that backend first" refusal — about our own backend.

**The WIRE description of `spawn_browser` moved**, so `tests/goldens/tool_surface.json`
is regenerated in this change: the `session` documentation now states that a
spawn naming nothing re-attaches too, and that it is never handed a browser this
backend already drives. A caller reading the old text would not know the default
call had gained the guarantee. The golden diff is one tool, one field, a few
lines of prose — no name and no schema — and the tool count is unchanged at 94.

**A test-harness defect came out of the same investigation.** `get_settings()`
is cached, and the `patched_server` fixture imports the server, whose module
body reads `Settings`. So the first test in a process that lists `patched_server`
before `tmp_session_root` cached the UNPATCHED environment, and the shared
session resolved to the suite's fence root instead of the test's temporary one.
The existing F-931 pin had this defect when its file ran alone; it was hidden
in the full lane. Both root fixtures now clear the cache after patching the
environment, because the fixture that makes the cache stale is the one that has
to clear it.

Two messages an operator reads also changed. `profile_lock`'s "could not be
read" sentence now names a pid we actually failed to read, where it reported the
lowest pid in the whole tree — routinely one we had identified perfectly well as
a child, sending the reader after the wrong process. And the re-attach refusal
quotes that sentence instead of opening "a live browser holds that directory
(pid N)", which for an unreadable member asserted both that the pid was a
browser and that we had established anything about it. It then says WHICH of
two things stopped it: no member identifiable as the browser, or TWO browsers
on one profile (Chrome's own singleton did not hold). The second used to read
"none of its processes could be identified" straight after quoting a sentence
that named a live browser.

Full detail and every residual is in
`audit/stage2/finding_F931_unnamed_spawn_skips_reattach_tree_hold.md`.

## 2.1.13

### Added — F-897: a new session can start from an existing one

`spawn_browser` gains **`seed_from`**, and the CLI **`stealthy spawn --session
NAME --from SOURCE`**: when `session` names a session that does not exist yet,
it is created as a copy of `seed_from` instead of a copy of `default`. Leave it
unset and nothing changes — unset means `default`, which is what every session
has always been seeded from, and the two are ONE code path rather than two that
agree today.

```console
stealthy spawn --session work --headed        # log in by hand
stealthy close <instance>
stealthy spawn --session work2 --from work    # already logged in
```

`seed_from` takes a session NAME through the same reader and the same gate as
`session` (`profile_seed.require_name` → `require_allowed`), so a path, a
reserved word (`master`, `master-snapshot`) and a spelling the filesystem folds
onto one of them (`default.`) are all refused there and not by a second
resolver. The refusal says `seed_from`, because a caller told about `session`
goes and edits the wrong argument.

It follows F-896's rules for a name-shaped argument exactly, because it now
shares the code that makes them: **`seed_from=""` means "not given"** and seeds
from `default` like an unset `--from`, while a NON-empty value that is empty
once stripped (`"   "`, `"\t"`) **raises** — with the same sentence `session`
and `user_data_dir` raise, differing only in the field name it opens with. A
drive hidden behind a space (`" C:profile"`) is refused too.

**It applies at CREATION and nowhere else.** For a `session` that already
exists it RAISES, naming where that session was actually seeded from. The two
alternatives were rejected deliberately: a silent no-op tells a caller their
session came from `work` when it did not, and a re-seed overwrites a login
somebody typed by hand.

**It also raises when the target is not a session at all** — a `user_data_dir`
naming a directory outside the session root is opened exactly as it is, so
there is nothing for `seed_from` to apply to and it would have been silently
ignored. Reachable only through the deprecated path spellings
(`--arg user_data_dir=<path>`, `stealthy spawn --profile`), and refused there
rather than dropped.

**Every one of these refusals reaches you as a refusal**, not as
`Failed to spawn browser: …`. A source that is open, a source that does not
exist and a source naming a reserved word used to be raised from inside the
spawn's own error handler and came back labelled as a spawn that had failed —
about a spawn that never started.

**A source that is open in a browser is refused BY NAME, and nothing is created
on disk.** This is the safety argument the feature rests on: a profile copy
answers a file Chrome holds by skipping it with a warning, so copying a live
profile yields a session that looks complete and is missing exactly the logins
that were asked for, with no way to enumerate the gap. The message names the
session and the remedy. `default` is the one exception, and for a mechanical
reason rather than a privilege of the word: the product maintains a separate,
closed, copyable form of it (the seed), so seeding from `default` works whether
or not it is open — at the cost that the copy can be as old as the last time
`default` was closed, which `seed_changed_since` reports. Carrying a login out
of a RUNNING source needs a CDP hand-off rather than a file copy; that is
F-898.

**Per-session seeds are deliberately not built.** Each would cost ~0.47 GB plus
its own refresh trigger, staleness witness and in-use rule — a second copy of
the lifecycle F-892/F-893 spent two findings getting right for one seed, bought
to avoid a refusal whose remedy is closing a window.

**Provenance.** The new session's marker records the source's NAME, so
`spawn_diagnostics.profile_selection.seeded_from` is now any session's name
rather than only `default` — and still a word you can pass straight back as
`session=`. `stealthy spawn` prints the same `seeded from <name> at <when>`
sentence `stealthy profiles` does; both phrase it through
`profile_seed.seed_sentence`, so they cannot drift.

That sentence also stops reporting an **unreadable** source as an unchanged
one. `seed_changed_since` is `None` whenever no login witness can be read in
the recorded source — which a deleted or renamed source guarantees — and until
now that rendered byte-identically to "read it, nothing has moved". It reads
`(source unreadable)` instead: lowercase and parenthetical, because it is a
caveat about what could be read and not the alert `SEED CHANGED SINCE` is.

**Three files were cut to pay for it, because caps ratchet down only.**
`embedded/profile_copy.py` is the new home for copying a Chrome profile
directory — what such a copy leaves behind and what it does about a locked file
— which took `clone_storage.py` from its grandfathered 1054 to under the
1000-LOC default, so its `GRANDFATHER` row is deleted rather than ratcheted.
`cli_render.py` is the new home for the `ls`, `spawn` and `tools` renderings,
which took `cli_call.py` from exactly 1000 to 911. `embedded/profile_source.py`
is the new home for `seed_from` itself — which session a new one is copied
from, and whether there is a new session for that copy to apply to — which took
`profile_seed.py` from 1112 to 917: that module answers what a seed IS and what
a caller may SAY on every spawn, while nothing in the new one runs unless a
caller wrote `seed_from`. All three are internal moves with no behaviour
change.

### Fixed — F-909: two pins raced a wall clock and a loaded Windows runner won

Two tests asserted truthfully about things that had never happened, and both
only on Windows cells under load. No product code changed.

`test_the_adoption_path_goes_through_the_reclaiming_attach` patched the
adoption budget to 250 ms and then spent it on a REAL locked
`browser_pids.json` claim before the attach door was ever reached — measured at
~3 ms locally, but the budget was racing that write as well as the door's own
sleep. When the claim won, nothing was ever opened and the node reported an
open connection that had never existed. The claim is now stubbed (and, for the
first time, ASSERTED — taken, and handed back), the door parks on an
`asyncio.Event` instead of sleeping, the thread pool is warmed before the call,
and reaching the door is its own assertion with its own message. The budget
stays 250 ms: widening it would hide the race rather than remove it.

`test_service_worker_installs_activates_controls_and_unregisters` gated on
`navigator.serviceWorker.ready`, which resolves on an ACTIVE REGISTRATION and
says nothing about whether THIS document is controlled — and the fixture's
worker awaits a network round trip before `clients.claim()`, so the node read
`controller` in that gap. `tests/fixture_routes.py`'s `w16Register` now reports
a distinct `controlled` state, reached by awaiting `controllerchange` with a
re-check of `controller` after arming the listener; the node polls for it.
Nothing sleeps, and a worker that activates but never claims now stops at
`ready`, so the poll's own failure names that state instead of answering with
`uncontrolled`.

Both were reproduced causally first — a stalled claim for one, 1500 ms in front
of `clients.claim()` for the other — and both fixes pass under the same stall
that breaks the old pins.
`audit/stage2/finding_F909_windows_latent_pin_races.md` carries the
measurements.

### Fixed — F-906: a caller's `basicConfig(level=DEBUG)` could route cookies into our logs

`nodriver` writes the **whole raw CDP reply** into its own log text
(`connection.py`:445, DEBUG) and the **whole event message** when a field will
not parse (`connection.py`:451, INFO); `browser.py`:824/:869 log a cookie's name
and value outright, and `websockets` logs the frame underneath (a short one is
printed whole). Cookie names and values ride in all of them.

None of that could reach a handler in any configuration this product ships —
F-902 measured that, and it is re-measured here across backend, proxy,
`--debug` and `STEALTH_MCP_LOG_LEVEL=DEBUG`. But the only thing stopping it was
the log LEVEL, and those loggers carry none of their own, so the level was
**root's to give away**. One `logging.basicConfig(level=DEBUG)` — a test, a
notebook, a caller embedding this backend — gave it away for the whole process:
**measured, both orders**, all four payload lines then reached a root handler
(and so stderr, which for the backend is redirected into `backend-boot.log`, a
durable file), and the INFO one additionally reached Sentry as a breadcrumb,
because `LoggingIntegration`'s breadcrumb handler sits at INFO.

`logging_setup.apply_payload_log_floor()` now holds `nodriver` and `websockets`
at WARNING with an **explicit** level on the family root, set as the first
statement of `configure_logging`. `basicConfig` only ever sets ROOT's level and
`getEffectiveLevel` stops at the first ancestor that has one, so ours wins
whichever way round the two calls happen.

Nothing an operator sees changes: **WARNING is the effective level every
shipped configuration already had**, which is the point — it closes the one door
that was open and no other. nodriver's real diagnostics are untouched
(`connection.py`:483 names the callback and the event *class*, never the
payload), and our own `stealth.*` levels, including `STEALTH_MCP_LOG_LEVEL`, are
not touched at all.

A level rather than a filter or a Sentry `before_breadcrumb`: Sentry patches
`logging.Logger.callHandlers`, which is only reached for a record the level
already admitted, so one mechanism closes all four sinks at once — and
`connection.py`:451 pre-interpolates its payload with `%`, leaving
`record.args` empty, so a filter could only pattern-match text the library is
free to reword.

**It is a floor, not a census**, and what sits above it is named rather than
implied: `element.py`:537/:624/:633 interpolate an element at WARNING, and
nodriver's `Element.__repr__` renders that element's descendant TEXT. That one
needs no `basicConfig` at all and is tracked as **F-907**; raising this floor
over it would silence nodriver's real diagnostics, which is the trade this
change deliberately refuses.

### Fixed — F-907: a page's own form fields and text no longer reach our logs through nodriver

F-906 held `nodriver` at WARNING because everything below that line quotes raw
CDP. **This is the half above it**, and unlike F-906 nothing has to be
misconfigured for it to reach a sink: WARNING is the effective level every
shipped configuration already has.

`nodriver/core/element.py` logs `"could not calculate box model for %s"` with a
live `Element` at **WARNING**, in three places, and `Element.__repr__` renders
the tag, **every attribute as `name="value"`**, and the element's **whole
recursive text content**. So an `<input type=password>`'s `value=`, a `data-*`
carrying a session token and a balance in a `<div>` all went into the line.
`Tab.__repr__` does the same one object up with the tab's URL, query string
included. Measured, an emitted record at that level reaches stderr — which for
the backend is redirected into `backend-boot.log`, a durable file — **and**
Sentry as a breadcrumb on the next event, in the plain shipped backend and
proxy. It needs no handler of anyone's either: in a fresh process the root
logger has none, so the stdlib's own `logging.lastResort` carries a WARNING to
stderr regardless.

**What it is not.** A first reading of this had the three lines firing on every
`click_element` against a `display: none` target. Measured, they do not fire at
all in nodriver 0.47: `Position.center` is a 2-tuple and therefore always
truthy — even for a zero-size box at the origin, `(0.0, 0.0)` — so
`if not center:` cannot open, and the other two paths out of `get_position()`
(a raised `Exception`, or `None`) both leave `mouse_click` before the warning
line. So this ships as insurance and as correctness for any future nodriver
WARNING that renders an object, not as a patch for a live leak; the
reachability premises are pinned, so the day a nodriver bump makes those sites
live, CI says so.

The line still arrives and still names the element; what it loses is every
VALUE and all of its text:

```
could not calculate box model for
  <input attrs=[type, value, data-session-token, class_] children=1>
```

Anything else from nodriver — a `Tab`, a `Connection`, a CDP record — renders as
its type alone, because no half of it has been measured safe. **An exception is
never shaped**, whatever package defined it: its `str()` is a diagnostic, and at
`connection.py`:483 — nodriver's one real WARNING — `exc_info=True` rides beside
it, so every sink that formats a traceback renders the text anyway and shaping
the `%s` would cost only the Sentry breadcrumb its meaning. A
`nodriver.core.connection.ProtocolException` is a nodriver type and the
commonest thing a CDP-touching handler raises, so that line kept reading
`=> Inspected target navigated [code: -32000]` rather than
`=> <nodriver.core.connection.ProtocolException>`.

The rule reads the **argument** and deliberately not the logger's name, so one
of our OWN records carrying a nodriver object is redacted exactly as nodriver's
is — whether a rendering carries page content is a property of the object, not
of the logger it was handed to. Our `stealth.*` sites keep their own redaction
rules (F-869 and its successors); this is the floor under them.

A `logging` **record factory** rather than a filter, because both alternatives
were measured and neither reaches: a `logging.Filter` on the `nodriver` family
root never fires for a `nodriver.core.element` record (filters belong to the
logger a call is made on; only handlers are inherited), and a filter on a
handler is no use in the configuration that leaks, since there we do not own
the handler. A factory sits upstream of handlers, stderr and Sentry alike,
covers loggers created later — including a module a future nodriver adds — and
survives `dictConfig(disable_existing_loggers=True)`. It is keyed on the
argument's **type**, never on the message text, so nodriver may reword these
lines freely; and it chains to any factory already installed. Measured cost:
~350 ns per record for the chained factory call — the price of installing any
factory at all — plus ~80 ns per argument for the scan, against ~1.7 µs to
build a record. Nothing here is on a per-request path; uvicorn access logging
is off.

One thing this does **not** close, and it is now the larger half: `element.py`
:499 raises `Exception("could not find position for %s " % self)` with the same
repr, on the branch that *is* live, and an exception is not a log record — no
logging mechanism reaches it. It is filed as **F-912** rather than left as a
note under a closed finding.

### Fixed — F-908: the same door, from the other end — the SSE transport logged every tool RESULT

F-906 closed what **Chrome said to us**. This closes what **we said back**.
`sse_starlette/sse.py`:362 is `logger.debug("chunk: %s", chunk)`, and for this
backend that chunk is the whole serialised answer to a `tools/call` —
`get_cookies`' jar, `get_page_content`'s HTML, `get_instance_state`'s
localStorage. Measured by driving the real `EventSourceResponse`, not read off
the call:

```
sse_starlette.sse DEBUG chunk: b'event: message\r\ndata: {"jsonrpc":"2.0","id":3,
  "result":{"structuredContent":{"cookies":[{"name":"SID","value":"…"}]}}}'
```

The SSE frame is what carries every answer, because the SDK and FastMCP both
default `json_response` to `False`, nothing here passes it, and an inherited
`FASTMCP_JSON_RESPONSE` cannot reach fastmcp either (F-890 drops the prefix).

**A tool answer has two ends, and both are logged.** The backend logs the SSE
chunk it sends; the **stdio proxy** re-parses the identical bytes and logs the
message — `mcp/client/streamable_http.py`:218 is `logger.debug(f"SSE message:
{message}")`, the whole `JSONRPCResponse`, with :547 as its argument-side twin.
Both processes call `configure_logging`, so capping one end was half a fix:
with `sse_starlette` already held down, the same cookie jar still reached a
root handler in the proxy (measured). So `mcp.client` joins the list too.

It is `mcp.client` and not the `mcp` family: the **server** tree renders
nothing for a request (its whole-message line hands `%s` a `RequestResponder`,
which defines neither `__repr__` nor `__str__`), and capping it would silence
the server SDK's own diagnostics for no gain. It is `mcp.client` and not the
single logger, because a full census of the client package found a **second**
renderer of the same shape in `client/sse.py`.

Identical premise, identical mechanism: these loggers carry no level of their
own, so one caller-side `logging.basicConfig(level=DEBUG)` opened them —
**measured, both orders**. `sse_starlette` and `mcp.client` join
`PAYLOAD_LOG_FAMILIES`, and that is the whole change. WARNING is again the
effective level every shipped configuration
already had, and here the floor costs even less than it did for nodriver:
`sse_starlette` has no call at WARNING or above anywhere in the package, so
there is not one diagnostic for it to stand in front of.

**The families deliberately left OUT are measured too, and pinned**, because
"why is `mcp` not in that list" is the next person's question: `starlette` and
`anyio` log nothing below WARNING at all; `uvicorn`'s whole-ASGI-message logger
replaces bodies with a `<N bytes>` placeholder by construction and logs below
what `basicConfig(DEBUG)` admits; `httpcore`'s body traces carry no return
value, so their message is the trace name; `fastmcp`'s tool-ARGUMENT line is
already shielded by the library's own `FastMCP` root level plus
`propagate=False`; and the `mcp` **server** tree's whole-incoming-message line
renders a `RequestResponder` for a request, while its notification arm — which
does render in full — can carry none of the five client notifications' payload
(enumerated from the SDK's own union, pinned, so a sixth goes RED). Capping the
server family or `fastmcp` wholesale would have silenced those SDKs' own
diagnostics and closed no door.

Two sites a level cannot reach are **recorded rather than fixed**:
`mcp/shared/session.py`:383-384 and :430-432 use module-level
`logging.warning` / `logging.debug`, i.e. the **root** logger, so no family cap
reaches them. :383 is at WARNING, therefore reachable as shipped, carrying
pydantic's middle-truncated `input_value=` echo of a caller's arguments; and
:430-432 renders the **whole message** at WARNING in one line. Both are on
validation-failure paths, both need a different mechanism, and they are named in
`audit/stage2/finding_F908_sse_starlette_logs_tool_result.md` §6 — beside
F-907, the other line this floor sits below.
### Added — F-898: `--from` a session that is still OPEN

F-897 refuses `--from work` while `work`'s browser is running, and it is right
about the mechanism it had: measured on Chrome 153, a file copy of a running
profile carries **zero** cookies — the SQLite jar is held open and skipped — and
nothing can say afterwards what was lost. Since F-888 a named session's browser
survives its backend, so "close it first" stopped being a remedy anyone takes.

A source whose browser **this backend drives** is now seeded anyway: the file
copy runs for everything it can still carry, and the COOKIES are handed over the
two browsers' CDP connections (`Storage.getCookies` → `Storage.setCookies`)
after the new browser launches.

```console
stealthy spawn --session work --headed          # log in by hand — and leave it open
stealthy spawn --session work2 --from work      # already logged in
```

```
instance   : 4f0c…
role       : explicit
profile    : C:\stealth-mcp-browser-sessions\sessions\work2
seeded     : seeded from work at 2026-09-21 14:02
cookies    : 14 handed over from the running source
```

**What it carries is cookies, and the whole jar.** Every kind measured — session,
persistent, `HttpOnly`, `Secure`, `SameSite=None`, `Partitioned`/CHIPS — with
every shared field round-tripping exactly, including a session cookie, which a
file copy can never carry because it is never written to disk. It carries **no**
`localStorage`, `sessionStorage`, IndexedDB, Cache Storage, service-worker
registration or saved passwords, so a site that keeps its token in
`localStorage` will NOT be logged in. And it carries every site the source
session is logged into, not just the one you had in mind — which is what a copy
of a closed session already does.

**`--from default` gets the same hand-off, and that is the case most spawns
take** — an unset `--from` means `default`, so this is `stealthy spawn --session
NAME`. `default` is the session you log in to by hand, its browser normally
stays open, and while it is open its seed is never refreshed — so the copy alone
could be days old. The copy still comes from the seed (a closed, safe copy) and
the live jar is now written on top of it. Two things follow that are worth
stating: a `default` held by a Chrome this backend does NOT drive is copied and
never refused, because the seed exists and is exactly what 2.1.12 promised; and
a machine with no seed yet AND `default` open is now refused by name instead of
silently copying the live directory, which carries no cookies at all. Closing
that window once writes the seed and the refusal is gone for good.

A running NAMED source this backend does NOT drive (another backend's, or a
Chrome nobody here launched) is still refused by name, and the refusal now says
which half is missing: there is no CDP connection of ours to ask for its
cookies.

A hand-off that fails does not fail the spawn — the session exists and works
without the source's cookies, and the answer says
`seeded_via: "copy"` with a shape-only `cookie_handoff_error`.

**No cookie name or value reaches a log line, a message, the returned record or
Sentry** — counts, the CDP method and an exception type only. A cookie name
identifies on its own and a value is the session itself.

Internals: the new `embedded/cookie_handoff.py` is the one home for the jar
transfer and for which profile directories this backend drives; the regenerable
profile trim moved from `clone_storage` to `profile_copy`, beside the list it
reads, which took `clone_storage` from 1000 to 993 lines.

### Fixed — F-912: a hidden password field's value no longer leaves the machine in an error message

`get_element_state` on an element that lays out no box answered with the
element rendered in full — tag, **every attribute as `name="value"`**, and all
of its descendant text:

```
Failed to get element state: could not find position for <input id="pwhidden"
  type="password" value="SECRET-VALUE" style="display:none"></input>
```

That text is nodriver's, not ours: `element.py`:499 raises
`Exception("could not find position for %s " % self)`, and every `except` block
that relays `str(exc)` carries the whole element with it.

**What was new is that the content LEFT THE PROCESS.** `get_element_state`
already returns `attributes` (including `value`), `text` and `text_all` to the
caller on the success path by design — a caller asking for an element's state is
entitled to the field's value, and this changes the SHAPE of a failed call's
error text rather than making the tool more secretive. The exposure is the two
sinks nobody asked for: `click_element` wrote the same rendering to the backend
log at DEBUG (then clicked the element synthetically and succeeded), and the
`ToolError` reached **Sentry** — not dropped as a tool failure, because
`get_element_state` raises it from inside an `except` and `expected_events`'
error-convention rule tolerates only a timeout or a cancellation behind ours.

**It is reachable by three ordinary shapes**, which is what separates this from
F-907's insurance: measured on Chrome 153, `DOM.getContentQuads` answers an
EMPTY LIST — not an error — for a `display:none` element and for an `<option>`
inside a `<select>`, and by construction for a detached node, while
`visibility:hidden`, a zero-size box, an empty inline and
`content-visibility:hidden` all answer one quad and never reach it.

The fix is at the **raise**, which is the one moment the element is still an
OBJECT: `embedded/element_box.py` wraps `Element.get_position` and, for the one
exception type that line produces — the bare builtin `Exception`, keyed on the
TYPE and never on the message, because a library may reword its own sentences —
replaces the text with F-907's shape:

```
The element has no layout box, so its position cannot be read:
<input attrs=[type, value, data-session-token] children=1>.
display:none, an <option> and a detached node all render nothing.
```

Redacting is not silencing: which control had no box is the whole diagnostic
value of the line, and the new `ElementBoxError` names a condition a bare
`Exception` named not at all. Everything that is **not** that exact type passes
through untouched — a `ProtocolException` keeps Chrome's own words, an
`AttributeError` still reaches `mouse_click`'s handler, a cancellation still
cancels. The replacement is raised OUTSIDE the `except` block rather than with
`raise … from None`: both keep nodriver's message out of a traceback and out of
Sentry's chain (every reader measured honours `__suppress_context__`), but
leaving the handler first makes the `__context__` ABSENT rather than suppressed,
which nothing downstream can opt out of. One shaper — F-907's
`logging_setup._shape` — and no second one; no change to any of the three call
sites, because all three are correct once what they relay is shape-only.
Measured cost: +0.113 µs per `get_position`, against 430.9 µs median for the
same call over real CDP.

### Fixed — F-911: the MCP SDK logged a caller's arguments on the ROOT logger, where no floor could reach them

The two sites F-908 recorded and could not fix. `mcp/shared/session.py` logs
with the module-level `logging.warning` / `logging.debug` **functions**, so its
records are the **root logger's** — and both mechanisms this file owns miss
them structurally, not narrowly:

* a record on `root` has no family to name, so `PAYLOAD_LOG_FAMILIES` is inert
  however that tuple grows, and "cap root" is not the missing entry — root's
  level is the caller's, and lowering it silences the process;
* every one of the lines is an **f-string**, so the payload is already inside
  `record.msg` with `record.args` empty, which is what F-907's argument rule
  reads.

```
root WARNING session.py:383  Failed to validate request: 31 validation errors …
  input_value={'tok': '…'}, input_type=dict          ← the caller's own arguments
root WARNING session.py:430  Failed to validate notification: … Message was:
  method='notifications/…' params={'tok': '…'}       ← the whole message, untruncated
```

**Two of the three are at WARNING, so this needed no `basicConfig` from
anybody** — it was live in the plain shipped backend and the plain shipped
proxy. And the SDK arranges its own sink: `logging.warning` at module level
calls `logging.basicConfig()` when root has no handlers, so the first such line
installs a stderr `StreamHandler` on our root — and the backend's stderr is
`backend-boot.log`, a durable file. At WARNING they are Sentry breadcrumbs on
the next event too.

The fix is a **second rule in the one record factory** F-907 already installs,
with its table and matching in a new leaf, `embedded/payload_log_sites.py`
(extracted rather than inlined because the addition crossed `logging_setup`'s
1000-LOC budget, which ratchets down only): a record MADE BY a
payload-rendering third-party module has its rendered text withheld and keeps
everything else —
`<mcp/shared/session.py:430 message withheld: 1847 chars>`. The record still
arrives, on the same logger, at the same level, naming the line that fired,
which is the whole of what makes it actionable.

**The unit is the MODULE and the key is `record.pathname`.** Not the message
text, which the library may reword (F-906's rule). Not the line number, the
least stable thing in a dependency — a rule keyed on 383/384/430 goes silently
inert on the next release. A file path is what F-906's family root is, one
level finer, and when the module stops existing the entry is inert and
**visible**, because the pins read the installed SDK's source.

A root `logging.Filter` *would* have worked here — unlike F-907's case, the
call is on root, so `Logger.handle` consults root's own filters. It is declined
on convention 4: a second mechanism answering one question, one import from the
first, covering strictly less. No `before_breadcrumb` either, and that is
measured rather than argued — `makeRecord` runs upstream of
`Logger.callHandlers`, the one method `LoggingIntegration` patches, so the
breadcrumb is built from an already-withheld record. Both halves of that
premise are pinned.

Scope is `mcp/shared/session.py` alone, from an AST census of all 206 logging
calls in the package (11 on root): `client/session_group.py`'s three root
WARNINGs are real but this tree never constructs a `ClientSessionGroup`, and
`server/sse.py`:193 carries a session id.

One site is **recorded rather than fixed, and it is filed as F-913**, because it
is sharper than either of F-908's: `mcp/client/streamable_http.py`:240
`logger.exception("Error parsing SSE message")` has a static message and no
args, so neither rule sees anything — but its `exc_info` carries a pydantic
`ValidationError` whose `input_value=` echoes the **SSE data**, i.e. a tool
result on the proxy leg (`:394` and `:574` are the same shape on the other
legs). It is at ERROR, so F-908's floor does not reach it and Sentry ships it as
a full **event**. It needs a third mechanism — what a validation error may say
about its input — so it gets a number rather than a residual nobody picks up:
`audit/stage2/finding_F913_validation_error_echoes_tool_result.md`, cross-linked
from `audit/stage2/finding_F911_root_logger_tool_payload.md` §6.

### Fixed — F-910: closing a session could lose the login you just made

`close_instance` sent Chrome the graceful `Browser.close` and then terminated
it **immediately** — and `Browser.close` is the START of Chrome's shutdown, not
the end of it. The shutdown is what writes the cookie store, so the terminate
landed mid-flush and a `max-age` cookie set shortly before the close could be
gone when the session was re-opened. Measured: **Chrome's process was still
`running` at the kill site on 20 closes out of 20**, exiting on its own
0.129–0.165 s later; the cookie was lost about once in thirty closes on an idle
machine and on both Windows CI runs that saw it on 2026-09-21, across two
unrelated branches and on the same Chrome build as the green run before them.

Now the browser gets a bounded grace to leave on its own before anything kills
it — `embedded/process_exit.py`, the new one home for ending a browser's
process, which also took in the terminate → kill → SIGTERM ladder so the wait
and the kill it gates sit together. The grace is `EXIT_GRACE_SECONDS` = 5.0,
~30× the slowest exit measured, and it is a ceiling rather than a wait: a
browser that has already gone costs one process read. A **wedged** Chrome makes
one close up to 5 s slower and is then killed exactly as it was before. No
knob, no platform branch; `browser_manager.py`'s LOC cap ratchets 1485 → 1452.

`close_instance` also writes one close-diagnostics line saying whether Chrome
left unaided and how long it took, so a post-mortem can read it.

**The seed a new session is copied from is the same fix's blast radius.**
Closing the `default` session refreshes that seed from the profile the close
has just finished with, so a truncated shutdown is a truncated seed, inherited
by every session created afterwards. Both halves are pinned against a
redirected session root with a synthetic profile: the refreshed seed carries
the cookie set before the close, and the copy skips no locked file.

**And the refresh now REPORTS.** `close_instance` answers a record rather than
a bare boolean — `closed`, plus `seed_refreshed` (`True` refreshed, `False`
refused with `seed_error` in the words the refresh itself produces, `None` for
a close that owed no refresh). The refusal used to go into a dict the tool
discarded one line after building it, which is precisely why a seed that had
stopped moving would have been invisible from outside the process. Its schema
is declared in `tests/goldens/tool_surface.json`, so that SOFT golden moves
here deliberately; `stealthy close` prints the refusal, and a record being
always truthy is why that verb no longer says "closed" for a close that failed.

**The wait does not reap.** On POSIX a browser we launched is a child asyncio
is already waiting on, and a second `waitpid` would make asyncio report
`returncode 255` for a browser that exited cleanly — so the grace polls and
treats a zombie as exited, leaving asyncio its reap. Linux and macOS execute
this code for the first time on the gate; the finding says which claims they
are the first to check.

**Attribution, measured rather than assumed.** The CI node
(`test_storage_and_cookies_survive_one_profile_and_no_other`) spawns into the
suite's own fenced session root, whose profiles carry real cookie databases —
so the 18-byte placeholder stores found in the `tmp_session_root` fixture are
absent from its chain and cannot be the cause. The node passes 10× on this fix
and fails 5× out of 5 — with the fix in place — the moment the graceful close
is suppressed, in the CI failure's own words. That fixture is fixed anyway
(`tests/conftest.py` now writes real empty SQLite databases, pinned in
`tests/test_profile_seed_truth.py`): a real browser opened on an unreadable
store keeps its cookie jar in memory, which manufactures this finding's symptom
out of nothing.

Known gaps and the one defect these pins caught in the fix itself are in
`audit/stage2/finding_F910_cookie_lost_on_close.md` §5.1 and §7.
### Fixed — F-904: importing `__main__` by name started a backend

`src/stealth_chrome_devtools_mcp/__main__.py` was three lines and the third was a
bare `main()` — no `if __name__ == "__main__":` guard. `python -m
stealth_chrome_devtools_mcp` works either way (it runs the module as `__main__`
regardless), but anything that imports the module BY NAME —
`importlib.import_module`, `pkgutil.walk_packages` walking the package, a stray
`import stealth_chrome_devtools_mcp.__main__` — ran `main()` as an ordinary import
side effect. `main()` cold-starts a real backend into the operator's
`~/.stealth-mcp`; measured on 2026-09-21 from nothing more than an import (proxy
pid 188108 → backend pid 189088, port 64986), by F-903's own census probe. Fixed
with the guard the module always should have had.

`tests/test_package_entrypoints.py` pins both directions — importing by name is
inert, and `runpy.run_module(..., run_name="__main__")`, the same mechanism
`python -m` uses, still reaches `main()` — plus an end-to-end child process, and
the rule that generalises the defect: **no module body in this package may CALL
anything**, checked by AST over the whole package with one named allowance
(`tool_runtime`'s `cdp_transport.install()`). That rule replaced a deny-list in
F-903's test fence: a deny-list protects against the module someone remembered.

Nothing depended on the import-time execution, and each route was checked rather
than assumed: the three console scripts point at `server:main` / `cli:main` and
never touch this file, `server.py`'s `runpy` load takes `embedded/server.py`
rather than the package `__main__`, and the backend's own `-m …` argv *is* the
`-m` route.

A second defect on the same entry point was found while fixing this one, and is
the next entry: **asking for help cold-started a backend** (F-905).


### Fixed — F-905: `--help` cold-started a backend instead of printing help

`python -m stealth_chrome_devtools_mcp --help` (and `-h`, and
`--list-sections`) did not print anything. Each started a real backend in
`~/.stealth-mcp` and then ran an stdio proxy against it until the operator
interrupted — and on a machine with a stale record, `ensure_server_running` can
evict as well as adopt. Typing `--help` is not consent for any of that.

`server.main` is a shim that decides one thing from three flags — stdio proxy,
or `runpy` the real backend — and its `add_help=False` + `parse_known_args` are
deliberate: every other argument belongs to `embedded/server.py`'s full parser,
reached through the `runpy` load, and an `add_help=True` here would answer with
the shim's three-flag usage and hide the real interface. The pass-through is the
design; the defect was what the help request passed through INTO, since the
default `--transport stdio` carried it into the proxy branch.

Fixed by routing the request to the branch that can answer it, keyed on the
request alone — an ordinary stdio start, an `--transport http` start, a
`--standalone` start and the backend's own `-m …` argv are byte-identical to
2.1.12's, and a pin exists for that specifically, because "route help to runpy"
has a lazy implementation that would delete the stdio proxy. `--help` now
prints the backend's real usage and `--list-sections` its section table, both
exiting 0 with nothing started.

The set is **answer-and-exit**, not "help": it is every flag
`build_arg_parser()` handles by printing and exiting before a port is bound.
`--list-sections` ("List all available tool sections and exit") was the sibling
the first pass left behind and is measured in the same tripwire;
`--minimal`/`--debug`/`--xpool-safe` are deliberately outside it, because they
configure a backend that then serves. Found while writing F-903's entrypoint
pin; the finding is
`audit/stage2/finding_F905_help_cold_starts_a_backend.md`.

### Fixed — F-903: the test suite could cold-start a real backend into the operator's state dir

**The fence in this entry is tests-only** (the product half is the entry above).

`tests/conftest.py` redirected the clone output dir and the browser-session root
and nothing else. The third root — `~/.stealth-mcp`, the one that owns a live
PROCESS — was never fenced, so every fence was per-file: ~30 test files each
carried their own `isolated_state` copy and the files with none were safe by
which collaborator a node happened to mock. Two measured consequences, three
days apart: a hermetic node drove the proxy's heal path into the real
`ensure_server_running` and cold-started a backend (pid 55240, port 21770) into
the operator's live record; and this finding's own census probe imported
`stealth_chrome_devtools_mcp.__main__` — three lines, the third a bare `main()`
— which started a stdio proxy and cold-started another (pid 189088, port 64986).
Neither was worse only because F-886 refuses to evict a backend holding live
browsers; before 2.1.9 the same route terminated one.

**The browser-session root was reachable too** — the operator's `master` profile
and every named session copied from it. `conftest.py` redirected it with
`os.environ.setdefault`, which cannot tell the release gate redirecting the
suite from the operator's own root arriving in an INHERITED environment, and on
Windows the product default is the hardcoded `C:\stealth-mcp-browser-sessions`
regardless. The residue is still on the machine that found this:
`e2e-warmup`, `ci-warmup`, `ci-cycle-0/1/2`, `tree-kill-test`,
`integration-test-profile` and `ci-basic-test` sitting in the real `sessions/`
beside 87 real ones.

The fence has one home (`tests/operator_fence.py`) and one caller
(`tests/conftest.py`, at import time, because an autouse function-scoped fixture
is ordered after the E2E modules' module-scoped `_warmup`, which both starts a
backend and resolves the session root during module setup). Both roots live in
one module because they share ONE filesystem tripwire. Four parts: the session
root FORCED rather than `setdefault`-ed, with the three derived env names
(`BROWSER_MASTER_USER_DATA_DIR`, `BROWSER_PROFILE_CLONE_ROOT`,
`BROWSER_MASTER_SNAPSHOT_DIR`) cleared so they derive from it; the ten
state-dir bindings across five modules re-pointed at a per-process tmp root
(four modules FROM-import the path, so one `setattr` reaches none of the others;
pydantic's `model_config["env_file"]` needs its own, or a hermetic run absorbs
the operator's `.env`); a tripwire on every filesystem door the PRODUCT goes
through, raising a `BaseException` — the product is fail-open by design, so an
`Exception` is swallowed at the first handler; and a kill guard on
`psutil.Process.terminate`/`kill`/`send_signal` and `os.kill`, refusing a pid
the real record names. Bindings are measured by a probe, not grepped, and that
probe is a pin, so a new derived path — including one a module-level singleton
captured on itself — fails a test instead of escaping.

The tripwire is deliberately **not** claimed to be every filesystem primitive,
because it is not and cannot be: `shutil.copy2`'s Win32 fast path, `Path.glob`'s
import-bound `scandir`, `os.chmod`/`link`/`symlink`, `sqlite3`, subprocesses and
any fd opened before the fence installs all reach a designated root without
raising. The REDIRECT covers those; the tripwire is the backstop for what the
redirect misses. The roots are designated by every spelling Windows answers to
for them (realpath, 8.3 short name, `\\?\`), resolved once at install so the hot
path stays on `normpath`; a junction used mid-path in a TARGET is still a
spelling no root string is a prefix of, and is named as a residual.

Two deliberate asymmetries. The state dir forbids WRITES only — 
`release_gate_harness._reserved_ports()` must read the operator's own
`server.json` through `Path.home()` so an isolated backend never binds a port a
LIVE backend holds — while the session root forbids READS as well, because
nothing in the harness reads a profile and copying one is how a test would take
the operator's logged-in cookies into a clone. And `HOME` is deliberately not
redirected: it would have created the port collision the fence exists to
prevent, and would not have fenced the session root on Windows at all.

Per-file `isolated_state` fixtures are kept, not deleted: they give each NODE a
clean record while the fence gives the SESSION one directory — per-test
isolation and operator safety are different questions.

## 2.1.12

### Fixed — F-901: a profile request can no longer name the directory profiles live in

`user_data_dir="."` opened the **clone root** — the directory that holds every
session — and `user_data_dir=".."` opened the **browser-session root**, which
holds that plus the shared profile and its seed. `"./"`, `".\"` and `"..."`
reached the clone root too (Windows folds those components away), and an
absolute path to either root was honoured as though it were a profile. Chrome
was then handed the storage as its own user-data-dir and wrote its profile
files in among every session's.

`anchor` had an `inside(...)` check, but it decides WHICH root to anchor under
— it was never a guard on the answer, and `Path("..").name` is `""`, so no
refusal could see one of these either. A relative request now lands on the
normalised path and must be strictly INSIDE the clone root; the clone root and
the browser-session root are refused through either spelling; and both refusals
name what to pass instead.

Unchanged: every ordinary request (`acme`, `sessions/acme`, `default`, any
other absolute path) lands exactly where it did, and an absolute path is still
returned byte-for-byte. `sub/../acme` is accepted and canonicalised to
`sessions/acme` — the directory it already meant — rather than refused.
`session=` refused all of these before and still does: a session is a name.

**A session directory that is a symlink or a junction to storage elsewhere
still opens**, through either spelling. The walk test reads the path the caller
composed and never where it resolves to, precisely so that configuration keeps
working; the two roots are still compared by resolving, which is what catches a
link pointing AT one. And a refusal that reached a directory through a link now
names the directory it really opens, instead of naming a path inside the clone
root while explaining that it is the clone root.

### Changed — F-896: sessions have a name, and it is never "master"

`spawn_browser` gains **`session`**, the one documented way to ask for a
profile: `spawn_browser(session="acme")`. `user_data_dir` stays as a deprecated
alias and **resolves to the same request** rather than running beside it — one
normalizer (`profile_seed.profile_request`) reads both and answers a single
value, so nothing downstream can develop two opinions about which spelling
wins. Passing both with **different** values raises instead of applying a
precedence you cannot see; passing both with the same value is fine.

`session` takes a NAME and refuses a path — "a session named
`C:\Users\me\profile`" is not a sentence — and says where the path door is:
`user_data_dir`, or `stealthy call spawn_browser --arg user_data_dir=<path>`.

Whitespace around a NAME is not part of it through either spelling, while a
PATH keeps its own characters. A non-empty value that is empty once stripped
(`"   "`, `"\t"`) now **raises** through either spelling instead of being
honoured as a profile request: on Windows `user_data_dir="   "` resolved to the
clone root itself — the directory that holds every session — so it was never
a profile anyone meant. An **empty string is unchanged and still means "not
given"** through either spelling, so a client that sends `""` for an optional
argument gets the ordinary unnamed spawn exactly as it does today.

**`default` is now a session you can open.** F-894 reserved the word as a
refusal, explicitly as a placeholder for this release; it now MEANS the shared
profile every session is seeded from and the one a human logs in to.
`session="default"` and `user_data_dir="default"` both select it, by the same
door an absolute path to it already used, so nothing about which directory an
unnamed spawn picks has changed. It stays reserved in the sense that matters:
it names exactly one directory, so `sessions/default` and any other RELATIVE
spelling that would create a second one under the same word is refused —
including one the filesystem would fold onto it, since Windows strips a
trailing dot or space from a path component and `session="default."` otherwise
lands in `sessions/default`. F-894's trap does not get to come back one
separator away from the word we now teach. `master` and `master-snapshot` stay
refused outright.

A directory of your own whose name simply ends in `default` is **not** affected:
an absolute path is opened as it always was — Chrome's own per-profile folder is
called `Default` — and an existing `sessions/default` from before this release
keeps its contents and stays openable by its absolute path, exactly as RUNBOOK's
recovery paragraph says.

**The words "master" and "snapshot" are retired from every user-facing string**
— tool and parameter descriptions, CLI help and output, error messages, and the
`spawn_diagnostics.profile_selection` payload. What moved, and what it is now:

| was | is |
|---|---|
| `profile_role: "master"` | `profile_role: "default"` |
| `snapshot_dir` / `snapshot_refreshed` / `snapshot_reason` / `snapshot_error` | `seed_dir` / `seed_refreshed` / `seed_reason` / `seed_error` |
| `master_snapshot_path` | `seed_path` |
| `snapshot_error: "master-in-use"` / `"snapshot-in-use"` | `"default-in-use"` / `"seed-in-use"` |
| `clone_source: "master-snapshot"` / `"live-master-fallback"` | `"default-seed"` / `"live-default-fallback"` |
| `source_kind: "explicit-master-snapshot"` / `"explicit-master"` | `"explicit-default-seed"` / `"explicit-default"` |
| `seeded_from: "master-snapshot"` / `"master"` | `seeded_from: "default"` — one name, and one you can pass to `session=` |
| `stealthy profiles` roles `master` / `snapshot` | `default` / `default-seed` |

The old keys are **not** kept readable beside the new ones: the payload is
rebuilt on every spawn and has no persisted or cross-version consumer, so a
duplicate key would be two spellings of one fact bought for nothing.

**What did not move:** the directories are still `master` and `master-snapshot`
on disk, and `BROWSER_MASTER_USER_DATA_DIR` / `BROWSER_MASTER_SNAPSHOT_DIR` are
still their env vars. Renaming either would migrate every existing
installation's profiles or break every existing `.env`, for a word that appears
in a path an operator reads and never types. Clone markers already on disk keep
their old `source_kind`, and are still read correctly.

**CLI.** `stealthy spawn --session NAME`. `--profile` still works for one
release but is undocumented (`--help` does not list it) and prints a line on
stderr naming its replacement; it will be removed. A path stays reachable
through `stealthy call`.

### Fixed — F-899: adopted instances leaked between test files through a process-global store

`in_memory_storage` is a module-level singleton: one per backend process in
production, one per pytest SESSION in a test run. `browser_reattach`'s adoption
pass and `BrowserManager`'s spawn both write it, and both bind it by value at
import time, so `patched_server(in_memory_storage=FakeStorage())` never reached
them. `tests/test_browser_reattach.py` therefore left `i-kept` and `i-held`
behind, and `list_instances` — which merges the manager's instances with this
store — reported them to a later file as `source: "stored"` rows. Running
`test_browser_reattach.py` and `test_tool_failure_visibility.py` together failed 2
of 104; each alone was green. The full lane was green only because
`test_mcp_protocol_surface.py` sorts between them and boots the real transport
unpatched, so `app_lifespan`'s shutdown ran `clear_all()` on the real singleton in
passing.

`tests/conftest.py` grows an autouse `_in_memory_storage_hygiene` that restores
the store after every test, a sibling of the `_stealth_logger_hygiene` fixture
above it, and `tests/test_in_memory_storage_isolation.py` pins it with a two-node
pair that no collection order can mask.

### Fixed — F-899: a cancelled `close_instance` left a permanent ghost row in `list_instances`

Found while reviewing the above, in the same subject. `BrowserManager.close_instance`
popped `_instances` in Phase 1 but removed the in-memory-storage entry in Phase 4,
inside a `try` whose handler is `except Exception` — which an
`asyncio.CancelledError` walks straight past, because it is a `BaseException`. Six
awaits separate the two, and the `close_instance` tool body carries no CDP timeout,
so a client disconnecting mid-close cancelled the request task in that window and
left the manager without the instance and the store with its entry. `list_instances`
then reported it as a `source: "stored"` record — about a browser already being torn
down — for the life of the backend, since only lifespan shutdown clears the store.

The removal now happens in Phase 1, under the same lock and with no `await` between
it and the pop, so the window is closed rather than narrowed. The cancellation still
propagates. `close_instance` keeps exactly one removal site and
`browser_manager.py` stays at its 1485-LOC cap.

### Fixed — F-900: the proxy bridge's inherited read timeout silently dropped its event stream

The stdio proxy's bridge opened `streamablehttp_client(url)` — the mcp SDK's
deprecated client, with no arguments — so it inherited
`Timeout(connect=30, read=300, ...)`. A `read` deadline is a deadline on being
IDLE: the standing GET event stream carries nothing while a session is quiet and
the backend sends no SSE keepalive, so the stream timed out, was retried the
SDK's two times, and was then abandoned for good at DEBUG after ~601 s of quiet.
That is exactly the discriminator F-862's session sweep uses to decide a client
has gone, whose docstring promises a live proxy idle for hours is never touched —
so after ~15 min of continuous idleness a healthy session was reaped. The next
tool call is answered `Session terminated`, and it does not recover: the SDK
answers a 404 by pushing that JSON-RPC error into the read stream and returning
without raising, without closing the stream and without clearing the dead
session id, so the bridge never ends, nothing heals or re-bridges, and every
later call in that Claude Code session answers the same error until the client
is restarted.

The bridge now uses `streamable_http_client` (no more `DeprecationWarning` from
our own call sites, pinned by AST) through `backend_client.http_client`, the one
transport seam, with `BRIDGE_READ_TIMEOUT = None`. What bounds a bridge is left
where it already lives: the F-820 watchdog, `proxy_selfheal`, and each tool
call's own CDP budget. Measured against a real loopback socket: a bounded read
opens the stream twice and then loses it; the new policy holds one.

### Fixed — F-902: reading a cookie no longer kills the tab (CRITICAL)

On **Chrome 153**, `get_cookies` on a page holding a single cookie never
returned AND left that tab's CDP connection dead: every later call hung to its
own deadline and reported *"the browser may have crashed or the connection
dropped"* about a browser that was fine. `get_instance_state` and
`clear_cookies(url=…)` did the same, because both read the cookie jar — the
first is the widest, since it is the tool you call to find out whether anything
is wrong, and on any logged-in page it degraded and then killed the tab it was
asked about.

Chrome 153 stopped sending `Network.Cookie.sameParty` (the removed First-Party
Sets field), and it is the ONLY field it stopped sending — measured off a raw
websocket. nodriver 0.47's generated `Cookie.from_json` reads it
unconditionally, and `Connection._listener` guards its EVENT path but not its
RESULT path, so the `KeyError` ended the listener: the one task that resolves
every future on that connection. This is F-883's failure shape reached by a
parse error rather than a cancellation, so `cdp_transport`'s shield did nothing
for it.

`cdp_transport`'s sentence widens from "awaiting a CDP reply must never be able
to cancel it" to **"DELIVERING a CDP reply must not be able to kill the
listener"**, and gains two halves beside the existing shield:
`Transaction.__call__` now completes the
one unreadable transaction with an error instead of propagating into the
listener — so that command fails, every other pending call still resolves, and
the connection lives — and `Cookie.from_json` supplies retired fields from a
NAMED table carrying its measurement. The first is the general rule (nodriver
0.47 has **1199** unconditional required field reads across its generated
classes; cookies are simply the one Chrome retired first); the second is what
makes `get_cookies` actually work rather than merely fail honestly. Both are
deleted by the nodriver bump that fixes either, and the docstring says which.

**Cookie names and values no longer reach the error path.** nodriver's own
re-raise interpolates the whole reply into its message, so the exception that
killed the listener carried every cookie name and value on the page, and it
escaped as an unretrieved task exception — the asyncio handler, the durable log
and Sentry at once. The replacement reports shape only: the CDP method, the
exception type, the reply's field count, and the missing protocol field when
that is provably all the failure named. Pinned, hermetically and against a real
browser.

Two named limits. `Cookie.to_json` still writes the field, so a cookie read on
Chrome 153 reports `sameParty: false` — a value Chrome never sent. It is
synthesised, `False` is what it meant for every cookie outside a First-Party
Set, and the feature no longer exists. And "delivering" is the exact scope: two
raises upstream of any `Transaction` — `json.loads` and the `mapper.pop` for an
unknown id — still end the listener, are unreachable from this seam (nodriver's
`Connection` metaclass refuses every class-level assignment) and are unreachable
from a real Chrome. Both are named in the module docstring and the finding
rather than covered by a wider claim.

## 2.1.11

### Fixed — F-892: the snapshot staleness witness stated a file Chrome stopped writing in v96

`_snapshot_needs_refresh` decided whether the master snapshot was behind the
master by stating `Default/Cookies`, `Default/Login Data` and `Default/Web
Data`. Chrome moved the cookie jar to `Default/Network/` in version 96.
Measured 2026-09-20 on this machine's live master profile and its snapshot:
`Default/Cookies` is **absent from both** while `Default/Network/Cookies` is
524,288 B. So a login that writes only cookies — Google SSO, Amazon Seller
Central, any SPA that never offers to save a password — never made the snapshot
look stale, and the `pre-clone-stale` refresh depended entirely on `Login Data`
(only when Chrome saves a password) or `Web Data` (autofill). For the most
common login shape the trigger was dead.

The list is now `profile_seed.LOGIN_WITNESSES`, led by the current cookie jar
with the pre-96 path kept beside it, and it is spelled in exactly one place —
not even a docstring may repeat it, which a pin enforces, because a stale prose
copy is how the original claim survived. The pin's fixture is built from the
measured layout of a real Chrome profile, never from our own copier's output.

### Fixed — F-893: a snapshot refresh that copied nothing reported success

`_copy_profile_tree` returned early when the TARGET directory was held by a live
browser, and `_refresh_master_snapshot_if_safe` then set
`snapshot_refreshed: True` regardless — so callers were told the seed carried
the master's logins when not one byte had moved. Refusing is right; reporting
it as a refresh is not.

The precondition was live: measured 2026-09-20, a Chrome had been running on
`master-snapshot` itself, and the residue it left is unambiguous — the
snapshot's `Default/Network/Cookies` is 7 s **newer** than the master's and its
`Local State` is 133,607 B against the master's 90,406, which `shutil.copy2`
from that master cannot produce. `_copy_profile_tree` now reports the refusal
and the refresh answers `snapshot_refreshed: False` with
`snapshot_error: "snapshot-in-use"`. The existing `"master-in-use"` arm is
unchanged.

### Fixed — F-894: `user_data_dir="master"` silently opened a different profile

A bare relative name is anchored under the clone root, so `"master"` resolved to
`<root>/sessions/master`, not `<root>/master`, and was created as a fresh clone.
Measured: that directory exists, 0.46 GB, marker `explicit-master-snapshot`,
created 2026-09-11 — someone asked for the master profile by its documented name
and got a nine-day-old copy, with no warning.

`master`, `master-snapshot` and `default` are now reserved names and raise
`ToolError` naming the word, before anything is created and in front of F-871's
`<name>-2` walk so a reserved name can never come back as `master-2`. The
snapshot PATH is refused too — a browser driven there writes into the seed every
later session copies from, which is how F-893's precondition arose. The master
by absolute path is deliberately still allowed and now selects the master ROLE,
which is what makes `close_instance` refresh the snapshot afterwards.

The refusal is asked at the SPAWN, before F-888's re-attach, not only inside the
resolver. `browser_reattach.adopt_held_profile` runs in front of profile
selection and matches the requested directory against live browsers, so an
absolute snapshot path **with a browser on it** — the exact state F-893 is about
— was re-attached to and the resolver never saw the request. One rule, two sites
that ask it; it is a path decision plus one `Path.resolve` and one `exists()`, so
asking twice costs two stats.

That refusal also runs AHEAD of the headed-visibility guard (F-808). Both are
pre-flight and neither has a side effect, so the order decides only which message
a caller gets when both apply — and on a host with no desktop (every Linux CI
cell, and any backend started outside a desktop session) the headed guard used to
answer first, so a reserved `user_data_dir` came back as "this context cannot
display a window" and the reservation was unreachable through the tool. A
reserved path is refused on every machine there is; "no desktop here" is a fact
about one backend, and answering with it sends a caller after a display they do
not need.

**If you already have a session directory named `master`, `master-snapshot` or
`default`** (one exists on the machine this was measured on, 0.46 GB), nothing is
deleted or hidden: it is still listed by `profiles` and still openable by its
**absolute path**, or rename it to a name that is not reserved. The refusal
message says so when such a directory exists. RUNBOOK's "Disk filling up" carries
the one-time job.

A drive-qualified path that is not absolute (`C:foo`, what a Windows absolute
path becomes once a lenient string layer has eaten its backslashes) is refused
as well. That is not a hypothetical: it reproduces, exactly,
`sessions/stealth-mcp-browser-sessionssessionsstealth-chrome-devtools-mcp-f876e3d7f2ec`
(0.35 GB) — `Path.is_absolute()` is False for a drive-relative path, so the
resolver anchored a fully qualified path as a bare session name. **On every
platform**: a drive is a Windows concept (`PurePosixPath("C:foo").drive` is
`""`, measured), so the first cut of this rule read the host's flavour and let
the identical string through on Linux and macOS. The drive is now read through
`PureWindowsPath` while "would this be anchored rather than opened" stays on the
native flavour the resolver anchors with — one rule, same answer everywhere, and
`anchor` keeps its one home.

### Added — F-895: sessions now say which seed they came from, and whether it has moved on

The clone marker gains `seeded_from` (the seed by name) and `seeded_at`, written
beside the three legacy keys so a 2.1.10 reader still finds what it looks for.
`spawn_diagnostics.profile_selection` and `stealth-chrome-devtools profiles`
both report those plus `seed_changed_since`, computed from F-892's witness list
— the same one, never a second. A marker carrying neither key reads
`seeded_from: "unknown"` with `seed_changed_since: None`, and `created_at` is
deliberately not substituted for `seeded_at`: when a directory was made is not a
claim about which seed it was made from, and the whole point is that a profile
frozen since August must not read as up to date. Sizes, mtimes, roles and a seed
name only — no profile content is read, printed or logged.

### Removed — a documented refresh window that never ran

`clone_storage._clone_needs_refresh` and `_profile_refresh_days` had no callers
anywhere in the tree, and the first carried a second spelling of the clone
marker's filename — breaking the one-home claim inside the commit that made it.
Both are deleted and the marker name joins the grep pin. The
`BROWSER_PROFILE_REFRESH_DAYS` **setting keeps its field**, because `Settings` is
`extra="forbid"` and a `.env` naming a field the model no longer has crashes at
startup — but nothing presents it as live any more: README calls it inert instead
of claiming it refreshes copies after N days, `.env.example` comments it out with
the reason, the two shipped example configs no longer set it, and the field
itself carries the reason. If you have `BROWSER_PROFILE_REFRESH_DAYS` in your own
`.env` or client config it still loads and still does nothing; you can drop it.

### Changed — the seed's own subject has one home

New leaf `embedded/profile_seed.py`: the clone marker (its name, schema, read,
write and the auto/named verdicts), the login witnesses, and where a
`user_data_dir` request lands plus which directories a caller may not name.
`clone_storage.py` keeps a wrapper per name the suite and the CLI call, and its
LOC budget **ratchets down** 1055 → 1054 — the extraction is what paid for these
four fixes rather than a raised cap.

### Fixed — CLAUDE.md's glossary taught a parameter that raises

The "browser session / named session" row said `spawn_browser(session_name=…)`.
There is no such parameter and never has been; it is `user_data_dir`.

### Added — F-891: `stealthy`, one CLI that can also drive the backend's tools

Nothing in a shell could call a tool on the running backend. On 2026-09-19,
recovering a stranded Seller Central login therefore cost a hand-written 40-line
MCP stdio client (`reattach_seller_central.py`) whose only job was to invoke
`spawn_browser(user_data_dir=…)` — a script that had to know the protocol, the
result shape and how to start a proxy, to make one call the product already
supports.

The ops CLI gains six verbs and a new name. `stealthy` and
`stealth-chrome-devtools` are **one CLI under two names** — the same `cli:main`,
one parser, one `_DISPATCH` — and help text names whichever you typed. The
existing verbs are unchanged.

- `stealthy call <tool> [--arg k=v ...] [--json '<object>']` reaches **any** tool.
  There is no per-tool argparse mirror: the tool's own schema on the backend is
  the validation, so a 95th tool is callable the day it is registered and the
  tool count stays derived. `--arg` values are JSON when they parse
  (`headless=false`, `browser_args=["--x"]`) and strings when they do not
  (`C:\Users\me\profile`), split on the first `=` so a query string survives.
- `stealthy ls` / `nav` / `close` / `spawn` are sugar over `list_instances`,
  `navigate`, `close_instance` and `spawn_browser`; instance ids resolve by
  unique prefix, and an ambiguous one names every match instead of picking.
- `stealthy spawn --profile <name-or-path>` is the stranded-login recipe as one
  command, and prints `REATTACHED : yes` with the holder's pid when F-888 gave it
  the browser that was already running. The value is passed through as
  `user_data_dir` untouched and a `spawn` with no `--profile` is whatever
  `spawn_browser()` itself selects; either way the `profile_selection` the
  backend made — role and directory — is printed, so nothing has to be inferred.
  There is deliberately **no** `--master`: `master` as a bare name resolves to
  `sessions/master`, a different profile (F-894), and the vocabulary that will
  name the master profile is `--session`/`--from` with `default` reserved.
- `stealthy tools [--section X]` lists the LIVE backend's surface and states the
  installed build's registry count beside it, because when those two disagree the
  shell and the backend are different builds — which is the answer.

They talk MCP streamable-HTTP straight to the backend, selected **exactly** the
way `status` selects it (`singleton._probe_backend_status`, F-868) and started
through the existing `ensure_server_running` path when none is running, so the
cold-start lock, F-886's step-aside and F-889's adopt-forward apply unchanged;
`--no-start` makes the absence an error. No stdio proxy is spawned per command.
Output is a table on a terminal and JSON in a pipe or under `--json`.

**Exit codes are a closed set**: 0 ok / 1 the tool answered and said no / 2 usage
— including `stealthy` with no subcommand, which prints help and is the same kind
of mistake argparse answers with 2 / 3 no backend, which is also where a transport
failure lands (nothing on the backend saw the request, so there is no answer to
report) / 70 a bug in the CLI itself / 130 `Ctrl-C` / 141 the READER went away.
Every exception out of a tool verb is mapped, so no tool-verb invocation ever pairs
a raw traceback with Python's default exit 1 — the code that means the tool
refused. An ops verb's OWN failure (an `OSError` that is not the reader leaving —
a directory `cleanup --apply` cannot delete) still propagates as it always did;
that is deliberate, and stated in the finding's §6.17.

141 is `128 + SIGPIPE` and it needs its own judgement, asked before the transport
one: a `BrokenPipeError` is an `OSError`, so `stealthy ls | head -1` and `stealthy
tools | less` with `q` pressed early reported *"could not reach the backend"* about
a round trip that had already succeeded — a false statement about the backend,
made by the one function whose job is to keep transport and tool apart, over the
commonest idiom in the shell. The judgement is keyed on the errno and not only the
type, because the same closed pipe is `BrokenPipeError` (EPIPE) on every POSIX and
a bare `OSError(EINVAL)` on Windows — measured through a REAL pipe, where a row
keyed on the type alone still answered 3 on Windows while every hermetic double
passed. It prints nothing (the operator's `head` did what they asked), and stdout
is re-pointed at the null device before returning, because otherwise the
interpreter's own exit flush fails again outside every handler and CPython answers
with exit 120 — a code outside the advertised set.

**Both ways out reach that, and the SUCCESS path is the one you meet first.** A
verb that fails mid-write is the easy half; a verb that succeeds leaves the tail
of any output over the 8 KB buffer unwritten, and it lands at interpreter
finalisation with the reader long gone — so `stealthy call get_page_content |
head -1` exited **120** with `Exception ignored on flushing sys.stdout` while the
docs said 141. Every run now ends with ONE explicit flush in `cli.main`, after
whichever dispatch table answered, and `main` guards the DISPATCH itself with the
same reader-gone judgement — both halves are needed for the eight ops verbs, which
have no handler of their own: the flush catches an answer that fits the buffer,
the guard catches one that crosses it mid-`print` (`stealthy profiles | head -1`
with many sessions exited 120 before the flush and 1-with-a-traceback with only
the flush). It is a second guarded site rather than a row in the exit-code table: it
catches `OSError`, not `BrokenPipeError`, because the measured Windows
finalisation error is `EINVAL` (errno 22), not a pipe error at all, and the table
would have routed that shape to the transport row and answered 3 about a round
trip that succeeded. The redirect-to-null that follows cannot raise either, even
out of descriptors — it runs inside handlers, where an escape would be the
traceback this whole set exists to prevent. The one-line report is
likewise emitted under `contextlib.suppress(OSError)`, because `2>&1 | head -1`
closes stderr too and that print lives inside the handler; and
`asyncio.CancelledError` joined the caught set, being the last `BaseException`
shape that could leave a set advertised as closed.

`--traceback` prints the stack **as well as** the one-line message, and
deliberately does not re-raise: an exception leaving `main` goes past
`sentry_init()`, and `sys.excepthook` would ship a `BackendCallError` carrying the
tool's own payload — exactly what this CLI promises it never sends anywhere.

**The CLI never evicts a live backend.** The one selection is identity-blind, so
a backend built from a different source tree answers and is adopted rather than
replaced — a fingerprint mismatch is the proxy reuse gate's business, not a
one-shot command's. What a cold start can still evict, when nothing answers at
all, is a *wedged* backend of another build owning no live browser: that is the
proxy's own startup path, unchanged and not forked, and `--no-start` is the
opt-out. Both facts are in `--no-start`'s help.

The MCP session each call opens is **terminated on the way out** — pinned on the
happy path, on a tool error, on a mid-call transport failure and on cancellation,
against the real `mcp` SDK driven over a fake in-process HTTP server, rather than
by asserting that a keyword argument was passed. `spawn --url` prints the
instance id **before** navigating, so a failed navigation still leaves the
operator a browser they can name.

Two new leaves: `embedded/backend_client.py` (the session, the call, and the one
reading of an answer — `structuredContent` with EMPTY `content` is the common
shape, measured) and `cli_call.py` (the six verbs' parsers, bodies and dispatch
table). `cli.py` keeps the one parser TREE, the one `main` and both script
names, and calls `cli_call.add_parsers(sub)` once — so there is still exactly
one `--help` and one set of verbs, and a flag now sits beside the code that
explains it. It is **890 LOC against the 1000 budget**, which ratchets down
only; no cap was raised.

## 2.1.10

### Fixed — F-882d: the meta-refresh node named two of that shape's three truthful states

The third sibling of F-882b and F-882c, in the same node, and again not a
product defect. A `meta refresh` is scheduled at the first document's `load`,
which is the milestone `navigate` returns on, so the replacement can commit in
the gap between the wait ending and the post-navigation read: `location.href`
has moved to the landing while the landing has not parsed its `<title>` yet.
That pair is one document at one instant — the read has been a single round trip
since F-882 — and the node rejected it. Measured: CI run 35175574635 job
105056426121 (release-gate integration, Linux/X64) failed with
`assert (False, '') in ((True, ''), (False, 'Nav Landing'))`.

The accepted pairs come from `_meta_refresh_states` now, which names all three
and still excludes every mix of two documents. Naming the third state does not
weaken the node: it proves the refresh was fetched, and that the page ENDS on
the landing carrying its title, read through `execute_script` in one round trip,
so a mid-transition answer cannot be confused with a broken title read. A
hermetic pin in `tests/test_navigate_milestone.py` drives the product into that
state deterministically with a held supersession and asserts its answer is in
the E2E node's own set — so an unnamed state fails on every lane instead of once
in a while on one cell. No `src/` change.

### Fixed — F-887: Sentry drowned by expected events (client disconnects, CDP/navigation budgets, caller input, proactor and nodriver teardown noise)

Triaged live on 2026-09-18 against release 2.1.8, the project's Sentry for the
previous seven days was almost entirely this product working as designed. Six
shapes, ~13 700 events:

| events | shape |
|---|---|
| 6 500 | the bare message `Received exception from stream: ` on `mcp.server.lowlevel.server`, with no exception values at all |
| 6 200 | `starlette.requests.ClientDisconnect`, raised inside `request.body()` under `streamable_http._handle_post_request` |
| 466 | pydantic `ValidationError` for `call[spawn_browser]` — callers sending `window_width=` at a tool whose parameters are `viewport_width`/`viewport_height` |
| 231 | `ConnectionResetError` `[WinError 10054]` from CPython's own `_ProactorBasePipeTransport._call_connection_lost` |
| 151 | `ConnectionRefusedError` out of nodriver's unawaited `Browser.update_targets()`, after its Chrome had already gone |
| 140+ | `ToolError: CDP operation timed out` and `ToolError: Navigation to … timed out`, spread over ~20 separate issues because the instance uuid is in the message |

Every one of them had already been ANSWERED before it was logged: the
disconnected client is gone, the bounded operation's `ToolError` reached the
caller, FastMCP replied to the caller with the validation message, and the two
teardown races belong to CPython and to nodriver. What they cost is the only
thing Sentry is for — an issue list a maintainer can read. Step 0 of the one
`before_send` was written for exactly this and could not see them: its rule was
"drop only when EVERY exception in the chain is our `ToolError`", and a chain
the product produces is `ToolError` <- `TimeoutError` <- `CancelledError`
(`asyncio.wait_for` cancels the coroutine it gave up on and raises from that
cancellation), which is three links and only one of them ours.

The taxonomy is now a module of its own, `expected_events.py`, with five named
classes and one consumer (`observability._expected_event_class`, step 0). Each
class is ONE rule, and every rule is read through a `Link` — a type NAME, a
MODULE and the FRAMES, each spelled the way the SDK spells them — so the live
path (`hint`) and the serialized-payload path cannot drift apart. Three of those
spellings are read out of `sentry_sdk/utils.py` rather than guessed, because all
three differ from the obvious Python answer: `type` is `__qualname__` (so a
class declared inside a function serializes as `outer.<locals>.Name`), `module`
omits `builtins` but **not** `__main__` (and `embedded/server.py` runs as
`__main__` under runpy), and the serialized chain lists the ROOT cause first
where a live `__cause__` walk starts from the reported exception. `Link` is
normalized to outermost-first so a positional rule means one thing on both paths.

Two rules are narrower than the shape they describe, and both narrowings are the
whole point. `error-convention` requires the OUTERMOST link to be ours: the
conversion is always the last raise in a real budget chain, so a `TimeoutError`
that is itself the reported exception is a cleanup path that timed out
unconverted — the missing-convention case — even when a `ToolError` sits behind
it. And `caller-input` requires the outermost link's frames to carry
`fastmcp.tools.tool` `run` directly above `pydantic.type_adapter`
`validate_python`. The logger alone cannot serve there:
`fastmcp/tools/tool_manager.py` wraps `await tool.run(arguments)` in ONE `try`
and `tool.py`'s `type_adapter.validate_python` is INSIDE that `run`, so a
caller's bad kwarg and a `ValidationError` our own code raised produce a
byte-identical logger, message and chain. Measured, a logger-only rule dropped
both of these: the crash from an unknown `STEALTH_MCP_*` key (which makes
`Settings()` raise and fails EVERY spawn, since `get_settings()` is on the spawn
path) and `browser_manager.py`'s `BrowserInstance(...)` with a wrong field type.
The frames do separate them, identically on both paths — a body of ours always
sits between those two.

One rule is deliberately WIDER than its name, and now says so. The message-only
`client-disconnect` arm matches "an exception with no text at
`mcp.server.lowlevel.server`", not "a `ClientDisconnect`": mcp's line 707 is a
`case Exception():` catch-all formatting `str(exc)` with no `exc_info`, so a bare
`RuntimeError()` from our own session handling produces the same event and is
dropped with the 6 500. That event carries no exception values, no frames and no
extra, so there is nothing else in it to read; the trade is taken deliberately
and pinned.

What still ships, and why each was made a test: a `ToolError` raised while
handling an `AttributeError` (the historical `navigate` bug, which arrived on the
very logger the noise arrives on); an unconverted outermost `TimeoutError`;
`ToolError: Failed to spawn browser` over nodriver's plain `Exception`; a bare
`TimeoutError` or `CancelledError`; a `__main__`-defined class merely NAMED
`TimeoutError`; F-883's `InvalidStateError` from nodriver's listener, fixed in
2.1.9 and wanted loudly if it returns; nodriver's `ProtocolException`; a
`ConnectionResetError` from anywhere but that one CPython callback; an unawaited
task of OURS with the same exception type nodriver's has (the rule requires
`nodriver` in the message); our own pydantic `ValidationError` under FastMCP's
own logger, in three shapes; F-827's `capture_lifecycle` proxy messages; and the
sibling of the 6 500 — `Received exception from stream: Received response with an
unknown request ID: … Method not found`, 2 events, which is why that message is
matched by EQUALITY and never as a prefix.

Every drop is now recorded: `_is_expected_tool_failure` logs the class that
recognised the event at DEBUG, so an unexpected fall in Sentry volume traces to
one rule rather than to "the filter".

`observability.py` keeps the two event shapes and the never-raises contract and
loses the taxonomy, but its docstrings grew by more than the taxonomy weighed:
613 → 616 physical lines (521 → 527 non-blank). The new leaf is 610 physical
(507 non-blank), stdlib only, and takes the exception chain and the error base as
arguments, so the lazy `tool_errors` import stays single-homed. Both are under
the 1000-line budget and neither is grandfathered. The measurement trail — how
sdk 2.64.0 serialises each class, the three spelling rules above, and the CPython
and mcp-SDK source lines the message rules cite — is in
`audit/stage2/finding_F887_sentry_expected_noise.md`.

### Fixed — F-889: a starved proxy condemned a healthy backend, then exited

Measured 2026-09-18, 13:30-14:00 UTC on 2.1.8. The machine had **2.4 GB free of
125.7** and 114 stdio proxies whose working sets had been paged out to ~0 MB.
Their 2 s liveness probes timed out on the CLIENT side, the watchdog condemned,
the heals could not complete in the wall time they were given, and the proxies
EXITED — Claude Code rendered that as **"Connection closed"** on every session at
once. The backend they condemned (pid 173824, port 52554) answered an MCP
`initialize` in **227 ms** throughout, with zero errors in its own log for the
whole window. 829 condemnations in seven days. The asymmetry is the finding: the
only process that reported a problem was the one that had no CPU.

Four changes, each in the one home for its question.

**(a) Strikes are earned in fairly scheduled seconds.** A strike run may not
conclude until a `scheduling_lag.FairWindow` of
`interval * (failures_before_teardown - 1)` has been spent. On an idle machine
nothing moves: the per-tick charge is `interval * (1 + probe / nap_actual)`,
which is `>= interval` always, so the remaining ticks always spend the window
and the human-pinned ~12 s hard-down detection window is preserved. Under
starvation it stretches and still terminates, because `MAX_STRETCH` bounds it at
4x its patience in wall seconds. `FairWindow` is consumed, never modified.

**(b) The backend is a witness to its own liveness.** It stamps a wall timestamp
and its pid into a per-port sidecar, `~/.stealth-mcp/heartbeat-<port>.json`, every
3 s **from its event loop**, and a proxy reads it with no HTTP, no socket and no
thread. A fresh self-report against a failed client probe means "I am starved",
not "it is dead", and resets the strike run; a stale one (10 missed stamps) or an
absent one falls through to the confirmation phase exactly as before. The event
loop is the whole design: the failure the watchdog exists for is a backend whose
dispatch loop is dead while its socket stays open, and a heartbeat on a thread
would keep stamping through it. A SIDECAR and not a field on the record, because
`server.json` is written under the cold-start lock and a 3-second heartbeat must
not take it: unlocked, a whole-record read-modify-write is a lost update by
construction. One file per port has one writer, so there is no merge and no
snapshot; the record itself is byte-for-byte what 2.1.9 reads and writes, so the
schema version does not move and an older fleet is unaffected in both directions.
The sidecar is deleted with its entry by both doors out of the record — forgetting
it (`stop`, `cleanup --apply`) and superseding it (a cold start of ours moving to
a new port) — and a stamp for a port the record no longer names is not evidence
about anything, so it can never resurrect a forgotten entry.

**The veto it buys is bounded.** A heartbeat proves the event LOOP is turning, not
that the HTTP listener is reachable, so a fresh stamp may defer condemnation for
at most `HEARTBEAT_VETOES` = 10 completed strike runs — each of which must spend
its own `FairWindow` first, making the budget one of FAIR-time rounds. A starved
proxy spends it slowly; a fairly scheduled one reaches the confirmation gate in
about two minutes and heals from there.

**(c) The proxy never exits because the backend is unreachable.** Where
`proxy_selfheal.drive` used to return — a heal that gave up, three deaths back to
back, or a generation that never became ready — it now backs off (2 s doubling to
60 s, jittered ±25% so a fleet does not converge on one second) and keeps asking
for as long as the client's stdio pipe is open. In-flight calls are still failed
fast with the existing JSON-RPC error, so no call hangs silently, and the client
keeps its MCP server: when a backend comes back, the very next tool call works.
The one lifetime the proxy ever legitimately had is the client's. Stdin EOF is
still the exit — and, because the same outage's cleanup found **116 stale proxy
processes**, so is the client process itself going away: the new
`embedded/client_presence.py` captures the launching process as a
`(pid, create_time)` pair at start and ends the proxy once that exact process is
gone. That is not a decision about the backend, it is noticing nobody is
listening, and every uncertainty about it resolves to "still there" so it can
never disconnect a live session. The process it names is not the direct parent:
above a proxy sit a venv `python` trampoline with an identical command line and a
waiting `uv`/`uvx`, both of which live exactly as long as the proxy does, so it
walks past those (and past our own console-script redirector) to the first
ancestor that is nobody's launcher — otherwise the check could never fire for the
population it exists for. A walk that cannot settle answers "unknown", which
reads as present.

The `proxy: teardown after failed heal` report described a thing that no longer
happens and is now `proxy: backend unreachable, retrying`, carrying the same
`reason` values plus the first delay — shipped **once per outage, not once per
retry** (the retry series is unbounded), and closed by exactly one
`proxy: backend reachable again` carrying `attempts` and `outage_seconds`. Every
individual attempt is still in the proxy's own log file.

**(d) A newer backend of ours is adopted, never evicted.** Two identities on one
desktop each read the other as stale — `fingerprint_mismatch` answers "these
digests differ", never "mine is older" — so each evicted the other on every proxy
start. F-886 stops that only when the loser owns live browsers, and a fleet
mid-upgrade is exactly the population where neither does yet. A recorded version
strictly newer than ours is now ADOPTABLE, through a predicate of its own
(`_adoptable_identity`) read by the reuse gate and nothing else. "Is this entry
mine" stays `_identity_matches` and stays exactly what it was, because the
protection rule and the operator verbs ask it: adopting forward means **step
aside**, never take the port, so a newer sibling that is not answering is still
protected while it owns a live browser, and `restart`/`stop` still target our own
identity's backend. Same version + different digest (issue #14's editable-install
flow) is untouched, an older backend is still evicted when unprotected, and an
unresolvable version on either side is never "newer", so every uncomparable case
falls back to today's cold start.

### Fixed — F-890: an inherited `FASTMCP_*` variable made every backend launch crash at import

For sixty-six minutes on 2026-09-18 (04:26-05:33) every backend spawn died with
a `pydantic.ValidationError` before one line of our code ran, and the only trace
was `backend-boot.log`: the proxy hands the backend the MCP client's environment
whole, and `fastmcp` 2.11.2 builds a `pydantic_settings.BaseSettings` AT IMPORT
whose `env_prefixes` are `["FASTMCP_", "FASTMCP_SERVER_"]`. An inherited
`FASTMCP_PORT=""` is therefore parsed into `port: int` before `--port` exists as
a concept, and `int("")` does not validate. Measured on the installed stack;
the bare `port`/`PORT` names have no effect at all, so a fix written against
them would have shipped as a fix for a bug it did not touch.

The child env is now scrubbed at THE one composition site
(`singleton._start_server_process`) through the new `embedded/backend_env.py`,
which drops the whole `FASTMCP_` family rather than overriding the field that
crashed us — the backend's configuration comes from the argv we build, so every
one of those names is a second input to a decision already made, and
`FASTMCP_STATELESS_HTTP` would not even crash, it would silently give the bridge
a transport it is not written against. The prefix is scrubbed rather than a
field list derived from the library, because the stdio proxy must never import
`fastmcp`; a test pins the constant against `fastmcp`'s own `model_config`, and
a subprocess node proves the crash and its absence after the scrub. The module
also absorbed M8-2's `STEALTH_MCP_NO_AUTO_RECOVERY` pop (same sentence, one
home) — for the CHILD env, which is the only environment that rule was ever
about. The removed NAMES are logged, never their values.

The composer is not the only way this package imports `fastmcp`, so the third
party's names are also dropped from our OWN environment, at the two doors that
reach such an import: the first statement of `server.main()` (`--transport http`
runs `embedded/server.py` in that very process through `runpy`, and
`stealth-chrome-devtools serve --http` delegates to the same function) and
`cli._server()`, which every ops verb but `profiles` goes through — so a stray
`FASTMCP_PORT=""` in an operator's shell no longer kills `status` and `doctor`,
the two commands they would run to find out why nothing starts. **Only the third
party's names**: our own process keeps every `STEALTH_MCP_*` variable it was
started with, including the `STEALTH_MCP_NO_AUTO_RECOVERY` flag that keeps the
read-only verbs read-only. That removal belongs to the spawned backend's
environment and nowhere else. What we drop from our own process is reported at
WARNING rather than INFO, because this runs before logging is configured and
Python's last-resort handler starts at WARNING.

### Added — F-888: persistent named profiles and CDP re-attach after a backend restart

A backend that died took its browsers' logins with it. On 2026-09-18 a backend
went unresponsive under 60 concurrent sessions; the replacement's startup orphan
sweep killed every browser the dead one owned, including a human's logged-in
Amazon Seller Central session. Two more logins were stranded the same week by the
other half of the gap: their backend is still alive, but `stop` and `restart`
both end with its browsers terminated, so there was no verb that finished with
the login intact. F-886 (2.1.9) only stopped a cold start from EVICTING a backend
that owns browsers; a backend that dies for any other reason was still fatal.

**A browser on a persistent profile is now handed over, not killed.** One
predicate, `browser_pid_registry.on_persistent_profile`, applied at the two
places a browser died without a client asking for it. At SHUTDOWN
(`_cleanup_all_tracked`) such a browser is left running and left tracked, so
`stop` and `restart` finish with the login alive. At STARTUP RECOVERY
(`_recover_orphaned_processes`) it is skipped rather than reaped, and picked up
by the new adoption pass. A disposable auto-clone is unaffected in both places —
still killed, still deleted — and `kill-orphans --force` still takes everything,
because an operator asking is the authority the rule otherwise supplies.

**A new backend re-attaches over CDP and keeps the client's instance id.**
`browser_reattach.run`, driven fire-and-forget from `app_lifespan` so it can
never delay a serve. Adoption requires four conditions
and each one alone refuses (`browser_reattach.adoptable`): the owner is not a
live backend of ours (two backends driving one Chrome is F-886's harm), the
profile is persistent, the recorded pid is still that Chrome, and a CDP endpoint
is recoverable. The endpoint has three witnesses — the port this release now
records in `browser_pids.json` (`cdp_port`), `--remote-debugging-port` on the
process command line, then Chrome's own `DevToolsActivePort` — and the last two are
what let a 2.1.8/2.1.9 record, which carried no port at all, be adopted. The
instance is registered under its RECORDED id, with its live url and title read
through `tab_identity` rather than the cached pair, so a client holding an id
from before the restart still reaches the same browser.

**A named profile's persistence is now stated and pinned rather than emergent.**
`user_data_dir=<name or absolute path>` already survived close, the clone GC and
storage cap, `cleanup --apply` and `kill-orphans` in 2.1.9 — but that guarantee
was three hand-written copies of one condition that happened to agree. There is
no new parameter and no new layout: the condition has one home, the four
guarantees are pinned in `tests/test_browser_reattach.py`, and a test fails if
the literal comes back.

**Spawning onto a held profile re-attaches to it**, rather than walking to a
sibling directory (F-871). This is the second entry point into the same rule and
it is the one that matters in practice: the browser this feature exists for has
**no record entry at all** — measured on the real stranded Chrome (pid 115652,
`--remote-debugging-port=9223`), whose owner backend died and whose successor
rewrote `browser_pids.json` without it — so the startup pass, which walks
entries, would walk past it forever. The witness here is Chrome's own process
singleton (`profile_lock.profile_hold`) and the record is consulted only to
refuse a browser a LIVE sibling backend owns. **So recovering a logged-in browser
whose backend died is one call: spawn with the same `user_data_dir`.** A failure
on this path never reaps — a client asked for that browser, and killing it
because we could not attach would be this bug committed by its own fix.

The endpoint ladder now asks the process command line BEFORE
`DevToolsActivePort`, also measured: the stranded Chrome had no such file while
running, so a file-first ladder found nothing to attach to. The file keeps its
rung for `--remote-debugging-port=0`, which the command line cannot answer.

**Which process on that profile is the browser is asked explicitly**
(`browser_cmdline.browser_process`: the one with no `--type`). A profile is held
by a whole process TREE and `profile_hold` names whichever member its witness
iterated first — measured on one real spawn, eleven processes on one profile, of
which only the browser and the six renderers carry `--remote-debugging-port` at
all. Adopting the named member was a coin flip: a `utility` child yielded no port
and the adoption declined, while a `renderer` would have been adopted and stamped
onto `Browser._process_pid`, so the instance would be discarded the moment that
renderer recycled and `close_instance` would kill a renderer while the browser
kept running. Relatedly, "a browser holds this directory and we could not get in"
is now a named `reattach_declined` reason rather than the same silence an empty
directory produces.

A new RUNBOOK playbook ("Recover a stranded login") gives both paths plus the one
case that still needs an operator — a backend that is alive but unreachable,
which must be stopped before its browsers can be taken over.

Also: the nodriver host-and-port pair that makes `uc.start` connect instead of
spawn moved out of `desktop_launch.launch_and_attach` into
the new `cdp_attach` leaf, so the delegated headed launch
(F-810) and a backend adopting a browser now use one door.
`browser_reattach.reap_recorded` is the one home for "reap this entry", shared by
startup recovery and by a failed adoption's fallback — which is exactly 2.1.9's
behaviour for that entry, with the directory still spared. The whole subsystem
takes the `BrowserManager` and the `ProcessCleanup` as arguments
(`spawn_leak`'s precedent), which is what keeps both of those files inside their
grandfathered LOC caps; `browser_manager.py`'s ratchets down 1493 -> 1492.

**The claim that makes adoption safe between processes.** The refusal above —
never take a browser a live backend of ours owns — was a classification followed,
much later, by the ownership stamp a successful attach writes. Between those two
moments every other backend on the machine reads the same record, sees the same
dead owner and reaches the same verdict, so two backends could drive one Chrome:
F-886's harm, reached by the fix meant to prevent it. An `asyncio` lock cannot
help, because the racers are processes. Both entry points now take a CLAIM
(`browser_pid_registry.claim_browser`) BEFORE the CDP door: the check and the
ownership stamp happen inside ONE `update_entries` mutate, under the record's own
file lock, keyed on the PID (the instance id is not stable across the two entry
points, so two backends would mint two ids and both "win"). A failed attach hands
it back. That is also what answers two concurrent spawns onto one held directory
— the second reads a live owner and is refused — and the spawn then proceeds
normally, reporting `spawn_diagnostics["reattach_declined"]` rather than walking
away silently.

**And a lost claim is never a reason to kill a browser.** Holding the claim
across the attach is the new `browser_claim` leaf (`held`), because the guarantee
it needs is about an `await`: the claim is taken inside the block that releases
it, it is shielded (cancelling an `await asyncio.to_thread(...)` does not stop
the worker thread — it still writes), and the task is kept so a teardown can hand
back a claim that landed after the enclosing budget had given up on it. The two
outcomes that are NOT evidence about the browser are named types — `Refused` (a
sibling backend claimed it first) and `Undecided`, its subclass (the record write
itself failed) — and the startup pass now catches them: the entry and the browser
are left exactly as found, with a WARNING naming the reason. Reaping stays
reserved for a browser we claimed and then could not attach to, and only on the
startup pass; the spawn path still never reaps.

**An adopted instance now reports measured values, not the caller's request.**
`headless` comes off the holder's command line and the window is MEASURED through
`window_sizing.measure` — a read that deliberately does not RESIZE, because
`apply_and_measure` would have moved a human's open window to a default they never
asked for. What cannot be read back off a running browser is named
(`spawn_diagnostics["not_restored"]`: `extra_headers`, `timezone_id`,
`user_agent`, `proxy`) instead of being re-asserted as though it had been applied.
The adopted tab also gets this backend's dynamic-hook interception, exactly as a
spawn does; without it a hook created against an adopted instance was registered
and never fired. Spawn arguments that describe a LAUNCH are ignored rather than
refused on the re-attach path, and listed in
`spawn_diagnostics["ignored_spawn_args"]`.

**A browser whose egress proxy died with its backend is adopted and stamped.** An
authenticated `proxy=` spawn points Chrome at a forwarder inside the backend, so
the forwarder dies with it while the launch arg lives on. `browser_cmdline`
connect-probes a loopback `--proxy-server` and the diagnostics carry
`dead_egress_proxy` plus a WARNING. Adopted rather than refused, because on the
record path a refusal routes to the reap — which turns a recoverable login into a
kill.

Smaller, all from the same review: a classification failure now resolves toward
SPARING the entry with a logged warning (it was a bare `contextlib.suppress`,
which dropped the entry out of the spared set and let recovery kill a human's
Chrome with nothing written anywhere); adoption requires BOTH halves of a pid's
identity where reaping is content with one, and the recovered port is JOINED to
the profile, so a recycled pid on a stranger's chrome.exe cannot be adopted and
later killed; the attach runs behind a shield so a timeout cannot strand the
connection it opened; and what a running browser's own command line says about it
is a new leaf, `browser_cmdline`. `process_cleanup.py`'s cap ratchets down
1017 -> 1009.

### Fixed — F-834 stage 2: a Chrome still opening its DevTools endpoint was killed as a failed spawn

nodriver 0.47 gives a Chrome it just launched `0.25 s + 4 × 0.5 s` = **2.75 s of
waiting** to answer `/json/version` (`core/browser.py:411-435`) — a loop count
with no `Config` field behind it. (Wall clock adds what five refusals cost,
which is the platform's: near-instant on POSIX per F-870 §1.3, so ≈2.75 s there;
2023-2060 ms each on Windows, measured locally, so ≈12.9 s — which is why the
Windows cell's cold start does not fail.) Chrome routinely misses it on macOS.
The F-870 cold-start probe, which runs on
every gate cell before the suite with the runner idle and launching exactly ONE
Chrome, measures `ms_to_json_version`:

| cell | gate run | launch 1 (cold) | launch 2 (warm) |
|---|---|---|---|
| macOS/ARM64 | 35304880367 | 3943.6 ms | 581.6 ms |
| macOS/ARM64 | 35316298288 | 4786.0 ms | 1289.7 ms |
| macOS/ARM64 | 35454765486 | 5839.1 ms | 2138.7 ms |
| Windows/X64 | 35316298288 | 4250.0 ms | 344.0 ms |
| Linux/X64 | 35316298288 | 685.8 ms | 232.6 ms |

Two of the three cells have never once answered inside the window on a cold
binary, and the warmest macOS reading already spends 78 % of it on one launch
with nothing else running. What followed was correct and wasted: the attempt
raised "Failed to connect", no `Browser` was handed back, F-860's reap killed
the Chrome that was coming up and logged a WARNING on the backend's durable
channel, and F-834 stage 1 relaunched from cold onto the directory the reap had
just freed. On the six-way fleet (`spawn 26.0s`, 1 lead + 5 in 3 lanes on 3
cpus) a follower lost that race often enough to fail four of the last five
macOS gate runs — `tests/test_e2e_fleet.py`, runs 35454765486 (attempts 1 and
2), 35316298288 (attempt 3) and 35304880367 (attempt 1).

The budget is ours now. `embedded/browser_connect.py` is THE one home for "how
long does a freshly launched Chrome get to open its DevTools endpoint", and
`browser_manager._launch_browser` installs it once ahead of the F-810 branch, so
every launch in the tree is covered. `CONNECT_PATIENCE_SECONDS` is 30.0 — ~5×
the worst measured cold launch — and it is a **ceiling, not a wait**: an
endpoint that opens in 300 ms costs 300 ms, and a live one-Chrome run through
the product measured a healthy headless spawn at 644.5 ms end to end. A launcher
that exits, before the wait or during it, ends the wait at the next refusal, so
the one case this could have slowed (Chrome dies at launch) is faster than
2.1.9, which polls a dead port for its whole window.

**The ceiling is for launches we own.** The `connect_existing` door — F-810's
delegated launch, and F-888's re-attach next — takes nodriver's window
unchanged, because an attach targets an endpoint that is already open and a live
one answers in 0.78 ms median (measured, ten fetches); patience buys nothing
there, while a stale recorded port would have cost 30 s inside a user-facing
call. There is deliberately no second constant for that door. An HTTP *error*
answer is likewise not a closed socket, so a squatter answering 500 still fails
in nodriver's window. What this does cost is named rather than hidden: a Chrome
that starts and then hangs without ever listening now spends the ceiling on each
of `_SPAWN_ATTEMPTS`' three attempts — 32.5 s and 97.6 s measured on the
instant-refusal shape — and the finding's §6.3 argues why clipping the later
attempts was declined. The seam is `HTTPApi.get`, the only call that
sits between "Chrome is spawned" and "the endpoint answers" and nodriver's
single caller of it; this closes the fix F-870 §6 wrote down and declined to
ship for want of exactly the number §7 has since measured. No new knob, no
attach path, no weakened oracle — `spawn_leak`'s warning still fires for a spawn
that genuinely leaves a Chrome behind. `browser_manager.py`'s LOC cap ratchets
down 1493 → 1490. See
`audit/stage2/finding_F834b_connect_deadline.md`.

### Fixed — F-882e: `navigate` failed about a healthy page when the document moved under its landing read

The fourth sibling of F-882b/c/d and the first that is a product defect. The
milestone and the post-navigation read are two round trips, so a document
scheduled to replace itself AT the milestone — the `meta refresh` shape, a
`load`-time `location.replace`, a JS challenge — can commit in the gap. Chrome
then answers the in-flight `Runtime.evaluate` with
`ProtocolException: Inspected target navigated or closed [code: -32000]`, and
that reached the caller as a failed `navigate` while the browser sat on a
perfectly good page. Measured twice on `integration (macOS/ARM64)`, on two
branches a day apart and neither of them related: release-gate runs 35316298288
attempt 1 (2026-09-18) and 35460514255 attempt 1 (2026-09-19), both raised from
`navigation_milestone.landing`, both with the navigation itself
`[accepted, committed]` — which is why nothing retried it, correctly: a failure
after Chrome accepted a navigation is the page's own (F-881).

`landing` now RE-READS, because the document that took the old one's place is
what the tab is showing and one more round trip is still one document at one
instant. Bounded at `LANDING_SWAP_RETRIES` (2) extra reads and keyed narrowly by
`document_swapped` on Chrome's code **and** its message — `-32000` alone is that
browser's generic server error, so every other protocol failure is still raised
from the first read, and the last read sits outside the loop so its error is the
one the caller sees. Deliberately not a second wait for the replacement to reach
the milestone: the milestone belongs to the navigation and was reached, and a
committed-but-still-parsing landing is a truthful answer the oracle already
names (F-882d). `browser_manager.py` is unchanged; the E2E node is unchanged and
stays the real-Chrome witness.

## 2.1.9

### Fixed — F-885: proxy/backend-death tests touched the developer's live `~/.stealth-mcp` record

`tests/test_proxy_backend_death.py::TestProxyExitsOnBackendDeath` ran an
IN-PROCESS proxy with the real state paths unpatched — only
`STEALTH_MCP_BROWSER_SESSION_ROOT` was overridden — so its death-confirmation
step (`_same_identity_backend_ready`, wired in as `confirm_alive`) read
`singleton.SERVER_STATE_FILE` directly, and its subprocess-spawned backend
wrote real boot/backend logs into `~/.stealth-mcp/logs` (measured: a
`backend-<pid>.log` and `backend-<pid>-fault.log` pair landed there from a
single run). Isolated the in-process proxy state the same way
`test_singleton_version_aware.py`'s `isolated_state` fixture does
(`singleton.STATE_DIR`/`PORT_FILE`/`SERVER_STATE_FILE` monkeypatched to a
`tmp_path`), and the subprocess env the same way
`release_gate_harness.gate_workspace` does (`_isolated_env`: HOME/USERPROFILE/
LOCALAPPDATA/APPDATA/log dir/session root/clone dir all redirected into a
throwaway workspace, since a monkeypatch in the test process never reaches a
separate child process).

The sweep this finding called for turned up a substantially worse instance of
the same shape: `tests/test_singleton_fast_handshake.py::
TestEntrypointExitsOnDisconnect::test_stdio_entrypoint_exits_when_stdin_closes`
spawned the REAL stdio entrypoint (`python -m stealth_chrome_devtools_mcp
--singleton-port <port>`, no `--transport` flag) with HOME unredirected. That
entrypoint runs `ensure_server_running()` for real; when the recorded backend's
source fingerprint does not match the checkout under test,
`_select_backend_port()` prefers the port already recorded for this machine's
display context — not the port the test passed — and
`_start_backend_holding_lock()` evicts (kills) whatever backend is listening
there before cold-starting a replacement. On a developer machine with a live
backend other sessions are using, running this test unpatched could kill it
and close every browser it was serving. Two siblings in the same file
(`TestFastHandshakeEndToEnd`, `TestProxyExitsOnClientDisconnect`) share the
same log-writing hazard as the original finding, at the same (lower) severity.
All three were fixed with the same `_isolated_env`-based redirect.

Full before/after measurement, the eviction trace, and the rest of the sweep
are in `audit/stage2/finding_F885_proxy_death_test_touches_real_state.md`.

### Fixed — `navigate` timed out on a loaded page whose document replaced itself (F-882)

A ten-site fleet test on 2.1.8 (Chrome 152, Windows 11) raised
`Navigation … timed out after 30000ms` for three of ten ordinary destinations —
a signed-out `mail.google.com`, `youtube.com` and `reddit.com` — while the
browser was sitting on a fully loaded page. Each of those sites replaces its
first document with a second one (a head-script `location.replace`, a JS
challenge that sets a cookie and re-navigates) BEFORE the first reaches `load`.
The replacement commits under a NEW `loaderId`, fires its own `load`, and
F-881's wait — keyed on the single `loaderId` `Page.navigate` answered with —
had nothing left to wait for and spent the caller's whole budget. Measured on
Chrome 152: the superseding document's commit landed 20.3-22.5 ms after ours
across all four shapes.

`navigation_milestone` follows the FRAME's loader CHAIN now: events are filtered
to the frame `Page.navigate` returned (a same-origin iframe's two loaders carry
the subframe's `frameId` and are ignored), a commit for that frame under a later
loader extends the chain, and the milestone is satisfied when the LATEST document
has reached it. A commit is `Page.lifecycleEvent` name `init` and never `commit`
— because `Page.setLifecycleEventsEnabled(true)` REPLAYS the current document's
whole lifecycle under that name (measured), and the tool sends it immediately
before navigating, so the replay always describes the page being left.

`net::ERR_ABORTED` is answered instead of waited on. It has two measured
meanings: a download (`Content-Disposition: attachment`) commits nothing ever and
leaves the tab where it was, and a page navigating itself away while our
navigation is still pending cancels ours and commits its own 11.6-14.1 ms later
(or, in two of six runs, just before the abort response arrived). So an abort
waits `ABORTED_GRACE_SECONDS` (1 s, ~70x the worst measured gap, clipped to half
the remaining budget) for the document that took our place, and only a grace that
passes with nothing in it raises — naming the download rather than reporting a
30 s timeout about a navigation that was over in 13 ms.

Two smaller truths came out of the same work. The post-navigation read was two
`tab.evaluate` round trips, and on a `meta refresh` page the refresh fired
between them: the tool answered with the FIRST document's `url` and the SECOND
document's `title`, a record no document ever had. It is one `JSON.stringify`
round trip now (`navigation_milestone.landing`). And the one durable record of a
failed navigation was `Navigation attempt 1 failed for <id>: ` — a `TimeoutError`
stringifies to nothing — so the line now carries the exception type plus
`Progress.describe()`: whether Chrome accepted the navigation, whether our
document committed, and how many later documents superseded it. The raised
`ToolError` carries the same clause.

Deliberately unchanged: a document that reaches `load` BEFORE its replacement
commits is still answered about at its own `load` (the `meta refresh` and
self-reload shapes, and Amazon's `title: ""`), because that answer is true at the
instant it is made and waiting past it would be a quiescence wait `navigate` does
not promise. `networkidle` keys to the FIRST commit and F-787 stays open.

New real-Chrome coverage: `tests/test_e2e_navigation_truthfulness.py`
(`integration`, 8 nodes) drives all seven shapes plus the same-origin-iframe case
against local fixture routes, with the page's own sentinel and the fixture
server's request ledger as oracles independent of the tool under test.

### Fixed — F-885b: two more tests wrongly cleared by F-885's sweep, plus the retention consequence

An independent reviewer of F-885 found two sites its §4 sweep had wrongly
cleared, both the same unisolated-subprocess shape: `tests/test_tool_registry.py::
TestCountTripwire::test_list_sections_printed_total_matches_registry` spawned
`python -m stealth_chrome_devtools_mcp --transport http --list-sections` with
no `env=` override at all, on the theory that `--list-sections` "exits before
serving" — it does, but `embedded/server.py`'s `__main__` calls
`bootstrap_backend_process_logging()` as its first statement, six lines before
that branch, so the process still writes a "backend process starting" line
and a `-fault.log` into the real `~/.stealth-mcp/logs/`. And
`tests/test_singleton_version_aware.py::TestStaleBackendEvictionEndToEnd::
test_clear_stale_backend_terminates_real_backend` spawned a real
`--transport http` backend with `env = dict(os.environ)` plus only
`STEALTH_MCP_BROWSER_SESSION_ROOT` — byte-for-byte the pattern F-885 replaced
elsewhere, missed here because the file's `isolated_state` fixture (which this
one test does not use) made the whole file look covered. Both fixed with the
same `release_gate_harness._isolated_env`-based redirect.

The reviewer also identified that the class is worse than log pollution:
every `configure_logging()` call ends by calling `prune_old_logs()`, which
unlinks every `*.log*` file in the resolved log dir beyond the newest 50 or
older than 7 days — so an unisolated test subprocess applies the product's own
retention policy to the developer's real backend/proxy logs and deletes the
oldest of it. Measured directly: running the two unpatched tests against the
real `~/.stealth-mcp/logs/` (294 files beforehand) left it at 295, not 298 —
`prune_old_logs` had already reaped older real entries to make room for the
four new files the unpatched subprocesses wrote. Running the fixed tests left
the directory's file set byte-identical.

A repo-wide re-sweep of `tests/` for the same shape (any spawn of product code
with an env that does not redirect HOME/USERPROFILE or `STEALTH_MCP_LOG_DIR`)
found no further instances. See §6 of the finding doc for the full writeup.

### Fixed — F-883: `execute_script` never awaited, so a Promise was `{}` and `await` was a SyntaxError

Measured through the shipped MCP on 2.1.8 (Chrome 152, nodriver 0.47):
`return fetch(u).then(r => r.text())` answered `{"success": true, "result": {}}`,
`return Promise.reject(new Error('boom'))` answered the **same** `{}` — a failure
reported as a success — and `const v = await …` died with `SyntaxError: await is
only valid in async functions`. The tool's own docstring forbade every blocking
wait and told callers to use `await fetch(url)`, which is the one thing it refused
to run.

The one `Runtime.evaluate` was sent without `awaitPromise`, so Chrome answered
with the Promise **object** and `returnByValue` serialized it by its own
enumerable properties — a `Promise` has none, hence `{}`, indistinguishable from
a script that genuinely returned an empty object. And F-812's retry wrapper was an
ordinary arrow function, so a top-level `await` was never even a case it
recognised.

Three changes, at a new leaf `embedded/script_evaluation.py` — THE one home for
"run a caller's JS in the page and read its answer" (`dom_handler.py` was at 997
of its 1000-LOC budget; it is 853 now, and `DOMHandler.execute_script` is a
one-line delegation): `await_promise=True` on THE one send, so a returned Promise
answers with the value it resolves to and a rejection becomes the
`exceptionDetails` F-795's reader already refuses; an **async** wrapper on both
wrap paths (the retry's and the `args` path's), so `await` is legal on both call
shapes; and a retry keyed on **two** compile complaints — Chrome's illegal-`return`
and its top-level-`await` — each paired with the phrase the error message uses to
name it, so a caller whose `await` was the trigger is not told about a `return`
they did not write. A script that fails for any other reason still keeps its error
and is still evaluated exactly once, and a top-level `var`/`function` still lands
on the page unwrapped, because the source is always evaluated as written first.

A rejection reason is page-authored and unbounded, so `tool_errors._require_js_value`
— THE one place a thrown script becomes the error convention — now clamps the
detail to 200 characters with a visible `…`, the same bound
`js_aspect_answer.MAX_ERROR_CHARS` and `page_storage.BLOCKED_REASON_CHARS` carry.

The same defect through the other door: `inject_and_execute_script` and
`call_javascript_function` / `execute_function_sequence` already sent
`await_promise=True`, but the **wrappers** their caller's code runs inside were
synchronous, so an async page function's Promise landed in `result` as `{}` with
`success: true`. Both wrappers are `async` now and their inner calls awaited, in
their own home — no second evaluate path.

One behaviour is deliberately slower: a Promise that never settles used to answer
`{}` instantly and is now killed at `timeout_ms` (`_clamp_timeout` +
`_with_cdp_timeout`, the one home for that clamp — no second deadline inside the
eval seam), reported as a timeout. The tab is usable immediately afterwards.

**And every CDP reply is now shielded from its caller's cancellation, which
closes TWO open HIGH findings — F-788 and F-794 — as well as the crash the
review made reachable.** Cancelling an await — ours on a timeout, or the
client's `notifications/cancelled` — cancelled nodriver's `Transaction` while it
was still registered in `Connection.mapper`; when Chrome answered LATE, the
connection's listener task `set_result`-ed a cancelled future, died of the
`InvalidStateError`, and every later call on that tab timed out with the generic
"the browser may have crashed" — about a browser that was fine. That is
**F-788** (a navigation timeout wedges the instance, HIGH, open since W10) and
**F-794** (a cancelled call wedges the instance, HIGH, open since W13), and
F-883's `awaitPromise` simply made `execute_script` a third way to reach it.

The fix is one line at the transport layer: the new
`embedded/cdp_transport.py` wraps `Transaction.__await__` in `asyncio.shield`,
so the cancellation lands on a throwaway future and the registered one stays
pending for the listener to resolve. It is installed once from `tool_runtime`
and covers every CDP send in the tree — ours and nodriver's own — including the
deadlines inside `browser_manager.navigate`, which is untouched. `_with_cdp_timeout`
still CANCELS the operation it bounds: a cancelled request must stop the rest of
the body, and an earlier attempt that shielded there instead made a cancelled
`navigate` navigate anyway (caught by the wire lane, reverted).

Measured on Chrome 152: a Promise settling after `timeout_ms`, a `navigate` that
times out while Chrome commits late (F-882's reported shape), and a client
cancellation of a confirmed in-flight request — all three now leave the instance
usable. Both characterization pins that recorded the wedge are inverted in this
change (`tests/test_resilience.py`, `tests/test_wire_semantics.py`), MQ-128 is
promoted to satisfied and MQ-141 now waits on F-791 alone. What is NOT recalled:
a timed-out `navigate` has already handed `Page.navigate` to Chrome, so the page
may still land — the instance survives, the navigation is not undone.

The F-812 retry is keyed on the raw `exceptionDetails` now, not on the message:
class `SyntaxError` AND no stack frame in the description (measured: a compile
complaint's description is bare; every thrown Error's carries `\n    at`). So
`throw new Error("Illegal return statement")` — page-authored — no longer re-runs a
side-effecting script twice. A page that also overwrites `.stack` still can, and
the finding says so.
Everything else is byte-identical: a plain sync return, a nested object/array
(including falsy leaves), `0`/`""`/`false`/`null`/`undefined`, `Infinity`, `args`,
a synchronous throw, a non-serialisable value and a cycle all answer exactly as
they did on 2.1.8 — measured, `audit/stage2/finding_F883_execute_script_never_awaits.md` §2d.

### Fixed — F-882b: a slow fixture document recorded itself into the NEXT test's ledger

`tests/fixture_routes.py`'s `/nav/slow-doc` route slept first and appended to
the server-side `nav_paths` ledger afterwards, where every other `/nav/*` route
records on arrival. The one caller of that route pre-empts the navigation, so
the browser abandons the request while the handler thread goes on sleeping for
the full 2.5 s; by the time it records, the next test has already called
`/e2e/reset` and the entry lands in a ledger that belongs to a different
navigation. Measured: CI run 35150887345 (release-gate integration, Windows/
X64, PR #123) failed the subframe node of
`tests/test_e2e_navigation_truthfulness.py`, whose ledger must be exactly three
paths, with the previous node's `/nav/slow-doc?ms=2500` at its head. The route
records before it sleeps now, and a hermetic pin in
`tests/test_fixture_dynamic_routes.py` holds the request open at the delay and
reads the ledger while the response is still withheld — no browser and no
wall-clock budget.

### Fixed — F-882c: two navigation nodes asserted a fetch their milestone does not cover

The sibling of F-882b, in the same ledger oracle and also not a product defect.
`tests/test_e2e_navigation_truthfulness.py`'s meta-refresh and self-reload nodes
asserted an exact fetch sequence at the instant `navigate` returned, for a
second document their own page schedules AT `load` — the very milestone the
tool returns on. Both nodes accept an answer about the FIRST document, and in
that arm the server legitimately has not been asked for the second yet, so the
oracle was racing the page it was meant to witness. Measured: CI run
35157444236 (release-gate integration, macOS/ARM64, PR #126) failed the
meta-refresh node with `['/nav/meta-refresh']` against an expected two paths.

Both now wait through `_await_fetched`, a bounded poll of the ledger (5 s
deadline, 50 ms interval) that returns whatever it has at the deadline; the
exact-sequence assertions are unchanged, so a wrong order and a short ledger
fail exactly as before. The other six ledger assertions in the file still read
once, deliberately — each asserts on a fetch the tool's own answer proves
already happened, and that classification is argued in the helper's docstring.

### Fixed — F-834 stage 1: a `spawn_browser` whose first attempt failed got no second attempt unless it was already on a clone

Two measured shapes, one hole. A NAMED follower on the coverage gate's
macOS/ARM64 cell (run 35150887345, attempt 2) failed with
`ConnectionRefusedError` while alone on its own un-walked directory: Chrome had
STARTED there — the F-860 reaper found its pid running and killed it — and had
simply not opened its DevTools port inside nodriver 0.47's connect deadline,
0.25 s plus five 0.5 s naps, a constant that does not scale with load, on a
3-vCPU runner taking five launches at once. And three concurrent unnamed spawns
all select the master profile, so two of them lose Chrome's own process
singleton. In both shapes `_fallback_profile_selection` answered `None` for
every role that was not `clone`, so the three-attempt loop re-raised on the
first failure. The retry budget was always there; the spawn had nowhere to spend
it. Meanwhile the product's own contention hint was advising the caller to
"retry this one once the others have settled".

The fallback now covers all three roles, and only a `clone` re-clones. A named
profile retries **the same directory** — never a clone and never `<name>-2`,
because the caller asked for that profile's cookies and logins, and the one
place that walk may happen is the resolver, which reports it (F-871). A master
retries the same directory too when nothing holds it, and falls through to a
reserved clone when a sibling took it, since retrying a directory another Chrome
owns fails the same way again. What frees the directory in time is the failed
attempt's own F-860 reap.

Master itself is still never reserved: the release would have to live on the
close path, and a leaked reservation would silently force every later spawn to
clone forever. The attempt count is unchanged, and the retry does not wait for
the sibling wave — `_spawns_in_flight` is decremented in the `finally` around
one attempt, so a spawn deciding its retry is not counted in it (measured: the
count reads 0 at every retry decision), and every member of a failing wave would
read a number excluding all the waiters and be released together.

Measured hermetically through the real tool body, with Chrome's process
singleton modelled once and read from both sides:

| | before | after |
|---|---|---|
| three concurrent unnamed spawns | 1 of 3 live, 1 directory | 3 of 3 live, 3 directories |
| serialised lead + five named followers | 0 of 6 live | 6 of 6 live, every follower on the directory it asked for |

A pre-existing leak is closed in the same pass, because the widening is what
exposes it to an ordinary unnamed spawn: the last attempt asked for a
re-selection that nothing could ever drive, so a fully failed spawn copied one
extra profile tree and left that directory protected from the storage sweep for
the life of the process. Before this fix a master-role spawn that failed every
attempt made zero clones and leaked nothing; the `clone` role always reached it.
The handler now skips the re-selection once the budget is spent, so the loop's
`else` stays the one exhaustion raise and the caller's joined error text is
unchanged.

Two residuals are named rather than hidden. An `explicit` or untaken `master`
selection drives the same directory on all three attempts with no overall
deadline, so a permanently unusable profile costs about 8.25 s of nodriver's own
connect naps instead of 2.75 s — the same budget the clone role always spent.
And the hermetic measurement establishes that the retry happens on the right
directory, not that a real retry wins the race against that deadline on a
saturated runner; nothing hermetic can establish the latter.

`clone_storage.py` is still 1055 lines, its grandfathered cap.

That three concurrent selections all still answer `master` is unchanged and is
now pinned as characterization: the master branch of
`clone_storage.resolve_profile_selection` asks `_profile_has_running_browser`,
which is a LIVENESS check and never a reservation, and every concurrent spawn is
pre-launch when it asks. That reading is the design; what was broken was what
happened to the callers who then lost.

### Changed — F-834: the contention hint names the count it measured, not a mechanism it did not

The paragraph appended to a failed concurrent spawn said those spawns "contend
for the same Chrome profile". The only fact that module has is an integer, and
after both F-834 layers concurrent spawns are handed distinct reserved clone
directories — so the sentence was frequently false, and measurably false for the
macOS follower above, which was alone on its own directory. The paragraph now
says which part of it is measured, offers both causes without picking one —
Chrome's profile singleton, and what N simultaneous launches cost a small runner,
including a browser that starts and still misses nodriver's fixed connect
deadline — and keeps the one remedy that serves either. The `no_sandbox`
disclaimer is unchanged.

### Tests — real-Chrome E2E coverage for F-873…F-881

Every defect in the 2.1.7/2.1.8 set was found by driving the shipped release against
real sites with several browsers at once, after CI was green. This adds the coverage
that would have been red first. No `src/` change.

- **`tests/test_e2e_fleet.py` (new)** — six headless browsers: one lead, then five
  spawned at once, then six navigations and six tool calls in one `asyncio.gather`
  each, over a mix of page shapes (plain, a page whose `load` is held open, an app
  shell whose document cannot scroll, a form), with every answer checked against the
  page's own state in JavaScript. Half the fleet is UNNAMED, which is the advertised
  path and the manual run's own shape — one run covers all three profile roles
  (`master`, `clone`, `explicit`). The lead spawns alone because nothing reserves the
  master profile — measured, three concurrent `resolve_profile_selection(None)` calls
  against a free master all return the SAME directory, which is how the macOS/ARM64
  gate cell first failed this node. F-834 stage 1 has since made that survivable
  (the loser retries instead of raising), so the serialization is now about cost
  rather than survival: each loser burns a Chrome launch plus nodriver's whole
  ≈2.75 s connect deadline before the fallback is asked. The five that follow the
  lead spawn in as many lanes as the cell has cores (minimum two, printed in the
  node's own diagnostic line): nodriver 0.47 gives a launching Chrome a
  fixed ≈2.75 s to answer `/json/version`, and five simultaneous cold starts on a
  3-vCPU runner lost one — a named directory nothing else wanted, whose Chrome was
  alive when the reaper found it, so capacity rather than contention. No test-side
  retry: retrying is the product's job and F-834 stage 1 is where it now happens.
  Two members move
  their page WITHOUT the `navigate` tool (a click that retitles, and a `switch_tab`),
  which is what makes the `list_instances` block red against F-874 rather than
  decorative. Asserts six live titles with `partial: false`; that of the six profile
  directories the product said it used, exactly the named ones survive the close
  (both halves of `spawn_browser`'s documented promise — every disposable auto-clone
  reclaimed, driven through `cleanup_deferred_profiles` rather than waited for; every
  claim scoped to what this fleet was given, because the temp root is shared across
  worktrees); and that the backend logged nothing at WARNING while the fleet was
  DRIVEN beyond the one named, lane-structural clone-seed fallback. A six-way
  concurrent close on Windows may add exactly three named teardown warnings (a Chrome
  kill over `settings.close_kill_timeout` and its worker's `did not die after force
  kill` — two ends of one slow kill — plus a profile a dying Chrome still holds open;
  all measured), tolerated only because the node has already proved their
  consequence repaired: the same poll that reclaims the clone directories also waits
  for all six instances to leave the product's tracked-pid record, which is the
  product itself vouching that every Chrome is dead — `close_instance` answers True
  on the timeout path by design, so it cannot. The spawn `gather` collects exceptions
  so a partial spawn failure closes whatever did start. Measured `spawn 5.2s,
  navigate 1.3s, actions 2.3s, total 9.0s`.
- **`tests/test_e2e_load_milestone.py` (new)** — F-881 made red by construction: a
  page that commits at once and holds its `load` on a slow `<img>` for 1.8 s, whose
  title and `readyState` flip only at `load`. Plus the `domcontentloaded` control that
  keeps the three milestones told apart.
- **`tests/test_cli_backend_records_e2e.py` (new)** — F-880 through the REAL
  `stealth-chrome-devtools` console script as a subprocess, against a hand-written
  `server.json` in an isolated HOME: `doctor` names the `(dead record)` and the
  `no port recorded` entry and writes nothing; `cleanup --apply` forgets exactly the
  dead one and keeps the other. Both nodes assert the developer's real
  `~/.stealth-mcp` was not touched.
- **`tests/test_e2e_scroll_page_verification.py`** — the whole F-878 twelve-fixture
  matrix is now asserted against the finding's own "right answer" column, not only the
  four fixtures a candidate heuristic gets wrong. Re-measured 12/12.
- **`tests/test_browser_integration.py`** — F-874's third record shape (`partial: true`
  + `detail_error`, and NO `current_url`/`title` key) against a real instance.
- **`tests/test_e2e_type_text_verification.py`** — a control that REWRITES what it
  receives (a `dd-dd` mask) still succeeds, holding open F-873 §6's rule that the
  check is "did anything change" and never "does it contain what I typed".
- **`tests/test_wire_semantics.py`** — a self-calibrating overlap probe on the real
  stdio wire: three `tools/call` in flight add ONE server-side hold, not three
  (measured baseline 0.15 s, held 2.18 s over a 2.0 s hold). The backend does not
  serialize concurrent calls.
- **`tests/fixture_routes.py`** — six `cov_*` routes appended at EOF for the above, and
  the module docstring's determinism rule now names them as its second deliberate
  exception (they sleep on a `?ms=`, capped, never as a synchronization point).
- **`tests/conftest.py`** — `STEALTH_MCP_BROWSER_SESSION_ROOT` is redirected to a temp
  directory at conftest IMPORT time, beside the `STEALTH_MCP_CLONE_OUTPUT_DIR` line that
  already used the idiom, so no test can reach the operator's real browser-session root.
  A per-test fixture provably cannot do this — `get_settings()` is `lru_cache`d and every
  E2E module's autouse `_warmup` spawns a browser before any function-scoped root fixture
  is set up, which is how a fleet node declaring `tmp_empty_root` still wrote six 108 MB
  profiles into the real root. Closes the structural gap F-841 left open; that finding is
  updated with the measurement.

### Tests — lifecycle resilience E2E (disconnects, browsers closing)

`tests/test_e2e_lifecycle_resilience.py` — eight nodes that drive a REAL fleet (the
installed console launcher over stdio JSON-RPC, a detached backend on an isolated
`HOME` and an OS-assigned port, real headless Chrome) and assert, after each stress:
the recorded backend pid is unchanged; every browser spawned before the stress is
still alive AND answers a CDP round trip; every `tools/call` on a surviving proxy got
exactly one response frame, not an error, and no proxy's stdout reached EOF; and ZERO
lifecycle incidents were written to the proxy/backend logs. The mixed-fingerprint
fleet is the one deliberate exception to that set: it churns a backend by
construction, so it runs in its own workspace, asserts browsers on the pid captured
at spawn only (the winner rewrites `browser_pids.json`, so the registry cannot be its
oracle) and is exempt from the zero-incident rule — the eviction line IS its
measurement. The incident vocabulary is the
product's own log lines (`confirmed unusable`, `confirmed gone after a lost
connection`, `backend healed: re-bridging`, `backend unhealable after`, `times in a
row`, `backend stale (source changed), evicting`) — read from the logs rather than
from `capture_lifecycle`, which is a no-op under the suite's
`STEALTH_MCP_NO_ERROR_REPORTING=1` — and one hermetic node asserts each of those
substrings still occurs in the module that emits it, so a reworded line turns the
vocabulary red instead of making every stress node vacuous. A watchdog STRIKE is
deliberately not an incident (F-820) and is counted and printed instead.

Stresses, one node each, with the measured wall time and the numbers asserted on:
CPU saturation (20 s, `os.cpu_count()*2` normal-priority busy loops, two proxies
calling every ~1 s. The strike count varied across runs on a 32-core box (0 in
five, 6 in one where answered calls also fell from 76-80 to 28; the *unstressed*
60 s soak logged 2 in another), so no node asserts a count or a floor — every
node asserts the IMPLICATION instead: if a full strike run is ever reached on a
port, THAT proxy's confirmation phase must have answered `was busy, not dead`
— never silence, never `confirmed unusable`. Keyed on `(log file, port)` because
every proxy here shares one backend, so a port-only key would let a sibling's
verdict close another proxy's run; and a full run that is the last watchdog line
its proxy wrote counts as pending, because the confirmation may legitimately run
for `REUSE_PATIENCE_SECONDS` without logging. Vacuous when the load does not
bite, an end-to-end F-820 oracle when it does; the longest consecutive run is
printed so which of the two happened is readable. It has not fired on any real
run yet — seven runs, the limit never reached — so both paths are exercised
hermetically on synthetic log lines instead); a hard-killed sibling proxy; 30 `initialize`+DELETE liveness
sessions plus five clean proxy connect/disconnect cycles; a session idle past
`session_hygiene.ABANDONED_AFTER_SECONDS + SWEEP_INTERVAL_SECONDS` (the longest
periodic reaper in the tree, derived from those constants rather than typed); a
three-proxy 60 s soak of navigate/scroll/type/screenshot against the new
`/life/lifecycle.html` fixture route; and two proxies whose package source
fingerprints differ, sharing one state dir.

**One finding, pinned as `xfail(strict=True)` and not fixed here: a
source-fingerprint eviction CLOSES ANOTHER SESSION'S BROWSER, silently.** Measured
six times with no exception. The evicting proxy's cold-start lock calls
`singleton._clear_stale_backend` → `_terminate_backend` on the running backend, and
afterwards the browser that backend owned is gone (measured on the pid captured at
spawn; which of the two candidate mechanisms kills it — dying with the terminated
backend, or being reaped as unowned by the replacement's orphan recovery, since
`browser_pid_registry` stamps the BACKEND as owner — was not isolated). The
other session never asked for that and is never told: its proxy log carries no
condemnation, no heal and no teardown — only transient strikes that reset themselves
(usually one `probe failed 1/3`; once `2/3`). The proxy's FAST death witness is
port-only: `backend_watchdog.watch_liveness` probes with
`singleton._backend_http_ready`, which asks the port and not the identity, and the
replacement binds the SAME port and answers it — so the three strikes that would open
the confirmation phase never accumulate and the confirmation that IS identity-scoped
(`_same_identity_backend_ready`) is never reached; the streamable-HTTP bridge is
per-request, so nothing "breaks" for `_confirm_bridge_verdict` either. What actually
died is the MCP SESSION, which nothing watches, leaving `proxy_selfheal`'s entire
recovery unreachable on the most common way a backend goes away. The client-visible
half varies (5 of 6 runs: every later call answers
`{"code": 32600, "message": "Session terminated"}`; 1 of 6: the session kept answering
over a backend that no longer had its browser), so the node asserts the half that did
not vary. The eviction itself converges — exactly one wave in all six runs, and the
fleet ends on exactly one live recorded backend, asserted by a sibling node whose
fixture first proves with the product's own `_source_fingerprint` that the two sides
really differ — but only because the loser never notices, not because any rule makes
a ping-pong impossible. Two proposed universal rules are in `CONTRIBUTING.md`.

`tests/release_gate_harness.py`'s `_pick_free_port` no longer hands an isolated
workspace whatever loopback port the OS assigned: it refuses the product's default
singleton port and every port the developer's REAL `~/.stealth-mcp/server.json`
records, and retries (raising after 32 picks rather than guessing). The ephemeral
range covers both, and a throwaway backend squatting a live backend's recorded port
while that backend is down would be adopted by the developer's next real proxy and
die at workspace teardown — the suite handing out the very `CONNECTION_CLOSED` it
exists to eliminate. The record parse is now ONE helper (`_backend_entries`) shared
with `_backend_pid_from_state`, and `tests/test_release_gate_harness_ports.py` pins
the pick hermetically.

### Fixed — concurrent selector resolution on one tab crashed with `-32000` (F-884)

Three concurrent `wait_for_element` calls against ONE tab raised
`ProtocolException: DOM agent hasn't been enabled [code: -32000]`. Deterministic, not
flaky: at three concurrent resolutions 5 of 15 failed on every round, at five 15 of 25,
and through the real tools a mixed batch of fifteen CSS/XPath/wait calls lost **14**.

Three links. `DOM.getDocument` does not merely read the document — it resets this CDP
session's node-id bindings (measured on Chrome 152: a session's own re-fetch kills the
ids it just handed out, while a *second* connection to the same target leaves them
alone, so the table is per session, which is per `Tab`). Every resolution is
`getDocument` followed by a query using the id it returned, so two overlapping ones
always lose. nodriver then answers that `ProtocolException` by sending `DOM.disable()`
*before* re-raising, and that send fails with `"DOM agent hasn't been enabled"` once a
sibling already disabled the agent — **replacing** the stale-node text. And
`element_resolution`'s bounded retry, which would have absorbed the first link on its
own, classifies on that text and so never ran.

The fix is not a wider marker list — the wording is Chrome's and not a closed set (the
XPath path raises `"DOM agent is not enabled"` from the same cause). It is to stop
generating the race: `element_resolution` now gives each tab one `asyncio.Lock`, held
across each resolution ATTEMPT, so `getDocument` and the query that uses its node id are
atomic per tab. Scope is the tab object because the state it guards is; the key is
`id(tab)` with a `weakref.finalize`, because nodriver's `Connection` defines `__eq__`
without `__hash__` and a `Tab` is therefore unhashable.

A fourth site had to move for the fix to hold: `Element.update()` is a `DOM.getDocument`
too, and `dom_handler.query_elements` called it once per returned element — one listing
of twenty elements reset the table twenty times while a sibling was mid-query. Both
`update()` call sites now go through `element_resolution.refresh_element`, the one home,
under the same lock. A lock inside `element_resolution` alone was measured and still
lost 1 of 15.

**The waiting moved out of the lock**, and that half matters as much as the lock. nodriver
bundles a poll loop into `select`/`find`/`select_all`/`xpath`, so holding the lock across
one froze every other DOM call on that tab for its 10 s default no matter what the caller
asked — measured: a `wait_for_element` given a **one second** timeout held the tab 10.5 s,
a sibling `query_elements` went 0.25 s → 10.56 s, four concurrent absent resolutions blew
the tool's own 30 s budget, and a waiter answered `False` about an element a concurrent
click *would have created*, because it starved that click. So `element_resolution` now
owns the wait: one locked single-shot query, then a poll with the lock released, bounded
by the caller's own deadline. `wait_for_element` passes `timeout=0` inward because its own
loop is the wait — it used to nest nodriver's 10 s default inside a 1 s budget.

The result beats the pre-fix baseline on every axis measured: three concurrent resolutions
of a present selector 0.122 s → 0.005 s with failures 5/15 → 0/15; the starved waiter
`False @ 10.71 s` → `True @ 1.02 s`; the sibling query 0.25 s → 0.01 s; four concurrent
absent resolutions from 2 answers + 2 crashes to 4 answers at ~10.2 s each. Two costs are
named rather than hidden: one locked round-trip pair at a time still delays a sibling by a
slow query's own duration, and a genuinely absent **XPath** now waits 10 s rather than
nodriver's 2.5 s, because CSS and XPath were given one budget. Full argument, matrices and
residuals in `audit/stage2/finding_F884_concurrent_dom_queries.md`.

One swallow had to be re-made rather than inherited. Resolving XPath through
`find_elements_by_text` instead of `Tab.xpath` sheds that method's `dom.enable()`
prologue, **not** its `dom.disable()` — traced on Chrome 152, the XPath path's commands
are `getDocument, performSearch, getSearchResults, discardSearchResults, disable`, and
that disable is nodriver's own last statement, sent bare, with the answer already built.
`Tab.xpath` wraps exactly that call in `try/except ProtocolException: pass` and comments
that it "sometimes raises"; calling `find_elements_by_text` directly lost the guard, so a
failing disable would have discarded a resolution that SUCCEEDED — the same masking shape
this finding removes. `_xpath_matches` now catches it, named and bounded to ONE repeat of
the search (the answer went with the exception, and the search is an idempotent read whose
own `getDocument` re-enables the agent). It is deliberately not a `_STALE_NODE_MARKERS`
entry and not a `recoverable_race`: that error is the mask, it says nothing about whether
the query raced, and treating it as one would restore the old behaviour by the other door.
Also on this pass, `resolve_elements` gained the same `timeout` its three sibling
resolvers have — it could not offer one before, because the wait was `select_all`'s and
bundled into the query.

**F-805 is half fixed as a side effect**, and its finding and strict-xfail node now say
which half. `wait_for_element(timeout=2000)` against a selector that never resolves cost
~10.5 s and now costs ~2.03 s, because the tool's own loop is the wait and it asks
`element_resolution` for exactly one query. The xfail does not flip, because its other row
calls `click_element` with no timeout and so spends that tool's own 10000 ms default —
honoured, not ignored (measured: `timeout=2000` answers in 2.03 s). The one branch that
still ignores a timeout its caller declared is `click_element(text_match=...)`, which
reaches `resolve_by_text` with none, so a declared 2000 ms costs 10.19 s; that is now
named in the finding as what remains open. Separately, six tools expose no `timeout` at
all and inherit the 10 s default — a surface question, not a defect.

### Fixed — a cold start no longer closes another session's browsers (F-886)

**The two symptoms operators report — "my browsers randomly closed" and "the MCP
server disconnected mid-session" — were one cause.** A stdio proxy starting up
next to a backend it would not adopt terminated it, and the decision consulted
only IDENTITY: `backend_registry.fingerprint_mismatch` answers "these two source
digests differ", never "that one is busy". Two clients running the same released
version off different source bytes — a `uvx @latest` session beside a `uv tool`
install, an editable checkout beside either — each read the other as stale, and
whichever started second killed the one already working.

The browser did NOT die with its backend. Measured at 0.25 s resolution: the
incumbent backend was terminated at t+9.11 s and its browser was still running
4.43 s later, until the REPLACEMENT's orphan recovery reaped it
(`process_cleanup.recovery: Killed 1 orphaned browser processes`) — an owner we
had just killed ourselves is indistinguishable from one that crashed last week.
Meanwhile the surviving proxy never learned: both of its death witnesses are
PORT-scoped and the replacement binds the same port, so the watchdog's strikes
never reached three and the per-request bridge never broke. Its later calls
answered `{"code": 32600, "message": "Session terminated"}` with no condemnation,
no heal and no teardown in its log.

**The rule, new module `embedded/backend_eviction.py`:** a backend that is one of
ours, running, of an identity we would not adopt, and still owning at least one
live browser is PROTECTED — never terminated, never bound over. The arriving
client spawns its own on a fresh port and both sessions keep their browsers.
`singleton` asks it at the bind site (`_select_backend_port`) and again at the
kill site (`_clear_stale_backend`). An IDLE stale backend is evicted exactly as
before, so the edit-source-get-a-fresh-backend flow (issue #14) is unchanged in
the case it actually happens in; `stop` and `restart` are deliberately ungated,
and our own wedged backend is still replaceable.

`server.json` is now **schema v3** — `backends` is a LIST, so one display context
can hold one backend per identity. v2 (every 2.0.4-2.1.8 record, key still
authoritative for the display context) and v1 still read, so an upgrade adopts
the running backend rather than evicting it. `record_backend` supersedes by port
and by (display context, identity), so our own respawn still replaces our own
entry and nothing accumulates. `forget_backend` is deleted — `forget_entries` was
already the entry-precise sibling, and `stop_backend` now forgets the one entry
it stopped, so a sibling identity survives a `stop`.

Port selection picks the backend recorded for **our own identity** on this
desktop, falling back to that context's first entry only when we have none.
Ours-first is load-bearing rather than tidy: on a two-identity desktop the first
entry is the stranger's by construction, and targeting it made `restart` step
aside from the stranger, spawn a third backend on an OS-assigned port and leave
your own wedged backend running — with its record entry then superseded away, so
`status`, `doctor` and `cleanup` could not see it either.

`status`'s `others` line now compares entries on (display context, port) rather
than display context alone, so the second backend on your own desktop is named
rather than silently omitted, and each is labelled `context:port`.

The proxy-lifecycle report for a source-change eviction is sent after the
decision, not before it, so a refusal to evict no longer reaches the log and
Sentry as an eviction that never happened.

**Upgrading a machine, not just a session.** The protection lives in the
*arriving* client, so a 2.1.8-or-older install on the same machine still
terminates a backend that is serving — and it reads the new `server.json` as no
backends at all, which routes it straight to that eviction. Until every install
on a machine is 2.1.9 or newer you will still see browsers close. Check with
`uv tool list` and any pinned `uvx` version in your MCP client configuration; the
symptom and the check are in `RUNBOOK.md` under "Two backends on one desktop".

Measured on the real fleet (`tests/test_e2e_lifecycle_resilience.py`, `S5`):
before, 7 of 7 runs evicted a backend, killed the loser's browser and left it
answering `Session terminated`; after, zero eviction waves, zero lifecycle
incidents, both browsers alive and both sessions served. The `xfail(strict)` on
`S5b` is removed. Full write-up:
`audit/stage2/finding_F886_eviction_kills_sibling_browsers.md`.

## 2.1.8

### Fixed — `navigate(wait_until="load")` returned before the page had loaded (F-881)

Two Windows full gates failed the same way on unrelated PRs: `navigate` to a `data:`
page whose `<title>` is in its own URL answered `title: ""`. Measured on Chrome 152:
the tool's `load` wait was `tab.wait(cdp.page.LoadEventFired)`, and nodriver 0.47's
`Tab.wait(t)` takes a *duration* — a class is truthy, so the whole wait was skipped
(0.02 ms). `domcontentloaded` was the same no-op. What stood in for a wait was the
`tab.get(url)` before it: `Page.navigate` plus a `Tab.wait()` that, with nothing having
enabled the `Page` domain on the tab, saw no event and slept a flat 0.5 s. Every
navigation paid that half second, and on a loaded runner it was not enough for the
parser to reach `<title>` before `document.title` was read.

`navigation_milestone` is the ONE home for `wait_until` now. It arms a
`Page.lifecycleEvent` listener BEFORE sending `Page.navigate` (the response and the new
document's events are not ordered — `DOMContentLoaded` was measured 0.3 ms before the
response, `load` 0.3 ms after), and returns when the event named for **that response's
`loaderId`** has been seen, whether it arrived before the response or after. An older
document's `load` does not count; a same-document navigation (`loaderId: null`, no
events at all) returns at the response; a navigation Chrome could not perform commits
its error page under the same `loaderId` and fires `load` for it, so the F-802/F-833
`chrome-error://` detector is unchanged. `networkidle` is still F-787's fixed sleep —
now after the committed document rather than after the 0.5 s — and that finding stays
open. An unknown `wait_until` raises naming the three accepted values instead of silently
meaning `load`.

Both directions of the change are visible. Faster: a `data:` navigation answers in
~20 ms instead of ~525 ms, and after `load`. Slower, deliberately: a page whose `load`
takes longer than ~0.5 s now makes `navigate` wait for it, up to the budget; and a
committed page that never reaches `load` — an open transfer, a hanging subresource —
under the default `wait_until="load"` used to return `success: true` at ~0.5 s and now
times out with the existing message. That second class is pinned hermetically but is
**untested on Chrome**: the resilience suite characterizes the hang-after-headers route
under `networkidle` only. Likewise `net::ERR_ABORTED` (a download, or a navigation
superseded before commit, including a JS/meta redirect that commits before the first
document's `load`) commits nothing for the loader being waited on, so it runs to the
budget and raises the timeout instead of answering with the previous page's url and
title.

What a timeout costs is drawn at acceptance. `navigate`'s one stale-tab recovery (a
`TimeoutError` on attempt 1 → `_replace_main_tab`, which CLOSES the caller's tab and
re-navigates with a full second budget) now applies only to a `Page.navigate` Chrome
never answered — the hang-before-headers shape, where the tab may indeed be stale. A
timeout after `Page.navigate` answered is the page's own — slow, never loading, or a
download — and is reported once, on the caller's tab, within one budget; retrying it
would have discarded a page that exists, triggered a download twice, and cost 60 s by
default.

### Fixed — `scroll_page` returned `true` for a scroll that had not happened (F-875)

`DOMHandler.scroll_page` ended in one `tab.evaluate`, a fixed
`asyncio.sleep(0.5 if smooth else 0.1)` and an unconditional `return True`,
documented as "True if scrolled successfully". `True` reported that the evaluate
had not thrown. Measured against real Chrome 152 on 2.1.6, three different
states wore that one word: the scroll arrived; the scroll was **still in
flight** (4910 of 7039 px on an 8016 px document when the nap ended, 1747 of
1815 on a real stackoverflow page); and there was **nothing to scroll at all** —
a Cloudflare interstitial exactly one viewport tall, `scrollY` `0` before and
after, `true` returned. A caller that read elements after it read the wrong
viewport, and the shortfall grew with the page, which is exactly the
lazy-loading case `direction="bottom"` exists for.

The nap is a **settle** now and the bool is a **record**. `scroll_page` reads
the page's scroll offsets and extent before the scroll, then scrolls and waits
for the page itself to say the scroll finished — bounded, not slept through —
and answers
with `scrolled` (the scroll OFFSET changed), `at_edge` (the page is as far as
`direction` goes), `settled` (the offset stopped moving inside the budget),
`settle_seconds`, the requested `direction`/`amount`/`smooth`, and
`scroll_x_before`/`scroll_y_before`/`scroll_x_after`/`scroll_y_after`/
`max_scroll_x`/`max_scroll_y`. Both axes, because `direction="right"` moves X
and a Y-only record would call a working horizontal scroll a no-op.

Offsets and extent are never compared together — a lazy-loading page grows its
document while standing perfectly still, so comparing whole readings would call
that growth a scroll (with identical `scroll_y_before`/`scroll_y_after` in the
same record) and would stop a still-loading page from ever settling. The extent
reported is the final read's.

A page with nothing to scroll is **reported**, never raised — `max_scroll_y: 0`,
`scrolled: false`, `at_edge: true` — because a one-viewport document is a
legitimate page. `ToolError` is still raised only for operational failure, and
only once (the leaf's own message is no longer re-wrapped): an invalid
direction, a **negative `amount`** (both rejected before any round trip —
`amount` is a distance and `direction` is the only thing that carries a sign, so
the old `down, -500` that silently scrolled up and the old `up, -500` that died
as a JS syntax error are now one clear refusal), and an evaluate that did not
answer with the JSON the read asks for.

**What ends the wait is `scrollend`, not the reads.** Stopping when two
consecutive reads agree on the offset is a guess about timing, and it is wrong:
a plain document smooth scroll runs on Chrome's compositor thread while
`window.scrollY` is read on the main thread, so a blocked main thread makes the
reads go stale while the scroll keeps going. Measured on Chrome 152, the run of
agreeing mid-flight reads lasts exactly as long as the renderer's long task
(120 ms → 121 ms, 250 → 250, 400 → 400) — unbounded, so no read count and no
fixed quiet window can see through it. The scroll now arms a one-shot
`scrollend` listener in the same round trip that performs it, and the position
read reports that latch: `scrollend` latches, so jank can only delay when the
end is observed, never fake it. A scroll that moves nothing fires no `scrollend`
at all, so the same round trip also answers "will this move anything",
synchronously — which is what keeps an instant scroll and a one-viewport page on
the 0.12 s fast path.

The read and the settle live in the new leaf `embedded/scroll_position.py`,
which also holds the one table for what a direction means (its axis, its edge
and its JS). The read is one `JSON.stringify` round trip off
`document.scrollingElement` — the element CSSOM View says `scrollTo` moves, and
now the same element `bottom` targets, so the destination and the reported
`max_scroll_y` cannot disagree. Measured with the fix on an 8000 px `data:` page
in a 977 px viewport: a smooth scroll to the bottom answers after 1.59 s at
7023/7023 instead of at 0.5 s and 70 % of the way, an instant scroll answers in
0.126 s (against the old nap's 0.109 s), and the one-viewport page answers in
0.119 s with `scrolled: false`.

This is a tool **schema change** — `scroll_page`'s `output_schema` in
`tests/goldens/tool_surface.json` moves from FastMCP's `_WrappedResult`
`{result: boolean}` to the `{type: object}` every other dict-returning tool
already serves. A caller that treated the old `true` as proof must read
`scrolled` / `at_edge` / `settled` instead.

### Fixed — `paste_text` and `click_element` reported a dispatch, not a result (F-876)

The two tools F-873 named and left. Measured through the product code path on
Chrome 152.0.7977.83, headless, on a throwaway profile.

`paste_text` sent one `Input.insertText` and returned `True` without asking the page
anything. Five of seven controls take that insert and move nothing — `readonly`,
`range`, `color`, an `<input type="date">` on this build, and a non-editable `<div>` —
and the tool answered `True` for all five. It now reads the field back through the same
`text_entry` leaf `type_text` uses, with the baseline taken **after** the clear, and
raises naming the selector and two counts and never the pasted text (the field may be a
password box). An empty paste is not a refusal and is not checked.

`click_element` returned `True` for a click the target never received, in six shapes:
an overlay above it ate the click (the page logged the overlay, not the button); a
`disabled` control, a `pointer-events:none` target, a zero-size target and a
`visibility:hidden` target each received nothing; and an off-viewport target took a
click at negative coordinates that reached nobody. A `display:none` target went
further — `Element.mouse_click` raises there, so the tool silently fell back to the
in-page `el.click()`, an **untrusted** click, in a tool whose whole point is trusted
input.

**`click_element` now returns a record instead of a bool** — `{"selector",
"dispatch", "point", "size", "target", "hit", "hit_is_target", "reason"}`. `dispatch`
is `"coordinate"` or `"synthetic"`, so the fallback is labelled rather than silent;
`hit` is the tag/id/classes (never the text) of whatever `document.elementFromPoint`
returned at the exact point the click went to; `reason` is `null` when the click
reached the target and otherwise one of `not-rendered`, `off-viewport`, `zero-size`,
`not-visible`, `pointer-events-none`, `covered`, `disabled`. The point is the centre of
`getClientRects()[0]`, which is byte-equal to the point nodriver clicks — the bounding
box's centre is 28.5 px off for an element wrapped over several line boxes and would
name a point the click never used. The synthetic fallback is kept, because for a
`display:none` element it is the only thing that reaches it at all.

The tool deliberately gains **no** "did the page react" oracle and raises for none of
the six shapes: a navigation, a mutation or a fetch may all legitimately be absent
after a correct click, so the record reports what is decidable and the caller decides.
A new leaf `embedded/click_target.py` owns the one read and the closed reason set.

Also corrected: the refusal message shared by both text tools says "entered" rather
than "typed" (`paste_text` reaches the same controls through an insert, not keys) and
no longer names `date` — the local build refused digits into a date field but PR #110's
gate measured all three CI cells accepting them, so it is build-dependent and is not
claimed.

### Fixed — `select_option` selected nothing and said it had; `upload_file` counted the request, not the files (F-877)

Measured on Chrome 152.0.7977.83 through the product code path, on a throwaway
profile. The two tools F-876 named and left unmeasured, and the same sentence a third
and fourth time: the tool reported the success of its own dispatch, not of the
interaction.

`select_option` answered `True` for **eleven** cases that did not select what was
asked, and three of them were worse than a silent no-op. A `value=` that names no
option does not merely fail — `select.value = …` sets `selectedIndex` to `-1`, so it
**cleared the selection the page already had**, fired a `change` announcing it, and
reported success. A selector pointing at an `<input type="text">` had its `value`
**written**, because nothing checked that the element was a `<select>` at all. And the
`text=` arm was `send_keys`, so its real consumer was Chrome's `<select>` typeahead —
a live buffer with a ~1 s timeout shared with the previous call, searching from the
option after the current one, resolving a `label=`/text collision onto the wrong
option — which on a `<select disabled>`, a control that cannot take focus, sent the
characters wherever focus already was: measured, a request for the disabled select
moved a **different** select on the page, with a trusted `input`+`change` pair, and
the tool answered `True`. An out-of-range `index=`, a `text=` matching nothing and an
empty `<select>` each changed nothing and answered `True` too.

**`select_option` now returns a record instead of a bool** — `{"selector", "by",
"selected_index", "selected_count", "option_count", "multiple", "changed"}`. It reads
the options first, resolves the criterion to an index in one stated rule (exact
`option.text`, then exact `option.label`, then a case-insensitive prefix over either,
skipping `disabled` options — the prefix tier is kept because the typeahead had it and
callers may rely on it), refuses before writing anything when nothing matches, then
sets `selectedIndex` and dispatches `input` **and** `change` (the pair, and the order,
Chrome's own typeahead produces; the shipped arms fired `change` alone, and fired it
even when nothing moved). The control is read back after those handlers have run, so a
page that resets the select inside its own `change` handler is caught. Nothing types,
so a request can only ever move the control it named. `changed: false` is a success —
"it was already on that option" and "it refused" are different facts a bool could not
tell apart.

`upload_file` was honest in ten of eleven measured cases — every "resolved to the wrong
thing" case already raised — but its answer was composed from the caller's own argument
list before the CDP call and regardless of it. Two paths into an input with no
`multiple` attribute: `DOM.setFileInputFiles` **succeeds** (the raw call reports no
error) and Chrome keeps only the first file, while the tool reported `count: 2`.
**It now returns** `{"selector", "requested", "attached", "multiple", "total_bytes"}`,
read from the input's own `FileList`, and raises when the input holds a different
number of files than were sent. The old `uploaded` field is gone: it echoed **absolute
local paths**, which name the operating user, into a value that travels to the client.

No message either tool raises carries an option's text or value, a file path or a file
name — a `<select>` is frequently a list of account numbers, and a raised `ToolError`
reaches the caller, the debug ring and Sentry at once. A new leaf
`embedded/control_state.py` owns both reads, the matching rule and both verdicts.

**What this costs, plainly.** The `text=` arm's events are now **untrusted**
(`isTrusted: false`) where real keystrokes produced trusted ones — there is no trusted
alternative that is not the typeahead being removed, and the `value=`/`index=` arms
were already untrusted, so a page gating on `event.isTrusted` was already unreachable
through two of three arms and is now unreachable through all three. A caller relying on
the typeahead's **wraparound** — asking for a prefix that matches the option already
selected in order to advance to the *next* match — now gets the current option and
`changed: false` instead of a move; that behaviour was never documented and is not
kept. And an `index=` inside a `<select>` with more than 2000 options cannot be
resolved, because the option read is bounded; that case gets its own message naming the
cap, never "no option matches".

Also fixed in passing, the same leak class one guard earlier: `upload_file`'s
"File not found" now reports the path's position, the count, its length and its suffix
instead of the absolute path, which named the operating user in an error that reaches
the client, the debug ring and Sentry.

Deliberately unchanged, and named in the finding: a `multiple` `<select>` still cannot
be driven past one selection (the signature takes one criterion — the record now says
so); a `disabled` `<option>` stays reachable by `value=`/`index=` and unreachable by
`text=`, which is what Chrome does; and `upload_file` still attaches to a `disabled`
input and still ignores `accept=`, because CDP does.

### Fixed — `scroll_page` could not move an app shell (F-878)

A page laid out as `body{overflow:hidden}` plus one scrolling `div` — the
default of every SPA starter template, and where infinite feeds, virtualised
lists and lazy loading live — is not scrolled by `window.scrollTo` at all.
F-875 made that visible (`scrolled: false`, `max_scroll_y: 0`) rather than
silently wrong; this makes it work. `scroll_page` now picks the page's **real**
scroller and drives that.

Which element is "the" scroller when several overflow was measured before it was
decided: twelve `data:` fixtures through the product path against real headless
Chrome 152. `document.scrollingElement` alone — what the tool used until now —
is right **4 times out of 12**. The two obvious heuristics score 9 and 8: the
largest-area rule with a coverage floor finds nothing in a three-column mail
layout and lets a scrollbar's width (0.8 %) rank a `body` that can move 20 px
above a shell that can move 7023; the element-under-the-viewport-centre rule
walks INWARD to a page's own data grid and is blind behind a `position:fixed`
scrim. The rule that ships scores 12/12: **if the document scroller can move on
the requested axis it IS the scroller** (so a plain page, a quirks-mode page, a
scroll-snap page and a nested box inside a scrolling document are all unchanged,
and the scroll call generated for them is the same `window.scrollTo` /
`window.scrollBy` it always was), otherwise the
element with the largest viewport-clipped area that can move on that axis, near
ties broken by the larger extent. The axis comes from the direction, so
`direction="right"` now finds a horizontal-only strip that neither heuristic
could see.

The record grew two fields, because the pick is a judgement and a caller is
entitled to see it: `scroller` (`{tag, id, classes}` of the element that was
actually driven — shape only, bounded in the page itself) and
`scroller_is_document`. The `scroll_page` **description** in
`tests/goldens/tool_surface.json` changes with them; the input and output
schemas do not, and no other tool moved.

Driving a nested element also moves the end-of-scroll latch F-875 introduced, and
where it goes is not a matter of taste: measured on Chrome 152 across the same
twelve fixtures, an ELEMENT scroll's `scrollend` fires **at that element** — for
smooth and instant alike, on both axes, including a scroll-snap container — and
does **not** bubble to `window` or `document`, while a DOCUMENT scroll's fires at
`document`/`window` and never at `document.scrollingElement`. There is one right
target per scroller kind and both wrong choices fail the same silent way: the
listener never fires, the settle burns its whole 10 s budget, and the tool reports
`settled: false` about a scroll that finished in a second. So the listener is armed
on the very expression that receives the scroll. No scroller kind needs the
degraded read-agreement path; that still exists only for a browser without
`onscrollend`. Re-measured end to end on all twelve fixtures after the change:
every one picks correctly, settles, and lands at its true final offset, in 0.50 s
to 1.61 s.

### Fixed — the headed desktop hand-off could send a `/TR` schtasks truncates (F-879)

`schtasks /Create` stores at most **253** characters of `/TR`, drops everything
past that and **exits 0** — measured under F-867 on Windows 11 10.0.26200, and
eight characters short of the "~261" the documentation gives. F-867 guarded the
backend's own scheduler rung against it and left the headed browser hand-off
(F-810, `desktop_launch`) named as the remaining exposure: that path composed its
`/TR` with no length check at all.

What it cost, had a machine hit it: the task is created and reported successful,
then names a launcher script whose path lost its tail, so at run time it fails
with Last Result 2 and writes to no log anywhere. `launch_and_attach` then polls
for the whole 20 s readiness deadline and raises an error blaming the DevTools
port — the one component that was never involved.

Chrome's own command line was never the problem and has not moved: the launcher
*script* already carries its argv, which is why a 400-character profile path and
a proxy's worth of switches cost `/TR` nothing. What spends the budget is the
state dir, and that is what is now checked — before the launch directory is
created, so an impossible layout costs no directory, no scheduled task and no
deadline. The error names the measured cap, the actual length and the path that
is long.

The cap has one home and it is the `schtasks` seam itself: `TR_MAX_CHARS`,
`TOKEN_CHARS` and `tr_overflow` now live in `desktop_launch` beside `_schtasks`,
and `backend_launch` reads them there at call time exactly as it already reaches
there for `_schtasks`, `_cleanup` and `_read_pid`. It carries no `253` of its
own, and the comparison is single-homed too, so the two composers cannot drift on
the cap or on its inclusive boundary. The headed path *raises* where the backend
rung *drops a rung*: the backend has a plain spawn to fall to and a killable
backend beats none, while a delegated headed launch has no fallback at all. The
per-attempt token here is 12 hex characters now rather than 32, which is 20 more
characters of headroom and one spelling of the token length instead of two.

Not verified without a real `schtasks`: the 253 figure is F-867's measurement,
carried over unchanged. Everything this change adds is asserted hermetically
against the faked seam — no test creates a scheduled task.

### Fixed — nothing ever forgot a dead backend record (F-880)

`~/.stealth-mcp/server.json` had a writer for every backend that arrived and none for
any that left. On the maintainer's machine it held three entries: a live backend
(`win-session-1`, 2.1.6) beside two whose ports had no listener and whose recorded pids
had not existed for days (`win-session-2` at 2.1.1, `headless` at 2.1.3). The only rule
that ever removed anything was `record_backend`'s supersede-by-port, which by
construction only touches the port being claimed — a dead sibling on another port stayed
for good. F-868 had already stopped such an entry being *reported* as the backend;
what was left was a record that only grows, a cold-start probe against ports nobody
listens on, and a `doctor` listing naming backends that do not exist.

`backend_liveness` gains the ONE deadness rule (`survey` / `dead_entries` /
`forget_dead`), and it takes **two witnesses**: the port must probe `down` AND the
recorded pid must not be a running backend of ours. Neither alone will do. A backend is
recorded at Popen time, *before* it binds, so a sibling is `down` for the whole of its
cold start while its process is alive — the socket alone would race every cold start on
the machine. And "the pid is gone" says nothing about whether the port is free (F-868
§6's stated objection), which requiring `down` answers directly: the port has just been
observed to hold no listener at all. A **wedged** backend is therefore never dead — it
holds its port, `restart` is its verb, and its record is how the eviction path finds a
pid to kill — and an entry whose `port` is not an int is reported, never forgotten.

The write is `backend_registry.forget_entries`, which re-reads the record and drops only
entries still matching on display context **and** port **and** pid, so a context
re-recorded while the probe was running survives. It never unlinks the file: forgetting
the last entry leaves a readable empty record, exactly as `forget_backend` does.

Two operator-facing changes. `cleanup` prints a `backend records:` line — how many are
recorded and how many are dead — and `--apply` forgets them; it is the disk-hygiene verb
and a record naming nothing is residue. `doctor` marks each dead line `(dead record)`,
names them in one summary line and points at `cleanup --apply`; it stays read-only.
Both read the SAME survey pass, so a wedged sibling costs one probe per run rather than
one per question.

Display context is deliberately not consulted: a `down` entry belonging to another
desktop is forgotten like any other. Adoption's asymmetry (F-808) exists to stop a
client *reusing* a foreign desktop's live backend; it has nothing to say about one whose
process is gone.

`cli._probe_recorded_backend` is deleted — its whole content was the ladder plus the
word `no port recorded`, and that word is `backend_liveness.NO_PORT` now.

## 2.1.7

### Fixed — `list_instances` reported the last navigation, not the instance (F-874)

Measured on 2.1.6 over real stdio with ten headed browsers (Chrome 152, Windows
11): `list_instances` said `current_url: "https://www.youtube.com/"` /
`"YouTube"` for an instance whose active tab was at
`…/results?search_query=lofi+hip+hop+radio`, and `get_active_tab` on that same
`instance_id` answered correctly in the same second. Three more instances the
same way — a tab that had been `switch_tab`'d away from, a title the page set
after load (`title: null` for a titled Amazon page), and a `data:` URL whose
`title` was still the Wikipedia page before it. `BrowserInstance.current_url` /
`.title` had exactly two writers in the tree, the spawn and the `navigate` tool,
so every other way a page can move — an in-page click, a script navigation, a
redirect, `switch_tab`, a late `document.title` — left the tool reporting a
moment that had passed. Nothing raised; the record was well-formed and the field
was named `current_url`.

The read now has one home. `embedded/tab_identity.py` owns the
`{tab_id, url, title, type}` record and the `Target.getTargets` refresh in front
of it, and `list_tabs`, `get_active_tab` and `list_instances` all go through it —
the first two had been writing the same four expressions out by hand, and the
third had not been asking at all. The refresh is a real round trip rather than a
read of `tab.target` as it stands, because that metadata is only as fresh as
whatever `Target.targetInfoChanged` nodriver has already processed;
`get_active_tab` loses its `await tab` in the trade, which refreshed nothing,
cost a 0.5 s floor and raised `TypeError` on a rediscovered target (F-771).

An `active` record now carries the LIVE `current_url`/`title` and
`partial: false`. If that read fails it carries `partial: true`, a
`detail_error`, and the last navigation's values under the names
`last_navigated_url` / `last_navigated_title` — and deliberately **no**
`current_url` key, because a cached value under that name is the defect. The
`stored` tier and `get_instance_state`'s two partial records, neither of which
has a live browser to read, carry the same honest pair. `BrowserInstance`'s
fields are renamed to match what they have always held. Each entry is bounded by
the CDP budget and the entries are gathered concurrently, so one wedged browser
costs its own row and one budget for the whole listing, not one per instance.

A second defect on the same cache is fixed with it: `update_instance_state`
guarded both fields on truthiness, so `navigate` reporting `title: ""` — Amazon
sets its title late, a bare `data:text/html` document never sets one — left the
previous page's title standing. It is `is not None` now; an empty title is what
the page has.

`scroll_page` returning `true` for a scroll that has not happened was measured
in the same session and is a different defect with a different remedy; it is
fixed separately, below.

### Fixed — `type_text` reported success for text it never entered, and for an Enter that could not submit (F-873)

Measured on 2.1.6 over real stdio transport, headed Chrome 152: `type_text` returned
`{"result": true}` when the characters never reached the page (Amazon's and Gmail's
search boxes, `.value` still `""` afterwards, three runs each), and `parse_newlines`'s
trailing newline never submitted the form it was typed into. Two defects, one shape —
the tool reported the success of its own dispatch, not the success of the interaction.
The Enter was a `KeyboardEvent` constructed *inside the page* by `element.apply`; an
event a script constructs is `isTrusted: false` and carries no `charCode`, and a
form's implicit submission is performed by Blink on the **keypress** of a trusted
Enter. Measured against a one-input form with a submit listener: the synthetic
keydown submits 0 times, a trusted `rawKeyDown` (which fires no keypress) submits 0
times, and only a `keyDown` carrying `text="\r"` submits — while adding a separate
`char` event on top fires a second keypress and submits **twice**. And nothing
between "dispatch the events" and `return True` ever asked the page whether the
characters had landed: measured on the same Chrome, `readonly`, `range` and `color`
controls each accept every key event and leave their value exactly where it was, and
the tool answered `True` for all three. (`<input type="date">` did the same on this
machine's Chrome 152, but that one is build- and locale-dependent — CI's headless
Chrome accepted the digits on Windows, macOS and Linux alike — so it is pinned as the
invariant rather than as a refusal: never a success over a value that did not move.)
Key presses and the "did the page
take it" check now live in `embedded/text_entry.py`: every key goes out as one
`Input.dispatchKeyEvent` `keyDown` carrying `text` plus a `keyUp` (so `keydown`,
`keypress` and `input` all fire, all trusted — the shipped path sent a lone `char`
event per character, so a page whose autocomplete or shortcuts are bound to `keydown`
saw a value appear with no key pressed), and after each line's characters the
element's own text is read back and compared against the baseline taken just before
them. A control that took every event and moved nothing now raises `ToolError` naming
the selector and the counts — never the typed text, since the raised error reaches the
debug ring and, as the exception itself, the caller and Sentry, and the field may be a
password box. The verification asks "did anything change" rather than "does it contain
exactly what I typed", deliberately: an input mask, an autocomplete that rewrites and a
`number` field that normalises all DID receive the input, and a stricter test would have
turned each into a new false alarm; the cost of the looser rule, named in the finding,
is that a control whose value is legitimately identical afterwards now raises.
`type_text`'s clear fallback also stopped being a no-op — it sent WebDriver's
private-use codepoints (U+E009 for Ctrl, U+E017 for Delete) through `send_keys`, which
CDP has never understood, so all three characters landed verbatim and nothing was
cleared, corrupting the field it was asked to empty; it and `paste_text` now share the
one CDP select-all + Delete.

## 2.1.6

### Fixed — `get_instance_state` reported empty storage as if it were the truth (F-869)

On any page that actually has localStorage or sessionStorage entries,
`get_instance_state` (and the `browser://{id}/state` and `browser://{id}/console`
resources) returned `"local_storage": {}`, `"session_storage": {}` and
`"partial": false`. Measured on 2.1.5 against `https://www.google.com/`: 28
cookies came back, both stores came back empty, and the record declared itself
complete. `nodriver`'s `Tab.evaluate` always sends deep `SerializationOptions` and
hands back `deep_serialized_value.value` raw, so `Object.keys(localStorage)`
arrives as `[{'type': 'string', 'value': 'alpha'}, …]` — measured against Chrome
152 — and the per-key loop raised `TypeError: unhashable type: 'dict'` when it used
one of those nodes as a dict key. An `except Exception` then logged it at INFO as
"Storage access unavailable", the sentence meant for opaque origins, and let the
empty record through; INFO is not error-reported, so the failure reached neither
the caller nor error reporting. The read now lives in `embedded/page_storage.py`
and asks the page for one `JSON.stringify` of both stores — the same idiom F-844
applied to the viewport eleven lines below — which also retires the
`localStorage.getItem('{key}')` string interpolation and 2N+2 CDP round trips. Only
a page that genuinely refuses the read still reports empty storage; anything else
propagates and `get_instance_state` answers with `partial: true` and a
`detail_error`, as its docstring always promised, with a WARNING and a traceback in
the backend log.

### Fixed — `status` reported a dead sibling's record as "the backend" (F-868)

On a machine whose `server.json` recorded three display contexts — two dead
(`win-session-2` on 7169, `headless` on 19222) and one healthy backend serving 56
proxies (`win-session-1` on 52554) — `stealth-chrome-devtools status`, run from that
same session-1 shell, printed `backend : not running` and `pid : 89892`, the pid of a
process that had been gone for hours. `singleton._probe_backend_status` selected the
record with `backend_registry.first_backend`, which under schema v2 is dict insertion
order and carries no preference of its own, while discovery had been walking
`adoption_candidates` — the one home for "which backend would THIS client use" — all
along. The probe now walks that same list and reports the first candidate that answers
(wedged over down when none does), which fixes `status`, `doctor`'s summary lines,
`stop` and `kill-orphans`'s live-backend guard at once, since all four already consumed
it. The CLI status block now also selects once and passes the answer down: the pid and
log lines read the entry on the port just reported (`backend_on_port`) instead of making
their own `first_backend` read, and `doctor`'s port-occupant line takes the same port —
two independent record selections deleted rather than a third added. `status` gained one
`others      :` line naming the display contexts it is NOT speaking about when the record
holds more than one, so a summary over a multi-context record no longer reads as "this is
all there is".

Two things the same selection bug was hiding are fixed with it. The socket→`initialize`
ladder is now `singleton._probe_port`, one home with three callers, instead of four lines
copied into `cli._probe_recorded_backend` under a comment justifying the copy with a claim
about `_probe_backend_status` that this release makes false. And `restart` now reports
that ladder's verdict for **the port it spawned on**: it took its `status` from the
record-wide walk while its `pid` came from the spawned port, so a responsive sibling could
report "responsive" beside the pid of a backend that had just come up wedged — both halves
of one return describing two processes.

Stale records are still pruned by nobody; see `audit/stage2/finding_F868_cli_status_reports_a_dead_record.md` §6.

### CI only — every gate run now measures Chrome's cold start (F-870)

No product change. `tools/chrome_cold_start_probe.py` runs on the `integration`,
`transport`, `offline-stealth` and `install-smoke` cells (Windows included, as
the control) and records how long that runner's Chrome takes to open its
DevTools endpoint over two back-to-back launches — the one number
`audit/stage2/finding_F870_posix_ci_nodriver_connect_failures.md` could not get
from any failure log, because nodriver abandons a launched Chrome after a
hardcoded 2.75 s and discards its stderr.

### Fixed — four cloner aspects returned nested transport nodes, not values (F-872)

`extract_element_structure`, `extract_element_events`, `extract_element_assets` and
`extract_related_files` handed back payloads whose nested lists held Chrome's BiDi
`{'type': …, 'value': …}` serialization records instead of the values they describe.
Measured against real headless Chrome: `structure["children"][0]` was
`{'type': 'object', 'value': [['tag_name', {'type': 'string', 'value': 'span'}], …]}`
rather than `{'tag_name': 'span', …}`, `class_list` was a list of `{'type': 'string'}`
nodes, `assets["images"][0]` and `related_files["stylesheets"][0]` the same — and an
empty JS object (`events["framework_handlers"]`) decayed into an empty **list**.

nodriver's `Tab.evaluate` sends `serialization="deep"` on every call and returns the
deep-serialized value verbatim, so a returned JS object arrives encoded at *every*
depth and `return_by_value` cannot undo it. The engine's tolerance,
`_convert_nodriver_result`, unwrapped the **top level only**: its `"array"` branch
returned the raw list of nodes. Nothing raised — the answer looked right and was
wrong below the first level, which is why the E2E tier (which string-searches the
JSON, and the values ARE in there) stayed green, and why the unit fixture, which fed
a plain dict a real tab can never produce, short-circuited the conversion entirely.

The four aspect scripts now end in `JSON.stringify` and are read back with
`json.loads` — the idiom `extract_element_animations` (F-846), the viewport read
(F-844) and `window_sizing` already use, since a string is the one shape deep
serialization leaves alone. The four per-aspect ladders collapse into one reader in
the new `embedded/js_aspect_answer.py` leaf, shared with the animations aspect;
`_convert_nodriver_result` is deleted. Schemas and field names are unchanged — only
the depth at which the values are real. Also corrupted, and also fixed: the nine
tools composed from these four (three `*_to_file`, `clone_element_complete`,
`extract_complete_element_to_file`, `clone_element_to_file`,
`clone_element_progressive` and its `expand_children` / `expand_events` slices) —
13 of 94 in all. `cdp_element_cloner.py` 1012 → 947 LOC; its grandfathered cap
ratchets down to match.

### Fixed — a JS error inside an extraction script was reported as a wrong type (F-872)

Found while fixing the above, on the same line of code. Every aspect began with
`if hasattr(raw, "exception_details")`, a branch that cannot fire against nodriver
0.47: `Tab.evaluate` returns the `ExceptionDetails` record *itself* in the value's
place, and that class has no `exception_details` attribute. So a genuine JS error in
an extraction script reached the caller as
`Unexpected return type: <class 'ExceptionDetails'>` rather than as the error.

The decode moves into the new leaf, and the message is built from
`.exception.description`, not `.text` — measured against real Chrome, `.text` is the
literal string `"Uncaught"` for *every* throw there is (ReferenceError, TypeError, an
explicit `throw new Error(…)`, a SyntaxError), so a message built from it names
nothing. A caller now sees
`JavaScript error: ReferenceError: nosuchthing is not defined … (line 0, column 13)`,
clamped to 200 characters of Chrome's text — the text is Chrome's, but its length is
the page's. The only test covering this was a hand-built double asserting the
product's own mistaken belief about the library type; it is rebuilt from nodriver's
own constructors, which flipped all five of its cases from green to red before the
fix.

### Fixed — a named profile is no longer silently swapped for `<name>-2` (F-871)

Whether a Chrome profile was busy used to be decided by asking whether
`SingletonLock`, `SingletonSocket` or `SingletonCookie` exists in it. None of
those names means what that assumed. Chrome's lock is a SYMLINK whose target is
the string `<hostname>-<pid>` — a claim about a pid, not a path — so
`Path.exists()`, which follows symlinks, reported the one artefact that names an
owner as ABSENT; while `SingletonSocket` points into a per-launch `/tmp`
directory that a killed browser never gets to clean up, so its target outlived
the browser and reported "busy" forever. After F-860's reaper killed a Chrome
that a failed spawn had leaked, the next `spawn_browser` on the same NAMED
profile therefore read the leftovers as a running browser and walked the caller
to `<name>-2` — a different identity (a fresh clone of the master snapshot the
first time, and thereafter whatever an earlier walk left at that name) for a
profile that exists
precisely to keep its cookies and logins — with nothing in the answer saying so
(measured on the 2.1.5 release gate: `ci-warmup`, `ci-warmup`, `ci-warmup-2`
across three attempts that all passed `user_data_dir="ci-warmup"`). The question
now has one home, `embedded/profile_lock.py`, which reads the lock the way
Chromium's own `ParseProcessSingletonLock` does — a lock naming a dead pid is
orphaned and holds nothing, exactly as Chrome concludes before unlinking it and
starting — and the socket and cookie are not consulted at all, because Chrome
writes them after the lock. A live browser's lock is also visible for the first
time, so a held profile can no longer be handed to a second Chrome. When a walk
does happen the answer now says so, and says it where a caller will actually
read it: `spawn_diagnostics.profile_selection` gains `requested_user_data_dir`,
`walked_to` and `walk_reason` (e.g. "Chrome's SingletonLock is held by live pid
4242") whenever the caller did not get the profile they asked for, and that
reason is prepended to the named-profile `warning` rather than left sitting
beside it. On Windows, where Chrome writes no readable lock and the process scan
is the only witness there is, a scan that cannot be read now resolves toward
"held" instead of "free" — the same direction an unreadable pid already took.

## 2.1.5

### Fixed — the backend escapes the MCP client's Job Object (F-867)

The 2.1.4 publish run's first attempt went red in the Windows transport cell with
the shape F-859 had been chasing for weeks: twelve cold sessions, one backend, and
0.4 s after uvicorn's `Application startup complete` every proxy at once logging
`backend connection lost` — no traceback, no `Shutting down`, a 0-byte fault log.
It was the first such red to carry the backend's own log (F-859 §12), and the
timestamps named the killer: the backend died at the instant the first three of the
twelve sessions finished `tools/list` and closed.

The reference MCP Python SDK (`mcp/os/win32/utilities.py`) puts every stdio server
it starts inside a Windows **Job Object** with `KILL_ON_JOB_CLOSE` and no
`BREAKAWAY_OK`. Our per-session stdio proxy IS that server. The proxy that wins the
cold-start lock spawns the shared backend, and job membership is inherited by
children — `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` say nothing about jobs. So
when that ONE session ends, `TerminateJobObject` — or merely the last `CloseHandle`
— kills every member, and the backend serving every other session is a member.
Verified 3/3 by experiment on both paths. F-866 could not have caught this: it
removed the job the venv **redirector** created, and a job the **client** wraps
around the proxy is a different one, outside the product's reach from inside. POSIX
is immune: clients kill a process GROUP, and the backend is spawned with
`start_new_session=True`, so it is in its own.

How the backend is created is now a subsystem of its own,
`embedded/backend_launch.py`, which climbs three rungs on Windows.
`CREATE_BREAKAWAY_FROM_JOB` is asked for first — free, and correct for any client
whose job permits it. A successful call is **not** accepted as proof: under a nested
job chain the flag leaves the innermost job only, so the new process is asked whether
it is in ANY job. One that is gets discarded microseconds old — but only after the
next rung is known to be available, because a backend that escaped one job beats one
that escaped none; where there is no scheduler rung it is kept, at WARNING, as
`breakaway-partial`. Second,
the creation is handed to Task Scheduler, the job-free intermediary the product
already owns (F-810): a one-shot task runs a stdlib-only launcher under
`pythonw.exe` — no console, so nothing can flash, and the BASE interpreter's, never
a venv's redirector (F-866) — which reads the argv, the entire child environment and
the boot-log path from a JSON spec in the user-private state dir, starts the backend
detached, and hands the SERVING pid back through an atomically written pid file. It
appends the backend's stdout **and** stderr to `backend-boot.log`, so F-303's
property — an import-time crash leaves a trace — survives the hand-off. That rung is
taken only when the spawning process is already in the logged-on console session, so
the backend lands where it would have landed anyway and the display context recorded
for it stays true (F-808: the tool still never PICKS a session). Third and last is
today's detached spawn, unchanged, for a runner with no console session — carrying the breakaway
bit anyway when rung 1 proved it permitted — and its line names F-867 and says the
backend is inside this client's job. Every rung is logged in one spelling, so a
post-mortem reads which one served.

`singleton._start_server_process` keeps the env building, the boot-log rotation and
the state record, and makes one call. `tests/test_backend_escapes_client_job.py`
builds the SDK's job with `ctypes`, has a helper spawn a backend from inside it,
ends the job both ways, and asserts the backend is alive and in no job — RED before
this change, GREEN after, on the `scheduler` rung.

What users see: a Claude Code session ending no longer takes the backend every other
session on the machine is using down with it. What this does **not** fix, named so
nobody reads more into it: a proxy whose session is not the console session (SSH, a
service, session 0, some RDP layouts) falls to the `plain` rung and remains exposed; a
backend that dies for any other reason still **kills** the browsers it owned on the
way back up (unchanged from 2.1.4); and Claude Code's own node client was never
captured using a job — the Python SDK case is the proven one. The Windows herd rate
F-859 measured (~9 % per cell) is *expected* to fall to zero on cells where the
scheduler rung serves; that is a prediction to be re-measured over the next gate
runs, not a result.

Measured on CI (gate run 34842210967, 2026-09-14): the escape pin passed on all three
Windows unit cells and named rung `scheduler` on each, for both the handle-close and
the `TerminateJobObject` session ends. GitHub-hosted Windows runners do have a
logged-on console session, so the pin did not skip and the fix is verified there, not
merely unfalsified. The Windows herd cell passed in 4m58s. That is one green run, not a
rate.

Full write-up: `audit/stage2/finding_F867_backend_inherits_the_clients_job_object.md`.

## 2.1.4

### Fixed — the backend is spawned on the real interpreter, not the venv redirector (F-866)

On 2026-09-13 at 13:32 the backend serving 24 Claude Code sessions — 32 hours
up, its last line a routine hygiene tick — stopped existing: no traceback, no
uvicorn shutdown, an empty fault log, no eviction. Its replacement's orphan
sweep then killed the one browser open on it. The cause was the spawn, not the
backend. In a Windows venv `sys.executable` is CPython's venv **launcher**, not
an interpreter: it re-spawns the real `python.exe` as a child, holds it in a
Job Object with `KILL_ON_JOB_CLOSE`, and — being console-less itself after our
`DETACHED_PROCESS` — hands that child a brand-new console, which the default
terminal shows as a **visible Windows Terminal window titled with the python
path**. Every detach flag, and F-839's SIGBREAK immunity, applied to the
redirector; the process that served every session had its lifetime tied to a
redirector nobody knew existed and to a terminal window anyone could close.
`server.json` recorded the redirector's pid, not the backend's.

The backend is now launched on `sys._base_executable` directly, with
`__PYVENV_LAUNCHER__` naming the venv — the launcher's own hand-off, which
`getpath` honours and CPython then drops from the environment before any code
runs. No redirector, no job, no console, no window; the recorded pid is the
serving process. POSIX venvs have no redirector and are unchanged.
`tests/test_backend_spawn_no_redirector.py` pins the command, the environment,
and — against a real spawn — job membership and console absence.

Not fixed by this, and named so nobody reads more into it: a backend that dies
for any other reason (an upgrade's source-change eviction, a deliberate
`restart`) still **kills** the browsers it owned on the way back up rather than
re-adopting them.

Full write-up: `audit/stage2/finding_F866_backend_spawned_through_venv_redirector.md`.

### Internal — a failed startup herd hands over the backend's own log (F-859 §12)

Three Windows wedge reports in a row (F-859 §9-§11) showed two proxy logs and no
`backend-<pid>.log`, and §9 recorded the absence as a fact about the workspace. It
was the harness: `release_gate_harness._backend_logs` printed the two NEWEST log
files, which in a twelve-proxy herd are always two proxy logs. The one question the
finding could not settle — what the backend saw during the 120 s the proxies starved
in its readiness gate (§7.3) — was answerable every time and lost with the throwaway
home. Test-side only, no runtime change:

* `_backend_logs` includes every `backend-*.log` (per-boot logs and the boot log a
  crash traceback lands in), then the two newest other logs; a journey's report is
  unchanged.
* New `workspace_proxy_warnings`: every proxy's WARNING-or-worse lines, by file,
  newest 120 kept — the fleet's view, which separates "one connection dropped" from
  "all twelve lost the backend in the same second".
* `tests/test_startup_herd.py` attaches the same evidence block (booted-backend
  census, backend logs, proxy digest) to EVERY failure shape, including an exception
  out of a session — the "backend died mid-flight" red of §11 ended as a bare
  `McpError` with nothing attached.
* `tests/test_release_gate_harness_logs.py` pins the selection and the digest.
* Finding §12: the release PR's attempt 1 was red in BOTH Windows cells, the `main`
  push for the 2.1.3 merge is red (Windows herd wedge + a macOS nodriver
  "Failed to connect to browser" that is not the herd), and today's measured rate
  across every attempt: Windows herd cells 5/54, Linux+macOS 0/81, four of the five
  between 22:07 and 23:27 UTC.

## 2.1.3

### Fixed — the wheel installs the dependency versions the gate tested (F-865)

Every direct dependency was already an exact pin, but four packages the source imports
arrive only transitively — `mcp` (through `fastmcp`), `anyio`, `starlette`, `httpx` — and
`requests` was a range. `uv.lock` is a universal resolution, one version per package for
every Python the project supports, so a transitive dependency that needs a newer pin on a
newer Python is held back for ALL Pythons in the lock; a user's installer re-resolves the
wheel's metadata for one Python and takes the newest version that fits. On 2026-09-11 every
gate cell ran `mcp 1.27.1` while `uv tool install stealth-chrome-devtools-mcp==2.1.2` on
Python 3.12 installed `mcp 1.30.0` — a library whose private session manager the F-862
reaper subclasses, and whose 1.30 line changes session behaviour (a session is forgotten on
the client's DELETE, a 4 MiB request-body cap, a 30-minute idle timeout) that no test had
seen. The five packages are now pinned in `[project.dependencies]` at the locked versions,
so what installs is what the gate ran. `tools/check_pinned_imports.py` (pre-commit and the
quality cell) fails when a third-party import is unpinned or its pin disagrees with
`uv.lock`; CI installs with `uv sync --locked`, so a lock that lags `pyproject.toml` fails
too. Moving a dependency is now a deliberate commit: change the pin, run `uv lock`, and
the gate tests the new version before anyone installs it.

## 2.1.2

### Fixed — the backend no longer keeps every abandoned MCP session forever (F-862)

A backend serving 62 Claude Code sessions reached 6.7 GB resident in 18.5 h with five
browsers, empty body stores and bounded request rings. The growth was MCP sessions:
every stdio proxy's watchdog opens a throwaway session on the backend every 2 s (a real
`initialize`) and DELETEs it best-effort, and the MCP layer NEVER unlists a session: a
DELETE only marks its transport terminated (so the id answers 404) and the list is pruned
solely on an idle timeout FastMCP never sets. Every probe therefore left 2–7 KB listed for
good, and every probe whose DELETE was lost under load — or any proxy that died — left the
whole session behind at 0.12 MB (0.4 MB with a `tools/list`). At 31 probes a second that is
two million listings a day: the 6.7 GB, with no lost DELETE assumed. Measured hermetically
with `tools/probe_backend_memory.py`: abandoned sessions grow the backend linearly at 0.12
MB each, DELETE'd ones at a few KB each; navigation and tool-call churn barely move it.

The new `embedded/session_hygiene.py` leaf makes the backend defend itself:
`HygienicSessionManager` sweeps every 30 s and unlists any session that has no
standing GET event stream (the MCP client opens one right after `initialize` and holds it
for the session's life, so a live proxy — even one idle for hours — is never touched) and
has made no request for five minutes — both the terminated transports the layer kept and
the sessions whose client simply vanished. Reaping goes through the transport's own
`terminate()` (idempotent), so a reaped id answers 404 exactly as a deleted one. On a
source-built backend the first sweep past the window reaped 916 sessions and RSS stayed
flat for the seven minutes that followed. `install()` binds the
class to the name FastMCP constructs by module attribute, called from `server.py`'s http
branch before `mcp.run()`; `tests/test_session_hygiene.py` pins the sweep against fake
transports with an injected clock, the install seam, and an in-process end-to-end run
over real streamable HTTP. Universal; no knob. The probes' churn itself is a separate
follow-up (F-864).

### Fixed — `execute_cdp_command` types a caller's JSON onto the CDP wrapper's parameters (F-861)

A caller sending what the CDP docs show — `Input.dispatchMouseEvent` with
`button: "left"`, `Browser.grantPermissions` with `["geolocation"]`,
`Browser.setWindowBounds` with `windowId: 7` — got `'str' object has no attribute
'to_json'` (Sentry STEALTH-CHROME-DEVTOOLS-MCP-4T, 74 events; -79) or its `int`
twin. nodriver's generated wrappers take their own typed classes (`MouseButton`,
`PermissionType`, `WindowID`, `Bounds`, …) and call `.to_json()` on whatever they
are handed, so a raw value crashed one frame inside nodriver with nothing to say
which parameter wanted what.

The new `embedded/cdp_params.py` leaf (`typed`) builds each argument into the type
the wrapper's OWN signature declares, read from its resolved type hints — nothing is
typed by hand, so a nodriver upgrade is covered the moment it lands. `from_json` for
the generated classes, through `Optional[..]` and `List[..]`; primitives and
already-typed values pass through untouched, so every frame F-816 pinned is
byte-identical. A value the type cannot take is now a `ToolError` naming the param
and the type (dropped by `before_send` as an expected failure), instead of
nodriver's AttributeError shipping to Sentry. Wired at the one composition site,
`build_cdp_call`, after the F-816 name folding. `tests/test_cdp_params.py` pins the
three Sentry shapes plus the dataclass, str-newtype, list and enum cases; the
executor's cap ratchets 1012 -> 1004.

### Docs — the fleet story, with the numbers behind it

Docs and one test constant; no product code. The README, the package description,
`DESIGN.md` and `RUNBOOK.md` now say what the architecture was built for and what it
measures: a Claude Code session costs a thin stdio proxy (≈ 60 MB resident), not a
browser, so memory scales with the Chromes a fleet actually spawns rather than the
sessions it opens. The new README section *Built for fleets: 50+ Claude Code
sessions, one backend* carries the measurements it rests on — 62 sessions attached
at once on one workstation, ≈ 3.7 GB of proxies against ≈ 46 GB had each session run
its own Chrome, one backend per desktop context, and the startup herd's own cold-start
and warm-join times. The backend's own footprint is deliberately not quoted as a
constant: it depends on what the sessions do with it.

The startup herd (`tests/test_startup_herd.py`) now runs 50 sessions on a
workstation instead of 40, so the scale the docs claim is the scale the gate proves;
the CI fleet stays at 12 (hosted runners) and every invariant is unchanged.

### Internal — the startup herd's wedge now speaks, and the integration cell lets it (F-859 §7.1/§7.2)

Test and CI only; no product code. The Windows integration cell had been going red
at a 15–22% rate since 2026-09-02 with one shape every time: the 40-session (12 in
CI) startup herd wedged at its own 240s backstop and died as a bare `TimeoutError`
with nothing attached — the pytest-timeout of 180s killed the process before the
test could report, so there was no test name, no `junit.xml`, and a second red from
`release_evidence`'s `pytest: null` that was pure consequence. The full
investigation is committed as
`audit/stage2/finding_F859_windows_herd_stall_rate.md`.

* **§7.1 — the wedge fails by name.** `tests/test_startup_herd.py` now catches the
  herd's own timeout and fails with which sessions never came back, the phase each
  one stopped in (`spawning proxy` / `initialized@Ns, awaiting tools/list` / `done`),
  the usual percentile summary, and the backend's own log — exactly what the
  neighbouring asserts already attach for the shapes they catch. The phase marker
  is what settles the finding's open question on the next red: whether
  `initialize` completed and `tools/list` never returned (§3.1), or the proxy
  never came up.
* **§7.2 — the integration cell's `pytest --timeout` is 300, not 180.** Above the
  herd's 240s backstop, like the transport cell already was, so the report from
  §7.1 can actually be written. Same defect class as F-780.
* **§7.3 — the confound is separated.** Draft PR #85 re-ran the gate on the last
  pre-F-856 main (`2da61c0`) three times on today's runner pool: 6/6 Windows herd
  samples green, against 15–22% red on post-F-856 trees the same days. The
  evidence points at F-856's 240.0s == 240.0s backstop identity, not the runner
  pool. §7.4 (decoupling the herd backstop from
  `REUSE_PATIENCE_SECONDS × MAX_STRETCH`) is a product decision and is
  deliberately NOT made here.

### Fixed — a spawn that failed after Chrome launched no longer leaks it (F-860)

A `spawn_browser` that failed AFTER nodriver had started Chrome but BEFORE it
handed a `Browser` back — nodriver's own *"Failed to connect to browser"* after
its `/json/version` polls, or the websocket's *"timed out during opening
handshake"* — left that Chrome running, untracked and invisible to
`list_instances`. The failure handler only ever stopped a `Browser` it held, and
`process_cleanup.kill_browser_process` returned early because tracking happens in
`_apply_post_launch`, after a successful launch. On a clone the cost was a stray
process tree until the next backend start's orphan reap. On `master` it was
worse: the leaked Chrome held the profile, so every later spawn cloned, the
master snapshot never refreshed, and nothing in `list_instances` explained why —
until a backend restart. Observed once under a 12-way concurrent spawn burst; the
evidence and the independent audit of the mechanism are in
`audit/stage2/finding_F860_failed_spawn_leaks_untracked_chrome.md`, committed
here.

* **The attempt's profile directory identifies the process.** The orchestrator
  holds no pid for a launch that raised; what it still knows is the
  `--user-data-dir` it launched on. The new `embedded/spawn_leak.py` leaf
  composes `process_cleanup`'s existing cmdline scan and escalating kill with the
  ONE fact that makes the reap safe: **only a browser that started at or after
  the attempt began is ours**. An explicit `user_data_dir` may name a profile a
  real Chrome already holds (its singleton is then exactly why the launch
  failed); that process predates the attempt and is spared. A browser on any
  other directory is never touched.
* **One teardown for both failure phases.** The cancel and error handlers in
  `spawn_browser` carried the same eleven lines twice; they now share
  `_teardown_failed_spawn`, which stops a held `Browser` as before and otherwise
  reaps by profile. The reap never raises: the caller still sees the launch
  failure, never a cleanup failure in its place, and a Chrome that refuses to die
  is logged, not fatal.
* Left alone on purpose: a failed clone attempt's directory is still released to
  the `auto_clean` sweep rather than deleted inline (bounded, and the sweep is
  the one home for that), and nothing changes for a spawn that failed before the
  launch was reached.

`browser_manager.py`'s LOC cap ratchets DOWN 1532 → 1529 (cap == actual): the
shared helper was paid for by collapsing four boilerplate `Args:/Returns:`
docstring blocks that only restated their signatures.

### Internal — three more sections leave `embedded/server.py` (plan_SERVERSPLIT slices 4–6)

No behaviour change and no tool renamed, added or removed: the served surface stays
byte-identical to `tests/goldens/tool_surface.json` at every commit, and all three
loaded identities of `server.py` (canonical import, bare-name spec load, runpy
`__main__`) keep building a full 94-tool app.

- **`tool_sections/dynamic_hooks.py`** (slice 4, 10 tools) — the only section with
  SYNCHRONOUS tool bodies, which is what this slice proves: `tool_registry`'s
  `_surrogate_safe_returns` branches on `inspect.iscoroutinefunction`, and its sync
  wrapper is now applied by `server.py`'s binding loop to a function whose
  `__globals__` is a section module. Zero shared dependencies beyond
  `rt.dynamic_hook_ai`, so the sync branch is proven in isolation. `server.py`:
  3014 → **2839** LOC (174 bodies plus the now-unused `dynamic_hook_ai` alias
  import).
- **`tool_sections/progressive_cloning.py`** (slice 5, 10 tools) — the first
  golden-backed section. Its two goldens
  (`tests/goldens/progressive_expand_styles.json`,
  `progressive_list_stored_elements.json`) belong to
  `progressive_element_cloner`, one layer BELOW the tool bodies, so a pure move
  cannot touch them; they are re-run byte-unchanged as part of the slice to prove
  exactly that. `server.py`: 2839 → **2660** LOC (178 bodies plus the now-unused
  `progressive_element_cloner` alias import).
- **`tool_sections/network_debugging.py`** (slice 6, 10 tools) — the first
  section to take a module CONSTANT with it: `_CAPTURE_OFF_NOTE`, which sat
  wedged between two tool bodies in `server.py`, now sits at the top of the module
  whose three `capture_note` tools are its only readers (the string is
  byte-identical; only its position moved). It is also the heaviest raw-`.fn`
  test coupling in the plan — `tests/test_server_network_tools.py` reaches fifteen
  call sites as `server.<tool>.fn(...)` — and every one of them is a
  module-attribute read the binding loop still satisfies, so none needed
  re-pointing. `server.py`: 2660 → **2391** LOC.

After slice 6, 43 of the 94 bodies have moved and `server.py` is down 951 lines
from the slice-0 baseline (3342), i.e. 1020 from the 3411-line god file the plan
started against. The LOC cap ratchets DOWN to the measured actual in every
commit and `tests/source_scan.py`'s floor ratchets UP by one, so a section module
dropped from `SECTION_MODULES` reads as a collapsed source set rather than a
legitimately smaller one.

### Internal — the extraction sections leave `embedded/server.py` (plan_SERVERSPLIT slices 7–9)

No behaviour change and no tool renamed, added or removed: the served surface stays
byte-identical to `tests/goldens/tool_surface.json` at every commit, and all three
loaded identities of `server.py` (canonical import, bare-name spec load, runpy
`__main__`) keep building a full 94-tool app.

- **`tool_sections/file_extraction.py`** (slice 7, 9 tools) — the to-file twin of
  `element-extraction`. The nine bodies were physically SPLIT in `server.py`, two
  above `extract_complete_element_cdp` and five below it, because that
  element-extraction body was misfiled among them; here they close up in their
  registration order and the stray is left for slice 8. The section's two goldens
  (`tests/goldens/file_based_structure_to_file.json`,
  `extract_element_structure_list_convert.json`) belong to
  `file_based_element_cloner`, one layer BELOW the tool bodies, so a pure move
  cannot touch them; they are re-run byte-unchanged to prove it. `server.py`:
  2391 → **2116** LOC (274 body lines plus the now-unused
  `file_based_element_cloner` alias import).
- **`tool_sections/element_extraction.py`** (slice 8, 9 tools) — the inline half
  of the cloner surface, and the plan's SECOND stray relocation:
  `extract_complete_element_cdp` was physically filed among the file-extraction
  bodies in `server.py` while registering into `element-extraction` all along,
  and now lives in its own section's module. Three of these bodies return
  through the SYNCHRONOUS `response_handler.handle_response` — awaiting it
  raises `TypeError` and silently broke these very tools once (F-202) — so this
  is the slice that proves that guard follows the bodies: it re-derives its AST
  scan from `tests/source_scan.py` instead of being hard-wired to `server.py`.
  The section's three goldens (`tests/goldens/extract_element_styles.json`,
  `cdp_complete_element.json`, `canonical_engine.json`) belong to
  `cdp_element_cloner`, one layer BELOW the tool bodies, and are re-run
  byte-unchanged. `server.py`: 2116 → **1748** LOC (367 body lines plus the
  now-unused `cdp_element_cloner` alias import).
- **`tool_sections/cdp_functions.py`** (slice 9, 13 tools) — the one section a
  runtime GATE switches off. Both gate sites stay in `server.py` (the
  module-scope `xpool_safe_mode` branch and the `__main__` block's
  `--xpool-safe` / `--disable-cdp-functions`) and both still run AFTER the
  binding loop, because `apply_disabled_sections` works by `mcp.remove_tool` and
  so can only remove tools that are already registered — plan_SERVERSPLIT R6.
  Verified against a REAL backend subprocess over HTTP rather than in process:
  control serves 94, `--xpool-safe` 81, `--disable-cdp-functions` 81 and
  `XPOOL_SAFE_MODE=1` 81 — exactly thirteen removed by each, identical to the
  pre-move baseline. `server.py`: 1748 → **1371** LOC (376 body lines plus the
  now-unused `cdp_function_executor` alias import).

After slice 9, 73 of the 94 bodies have moved and only `browser-management`
(8 tools) and `element-interaction` (12) are left in `server.py`, which is down
1971 lines from the slice-0 baseline (3342). As in every earlier slice the LOC
cap ratchets DOWN to the measured actual and `tests/source_scan.py`'s floor
ratchets UP by one (8 → 11), so a section module dropped from `SECTION_MODULES`
reads as a collapsed source set rather than a legitimately smaller one.

### Internal — the last tool bodies leave `embedded/server.py` (plan_SERVERSPLIT slices 10–11)

No behaviour change and no tool renamed, added or removed: the served surface stays
byte-identical to `tests/goldens/tool_surface.json` at every commit, and all three
loaded identities of `server.py` (canonical import, bare-name spec load, runpy
`__main__`) keep building a full 94-tool app.

- **`tool_sections/browser_management.py`** (slice 10, 8 tools) — the browser's own
  lifecycle. `spawn_browser` is the plan's largest single tool and carries the
  F-808/F-810 headed-visibility guard, which runs BEFORE its `try` and outside it so
  a spawn nobody could ever see refuses without first cloning a profile dir onto
  disk; it reads `rt.display_context.display_context()` for the refusal message and
  reaches `desktop_launch.can_deliver_headed_window()` through a function-local
  import, carried rather than hoisted. `spawn_browser` and `close_instance` are the
  two ends of the on-disk profile/clone lifecycle, so six calls land in
  `rt.clone_storage` — resolved at call time, which keeps
  `tests/test_clone_storage.py`'s "patch it THERE, not on `server`" pin true of a
  body that has left `server.py`. `get_instance_state`'s `# F-164 non-CDP` marker
  moved byte-unchanged with it, and `tests/test_cdp_timeout.py` follows it into the
  new file through `tests/source_scan.py` — load-bearing exactly here, because after
  this slice `server.py` contains no `asyncio.wait_for` at all. `server.py`:
  1371 → **986** LOC (377 body lines plus seven imports it was the last consumer of).
- **`tool_sections/element_interaction.py`** (slice 11, 12 tools) — the largest
  section and the last to move. `execute_script` is why it went last: it is the only
  body that reads three runtime knobs at once (`rt._script_rejection_reason` and
  through it `MAX_USER_SCRIPT_BYTES`, `rt.EXECUTE_SCRIPT_TIMEOUT`,
  `rt._clamp_timeout`), all resolved against `tool_runtime` at CALL time so
  `patched_server` still reaches a guard whose caller no longer lives in `server.py`.
  `take_screenshot`'s two function-local imports (`io`, `PIL.Image`) are carried as
  they stood, keeping Pillow off the module's import graph at binding time.
  `server.py`: 986 → **524** LOC (452 body lines plus thirteen imports it was the
  last consumer of).

**`embedded/server.py` now holds no tool bodies.** What remains is `mcp`, the
registry, the binding loop that registers all 94 functions once per execution of its
module body, `app_lifespan`, the four `@mcp.resource` handlers, the xpool-safe gate,
`build_arg_parser` and the `__main__` block — plus the migration alias block that
slice 12 deletes. The file is down 2887 lines from the 3411-line god file the plan
started against. Its LOC cap ratcheted DOWN to the measured actual in both
commits; `tests/source_scan.py`'s floor ratcheted UP to its FINAL value 13
(`server.py` + `tool_runtime.py` + all eleven section modules), and §5.5's
`MIGRATION_ALIASES` floor ratcheted DOWN 14 → 11 → 5, the five aliases left all
having a named reader. `SECTION_MODULES` is complete, so `SECTION_TOOLS`' key order
has settled back to the canonical one. The xpool gate was re-measured against a real
backend subprocess over HTTP — control 94, `--xpool-safe` 81,
`--disable-cdp-functions` 81, `XPOOL_SAFE_MODE=1` 81 — still exactly thirteen
removed by each, unchanged from the pre-move baseline.

### Internal — the split is complete; the scaffolding is gone (plan_SERVERSPLIT slice 12, closing)

**plan_SERVERSPLIT is COMPLETE.** All 94 tool bodies live in
`embedded/tool_sections/`, and this closing slice removes the migration machinery
that made the move reviewable. No behaviour change, no tool renamed, added or
removed: the served surface is still byte-identical to
`tests/goldens/tool_surface.json`, and all three loaded identities of `server.py`
still build a full 94-tool app.

- **The migration alias block is deleted.** Through slices 0–11 `server.py`
  re-exported a shrinking set of `tool_runtime` names, so a fake handed to
  `tests/conftest.py`'s `patched_server` had to be written into two places at once
  (a dual-patch guarded by an alias-identity pin). `server.py`'s own non-tool
  readers — `app_lifespan`, the four `@mcp.resource` handlers and the `__main__`
  block — now read `rt.<name>` exactly as a tool body does, so the dual-patch and
  the pin go with the block. `tool_runtime` is the one patchable home again, with
  no era to keep in step.
- **"One home" is a guard now, not a convention.** A new parametrized test asserts
  the four constructed singletons (`browser_manager`, `network_interceptor`,
  `dom_handler`, `cdp_function_executor`) are **not** attributes of `server`.
  An alias that came back would fail nothing else: every test would stay green
  while a `setattr` on `tool_runtime` silently stopped reaching whatever read the
  `server` copy. `tests/test_observability.py`'s four `_with_cdp_timeout` calls and
  two `debug_logger` reads are re-pointed to `tool_runtime`, and
  `tests/test_tool_module_reload.py`'s shared-runtime check now asserts through
  each identity's own `rt` binding.
- **`embedded/server.py` leaves `GRANDFATHER`.** The row is *deleted*, not merely
  satisfied: a grandfathered cap is a standing permission to exceed the budget, and
  the file — **523 LOC**, down from the 3411-line god file the plan started against
  — is governed by the 1000-LOC default like every other module. What is left in it
  is `mcp` and the registry, the binding loop that registers all 94 functions once
  per execution of its module body, `app_lifespan`, the four `@mcp.resource`
  handlers, the xpool-safe gate, `build_arg_parser` and the `__main__` block. The
  one import that is not a runtime read is `clone_storage`, kept as the positive
  delegation handle `tests/test_clone_storage.py`'s F-201 negative-surface pin needs.
- **Docs.** `CLAUDE.md`'s `server.py` / `tool_runtime.py` / `tool_sections/` rows
  and its "Tool count = 94" paragraph now state the finished shape (the count
  derives from `SECTION_TOOLS`, filled by `server.py`'s binding loop over
  `SECTION_MODULES`); `DESIGN.md` §8 gains the section-module corollary — *a module
  that holds tool bodies must not register them either*, with the zero-registration
  failure mode spelled out; `CONTRIBUTING.md` gains an "Adding a tool" section
  saying what that now means: a function in a section module and an entry in its
  `TOOLS` tuple.

### Internal — the first tool bodies leave `embedded/server.py` (plan_SERVERSPLIT slices 1–3)

No behaviour change and no tool renamed, added or removed: the served surface is
byte-identical to `tests/goldens/tool_surface.json` at every commit, and all three
loaded identities of `server.py` (canonical import, bare-name spec load, runpy
`__main__`) keep building a full 94-tool app.

Slice 0 shipped the machinery; these three slices are the first bodies to use it,
ordered smallest-and-most-isolated first so the mechanism is proven on three tools
before it is trusted with four hundred lines.

- **`tool_sections/cookies_storage.py`** (slice 1, 3 tools) — the smallest section
  that still exercises the whole shared-dependency set a body reaches for
  (`browser_manager`, `network_interceptor`, `_with_cdp_timeout`, `_require_tab`,
  `ToolError`). `server.py`: 3342 → **3248** LOC.
- **`tool_sections/tabs.py`** (slice 2, 5 tools) — the first section to use
  `_require_browser`/`_require_landing_ok` and the first to read a tuned knob
  DIRECTLY (`new_tab` hands `CDP_OPERATION_TIMEOUT` to `_require_landing_ok`),
  which is what proves a knob stays patchable from a section module: it is
  resolved against `tool_runtime` at call time, not bound at import. `server.py`:
  3248 → **3144** LOC (103 bodies plus the now-unused `_require_browser` import).
- **`tool_sections/debugging.py`** (slice 3, 5 tools) — the first slice that
  RELOCATES rather than only moves: `validate_browser_environment_tool` sat among
  the element-extraction bodies in `server.py` while registering into
  `debugging`, and joins its own section here, which is what makes module ↔
  section a clean 1:1. It is also the first slice to move a string a source-TEXT
  guard is pinned to (`MSG_EXPORT_TIMEOUT`, in `export_debug_logs`): slice 0's
  derived file set carries the pin into the new module, where an
  `inspect.getsource(server)` pin would now have passed over a file the message
  had already left. `server.py`: 3144 → **3014** LOC (128 bodies plus the two
  now-unused `platform_utils` imports).

After slice 3, 13 of the 94 bodies have moved and `server.py` is down 328 lines
from the slice-0 baseline; the LOC cap ratchets DOWN to the measured actual in
each commit, and `tests/source_scan.py`'s floor ratchets UP by one, so a section
module dropped from `SECTION_MODULES` reads as a collapsed source set rather than
a legitimately smaller one.

### Internal — the mechanism for splitting `embedded/server.py` (plan_SERVERSPLIT slice 0)

No behaviour change and no tool moved: the served surface is byte-identical to
`tests/goldens/tool_surface.json`, a new HARD golden taken in this commit.

`embedded/server.py` is a 3411-line god file whose 94 tool bodies are due to move
into one module per section. Slice 0 ships only the machinery that makes that move
safe, and the guards that prove it:

- **`embedded/tool_runtime.py`** — the one home for what a tool body reaches for
  beyond its own arguments (the four constructed singletons, the re-exported
  module singletons, the four tuned knobs and the script/timeout guards). A body
  resolves `rt.<name>` at CALL time against a module that is loaded once, so the
  whole surface has exactly one patchable seam no matter which file it ends up in.
- **`embedded/tool_sections/`** — the subpackage the bodies move into, carrying
  the contract that a section module never decorates its own tools.
  `SECTION_MODULES` is empty in this slice.
- **`server.py`'s binding loop** — registration is driven from `server.py`'s
  module body, so all three loaded identities (canonical import, bare-name spec
  load, runpy `__main__`) each build a full 94-tool app. A section module that
  decorated itself would register into the first execution only — and the existing
  94-count tripwire cannot see that, because `SECTION_TOOLS` is shared and would
  still read 94.
- **`tests/test_tool_module_reload.py`** — the detector for both failure modes,
  each demonstrated red in place: removing the registry's idempotent append yields
  `282 tools ... (3x registration)`, and moving one tool into a self-decorating
  section module leaves the second and third identities at 93 while the count
  tripwire stays green.
- **`tests/source_scan.py`** — four guards read `server.py`'s source TEXT
  (F-164 CDP-timeout discipline, F-202 call convention, the uvicorn run-config,
  the export-timeout message pin). A source-text guard does not fail when the code
  it polices leaves the file; it passes, over an emptier file. All four now derive
  their file set from one helper carrying a floor assertion.

`server.py`: 3411 → **3342** LOC, cap ratcheted down to the measured actual.

### Changed — the cloner subsystem joins the one error convention (F-858)

Every tool in this package reports failure by raising `ToolError`, so a client
sees a real error. The cloner subsystem did not: 29 sites across the engine, the
progressive adapter and the to-file adapter answered a failure by RETURNING
`{"error": ...}`, which reaches an MCP client as a **successful** call whose
result happens to contain the word "error". Those 29 now raise. Message text is
byte-preserved everywhere, so nothing a caller reads got worse.

Two of them were more than cosmetic:

* **`clone_element_to_file` with malformed `extraction_options`** returned an
  error dict while its sibling `clone_element_complete` — same argument, same
  `json.loads`, same failure — raised. Whether a bad option string was an error
  depended on which of two tools you called.
* **`*_to_file` swallowed a failed extraction.** It wrote the engine's error
  payload to a JSON file and answered with the normal
  `{file_path, extraction_type, summary}` shape and an all-empty summary — a
  file claiming to be a clone of an element that was never extracted, and a
  summary indistinguishable from a genuinely empty element. A failed extraction
  now propagates and writes nothing.

What deliberately did NOT change: a complete clone still survives one bad aspect.
`extract_complete_element` already gathered its six aspects with
`return_exceptions=True`, so a raising aspect lands in the same embedded
`{"error": ...}` record it landed in before — one isolation mechanism, not two.
The other five aspects still populate.

### Fixed — an edit recipe now says WHERE, and stops guessing WHY (F-857)

Three follow-ups recorded by the animation-v2 adversarial audit (PR #73), all in
the same seam: the payload knew the answer and printed a guess instead.

* **D6 — three causes, one wrong sentence.** A `var()`-indirect value, an
  animation declared in the element's own `style=""`, and a rule that lives in
  an adopted constructed stylesheet all degraded with *"its stylesheet is likely
  cross-origin, so there is nothing here to find/replace"* — a guess, and a
  wrong one in two of the three, which sends a weak model hunting through a file
  that is not involved. Each is now decided from a fact the collector already
  sent: the declared value names the custom property (`var(--dur)` →
  "change `--dur`'s own declaration"), `element.inline_properties` names the
  attribute, and a *witnessed* `cross_origin_stylesheet` warning — not the
  absence of a rule — is what licenses saying "cross-origin" at all, with the
  href it was witnessed on. With no such witness the message says what is
  actually left: a constructed sheet adopted at runtime, a shadow root's own
  `<style>`, or JavaScript.
* **Openable source location.** `rule_span` computed the offset of a rule inside
  the sheet and threw it away, so the strongest thing a recipe could say was
  "find this string somewhere in `<style> #0`". A recipe that carries a `find`
  now also carries `char_offset`, `line` and `column`, and its `sources` entry
  carries `open`: the url an editor opens (a linked sheet's href, else the
  DOCUMENT that contains the `<style>`) plus `offsets_in`, because offsets into
  a `<style>` element's text are not offsets into the HTML around it. A
  constructed sheet gets no `open` at all — a url there would be a fabricated
  address. Resolving a url to a path on disk stays with `extract_related_files`,
  the one URL→file answerer; the payload surfaces the halves rather than growing
  a second one.
* **D7 — `editable` was whole-record, and its absence read as yes.** A record
  whose keyframe declarations were applicable while every timing knob was a
  pointer emitted no verdict at all, so a reader that stopped at the flag
  concluded it could retime an animation it cannot. `editable` still answers
  "can ANY recipe here be applied"; `not_editable` now names the ones that
  cannot, and is omitted where nothing is a pointer.

Payload shape (SOFT golden, updated in the same commit): animation and
transition records always carry `editable`; `not_editable` is new; the recipe
`note` for "no rule declares this" is now short and defers to the record's
`not_editable_reason`, which carries the discriminated cause. `edit_protocol`
gains one `open` paragraph, stated once rather than per recipe.

`embedded/animation_source.py` is new — THE one home for *where a declaration
lives* (the locating, the openable location, and the three causes when it cannot
be located), extracted from `animation_edits.py` because the additions took that
file past the 1000-LOC budget. No cap was raised.

## 2.1.1

### Fixed — a starved machine no longer manufactures its own backend death (F-856)

On 2026-09-02, on a machine at 3,445 processes with the CPU pegged at 100%,
every Claude Code session sharing one backend saw `CONNECTION_CLOSED`. Nothing
had died. The product's own logs show the failure assembling itself out of two
halves that each look reasonable alone:

* **A timeout was treated as evidence by a prober that was not being
  scheduled.** F-820's confirmation gate correctly held off six times across
  eleven minutes — `backend on port 52554 was busy, not dead` — and then, on the
  seventh strike run, spent its whole 60-second patience without hearing the
  backend and returned `confirmed unusable`. The backend had not changed; the
  prober's 60 wall-clock seconds no longer contained 60 seconds of the attention
  the window was sized for.
* **The recovery that followed had a deadline the same starvation guaranteed it
  would miss.** The replacement backend was born at 12:37:47 and did not serve
  until ~12:39:41, because `process_cleanup`'s orphan reap ran *inside* the
  lifespan the first `initialize` awaits — ~90 seconds of it, several 5s
  force-kill waits per orphan — while the healing proxy held a 45s readiness
  budget. The heal could not have succeeded at any level of patience.

Both halves are fixed, and neither adds a knob or a second recovery path:

* **Patience is now spent in fairly scheduled seconds.** The reuse gate's own
  naps are the measurement — ask for 0.25s, wake at 0.25s + delta — so the
  process reads its own lateness with a monotonic clock and no system polling.
  Elapsed time is discounted by that lag before it is charged, bounded at 4x, so
  a window widens *only* in the conditions that make a narrow window wrong; on an
  idle machine the measurement is 1.0 and the behaviour is line-for-line what it
  was. One home (`embedded/scheduling_lag.py`), applied at one site — the gate
  three callers already share (the F-820 watchdog's confirmation, F-843's bridge
  verdict, F-807's cold-start grace). `proxy_selfheal` is untouched: starvation
  moves *when* a verdict is reached, never what happens after one.
* **Readiness comes before reaping.** `process_cleanup.activate()` still arms
  its atexit/signal handlers synchronously — one armed after the first browser
  exists was not there when it counted — and hands the reap to
  `embedded/serve_startup.py`, which runs it off the first-serve path. Nothing
  about the reap needed to precede the first tool call: ownership, not timing, is
  what makes it safe to kill a browser (F-808), the registry write drops reaped
  ids *by name* through the shared read-merge-write, and the temp-profile sweep
  already skips anything a live browser holds or anything younger than the orphan
  age.
* A **`proxy: patience extended under starvation`** lifecycle report (F-827)
  fires at most once per window, and only on material lag, so the
  CONDEMNED/HEALED/TEARDOWN series finally has a denominator for how often
  starvation nearly caused one.

Rejected on the way: "the recorded pid is alive, therefore not dead" as a veto
over a condemnation — a *wedged* backend (dispatch loop dead, socket open,
process resident) passes that forever, which is the exact failure F-301/F-501
exist for. That signal already has its one sound use inside the gate, as the
fast-fail for the genuinely dead. Also rejected: simply raising
`REUSE_PATIENCE_SECONDS` and `HEAL_ATTEMPT_SECONDS`, which buys starvation
tolerance by making every real hard-down slower to detect on every machine
forever.

Internal: the proxy's liveness watchdog moved out of `singleton.py` (at its LOC
budget) into `embedded/backend_watchdog.py`, taking both probes as arguments so
it stays a leaf; `singleton._watch_backend_liveness` remains as the wiring that
knows which probes are ours. `process_cleanup.py`'s budget was ratcheted DOWN,
1023 → 1017.

## 2.1.0

Animation extraction is rebuilt as **schema v2** (F-846..F-855), and the result
was then audited adversarially before shipping. The new capability plus the
breaking payload change for `extract_element_animations` is why this is a minor
bump rather than a patch.

### Fixed — five defects schema v2's own tests could not see (audit of PR #72)

An independent adversarial review audited the animation-parsing work from a
clean worktree, under the rule that nothing changes on a code-read alone: every
fix below is here because a new test reproduced it first, red on the merged code
and green after. All five share one signature — the payload was **confident and
wrong**, which F-850's own premise ranks below saying nothing — and in each case
the fact needed to catch it was already *in* the payload, just never read.

- **A `none` slot shifted every list after it.** Filtering
  `animation-name: fade, none, spin` down to the live names dropped the slot
  *index* along with the slot, so `spin` was handed slot 1's duration, delay,
  easing and iteration count, and its edit recipe addressed the wrong comma item
  of `animation-duration: 1s, 2s, 3s` — at `confidence: "high"`. F-847's
  list-cycling rule was applied correctly, to the wrong index. The list index
  now stays the CSS slot, while a record's `id` counts records, because
  `build_waapi` numbers live records from the record count and a hole here would
  collide with them.
- **`!important` was swallowed by the replace template.** For
  `animation-duration: 2s !important` the token was `2s !important` and the
  replacement `animation-duration: {{NEW_VALUE}}`, so applying the recipe
  silently dropped the priority — turning a retime into a cascade edit, and
  breaking F-852's promise that `replace` carries the rest of the declaration.
  Not a rare path either: `winning_rule` ranks `!important` first, so an
  important rule is the one a recipe most often points at. Spans are now taken
  against the value without its priority, at both knob branches and in the
  keyframe recipe.
- **`@layer` reversed the cascade unnoticed.** Ranking went `!important` →
  specificity → document order and never read `at_rule_context`, which the
  recipe itself carries. An unlayered declaration beats a layered one however
  specific the layered selector is, so a layered `#hero` outranked an unlayered
  `.hero` here and lost in the browser — and the computed-value cross-check
  cannot catch it when both declare the same value. Layer *order* is not
  recoverable (a bare `@layer a, b;` statement has no `cssRules`, so the
  collector's walk never sees it), so candidates spanning different layers now
  degrade to a rule pointer at `confidence: "low"` — the vocabulary the module
  already had for `:is`/`:where`.
- **The 20-recipe edit cap truncated silently.** `caps.truncated` reports
  animations and keyframes only, so 20 of 38 recipes arrived with nothing said —
  against F-853 and F-855, and leaving a model to conclude that the keyframes it
  can find no recipe for are not editable. A per-record `edit_cap_reached`
  warning now names a remedy the reader actually has: `EDIT_CAP` is not
  caller-settable, so the message points at the `@keyframes` block's
  `source_ref` and at narrowing the selector, rather than inviting a raise.
- **A shadow host was reported as static.** `getAnimations({subtree: true})`
  does not cross a shadow boundary and `document.styleSheets` does not list a
  shadow root's `<style>`, so a host whose shadow content was visibly animating
  returned `has_motion: false`, zero animations and not one warning. It does not
  have to be captured; it has to be admitted. A named
  `shadow_root_not_traversed` warning now says how many roots were skipped and,
  where the root is open, how many elements inside them are animating right now.

**Reported, not fixed** — both degrade safely, so neither emits a wrong value:

- Three distinct causes — a value behind `var()`, an inline `style=""`
  animation, and an adopted constructed stylesheet — all share the one fallback
  reason "likely cross-origin; edit that instead", which sends a reader hunting
  for a file that is not involved. The payload already carries the facts that
  tell the three apart.
- `editable` is a whole-record verdict, so a record whose timing knobs are all
  pointers but whose keyframes are editable emits no `editable: false`. Pinned
  as a test rather than changed.

**Tests:** 50 new. `tests/test_animation_v2_audit.py` adds 28 hermetic — 9
proved the defects above by failing on the merged code, and the other 19 pin
contracts that were already correct, each proved falsifiable by briefly mutating
the product (the red condition is documented in the file). Notably, `var()`
degradation survived removing `token_verdict` alone: it is defense-in-depth, and
only lied once the computed-value cross-check was also removed.
`tests/test_e2e_animations_edge.py` adds 22 against real Chrome, and its
load-bearing test checks **every** `find` literal against
`tests/fixture_app/animations_edge.html`'s own bytes read off disk, never
against a string the test composes — the one check Chrome's re-serialization
cannot pass by accident.

### Changed — the animations payload is sized for the model that reads it (F-853)

The caps added in F-849 bounded the payload and still produced something no
model could read. A page with 400 animated children returned **4,910,005 bytes**
— roughly 1.2M tokens, about 24.5 KB per animation record. A cap that prevents
unboundedness but yields an unconsumable payload has met the letter of the rule
and missed its purpose.

The same page now returns **31,646 bytes**, a 155x reduction, from three changes
each sized by measuring where the bytes actually went rather than by picking
round numbers:

* **The default caps drop to 25 animations and 20 keyframes** (from 200 and 60).
  An element with more than 25 animations *of its own* does not exist in
  practice — that cap is really a subtree bound — and 20 keyframes is four times
  over the `0/25/50/75/100` vocabulary, while keyframes were 75-83% of every
  oversized payload measured. Both are overridable per call as
  `max_animations` / `max_keyframes` — but only on the engine path,
  `clone_element_complete(extraction_options={"animations": {...}})`, and not as
  arguments to the two `extract_element_animations` tools (see the known
  limitation below). They are module constants and deliberately **not**
  `STEALTH_MCP_*` env knobs, being payload shape rather than deployment config.
* **The edit protocol is stated once for the payload** instead of once per
  recipe. The `how` sentence and `replace_placeholder` were 6,960 bytes of a
  single 24,759-byte record — 36% of its `edits` block — repeated verbatim. They
  now live in a top-level `edit_protocol`, and the per-call recipe cap halves to
  20.
* **Records the caller did not select are summarized.** The blowup is always the
  subtree: ask about a grid and every animated cell arrives at full weight. A
  descendant keeps its identity, timing, semantics and trigger — enough to decide
  whether to look closer — and drops keyframes, checkpoints and edit recipes.
  This is stamped in the record as `detail_level: "summary"`, never left as a
  silent shape difference: a model seeing `edits` on one record and none on
  another would otherwise conclude the second is not editable.

Truncation stays loud, and now fires far more often, so each warning says how
many were dropped and names a remedy the reader can actually act on: narrow the
selector, which works from every path, and — where the caller is on the engine
path — raise the cap. A truncated list also no longer reports stagger groups; a
stagger inferred from an arbitrary prefix of the animations is an artifact of
the cap, not a fact about the page.

A test pins a busy page's payload under a stated byte budget, so the sizing
cannot silently regress the way it did here.

The truncation message names a remedy the reader can actually act on. It first
said "raise it by passing `max_animations` to this tool", and the two tools a
model actually calls — `extract_element_animations` and its `_to_file` twin —
do not accept that parameter; a truncated payload is precisely when a model is
most motivated to follow the advice, so a remedy that gets rejected is worse
than none. It now leads with narrowing the selector (the only lever those
callers have) and names the option against the path it is genuinely settable
on. A test reads the real tool signatures, so the message and the parameters
cannot drift apart in either direction.

**Known limitation:** `max_animations` / `max_keyframes` are settable only on
the engine path — `clone_element_complete(extraction_options={"animations":
{...}})` — and not as arguments to the two `extract_element_animations` tools.
`server.py` is at its grandfathered line budget with no room to add them; they
become tool arguments when that module is split.

**Internal:** `animation_analysis.py` reached its 1000-line budget, so the live
`Animation` half moved to a new leaf, `animation_waapi.py` (timeline typing,
live timing and keyframes, and the declared-vs-live reconciliation). The shared
value types it and `analyze()` both need — `Caps`, `cap_message`, `warn` — moved
down to `animation_facts.py`. Behaviour is unchanged by the move.

### Fixed — an edit recipe now names the token to change and the rule that wins (F-852)

Two defects that compounded, both worse than a missing recipe.

**Every timing knob got the same `find`.** For a rule written as

    animation: pulse 2.4s cubic-bezier(.68,-0.55,.27,1.55) 0.3s infinite alternate both;

the duration, delay, easing, iteration-count and name recipes all carried that
entire declaration as `find`, each at `confidence: "high"`, differing only in
`current`. A model told "find this, replace it with the new duration" turns
`.card { animation: fade 2s ease; }` into `.card { 3s; }` — a file-corrupting
instruction delivered at the highest confidence the schema has.

A recipe now carries three things instead of one: the author's whole declaration
as `find`, the single `token` inside it that this knob owns, and `replace` — the
same declaration with only that token swapped for `replace_placeholder`
(`{{NEW_VALUE}}`). Applying it cannot drop the rest of the declaration, because
the rest is carried in the replacement. Times are read positionally, the way CSS
defines the shorthand (first `<time>` is the duration, second is the delay), and
the identified token is checked against what the browser computed before it is
offered. Anything ambiguous — an animation literally named `ease`, say — degrades
rather than rewriting the wrong part of a working declaration.

**The recipe could point at a rule that cannot change the rendering.** The rule
was chosen as the last document-order rule declaring anything `animation*`,
ignoring specificity and `!important`, while `current` came from computed style.
With `.card { animation: fade 2s ease }` before `#hero { animation-duration: 5s }`
it reported `current: "5s"` with a `find` inside `.card`. Selection is now
per knob and follows the cascade: `!important`, then specificity, then document
order. Two situations degrade instead of guessing. The first is a selector whose
specificity cannot be computed exactly from its own text, because it is borrowed
from something that text does not resolve: `:is`/`:where`/`:not`/`:has(S)` and
`:nth-child(An+B of S)` take it from their argument, and `&` takes it from the
parent rule — so under CSS nesting a best-effort count made `& .card` tie with a
bare `.card`, and document order then handed the win to a rule that cannot change
the rendering. The second is a winner whose declared value disagrees with what the
element computes, which means an inline style, a UA sheet or an unreadable
stylesheet is in charge. (Plain `:nth-child(2)` stays decidable.) Recipes
also carry `rule_selector` and `at_rule_context`, so the rule-scoped
`find_unique_in_rule` claim can actually be checked.

Transitions get the same treatment rather than an `editable: false`, and the
collector no longer ships every `@keyframes` block in the document — only those
something on or under the element references.

**Breaking:** the recipe shape gains `token`, `replace`, `replace_placeholder`,
`how`, `rule_selector` and `at_rule_context`; the prose note "change the X
component within `find`" is gone, superseded by `token`/`replace`. The
`extract_element_animations` docstring no longer describes `find` as "verified
unique in its rule" — that claim only ever held for the recipes reporting
`find_unique_in_rule: true`.

### Changed — every derived animation field now carries the confidence it was derived with (F-850)

Ten separately reported defects in the animations schema shared one root cause:
confidence was stamped **after** the fact. The code wrote
`easing_confidence: "high"` onto whatever a heuristic returned — including a
fall-through branch that had decided nothing — the edit recipes defaulted to
`"high"`, and the live-animation path hardcoded `warnings: []`. The honesty rule
says every derived field carries a confidence or is omitted; the code said it and
then routed around it.

Derivations now return their value and their confidence together, so a branch
that reached no conclusion cannot inherit a caller's optimism. Where the honest
answer is "I do not know", the field is **omitted** rather than emitted hedged.

**Breaking:** `semantics.motion_kind` and `semantics.easing_class` are now
claim objects — `{"value": "overshoot", "confidence": "high"}` — instead of bare
strings, as is `transitions[].easing_class`. `semantics.easing_confidence` is
gone; the confidence lives inside the claim it belongs to.

Concrete consequences:

- `cubic-bezier(0.1, 0.9, 0.9, 0.1)` (fast at both ends) was classified
  `"linear"` at `"high"` confidence. It has no name in this vocabulary, so it
  now has none.
- `semantics.easing_class` read only the animation-level curve. An animation
  whose keyframes each declare their own `animation-timing-function` reported
  that unused curve confidently while its own `checkpoints[].between.segment_easing`
  said otherwise. Segments that disagree now report `"per-keyframe"`.
- `transform: translateX(10px) scale(1.2)` was classified `"scale"` alone
  (first-match-wins substring scanning), and `matrix3d(...)` was asserted to be
  a `"translate"`. Transform functions are now read as functions; a matrix is
  not decoded rather than guessed at.

### Fixed — caps, checkpoints, delays, triggers and stale options (F-851)

- **Caps are enforced and surfaced.** `include_subtree` defaults on, so one call
  can pull in hundreds of live animations; that path had no cap at all while
  `caps.truncated` reported `false`, and keyframes were cut to the cap silently.
  Both now stop at the cap and say so in `warnings`.
- **Checkpoints respect `animation-direction`.** With `reverse` or
  `alternate-reverse`, `time_ms` claimed offset 0 renders at t=0 — where the
  element actually shows the 100% keyframe. A non-zero iteration-start now omits
  `time_ms` entirely with a warning naming why.
- **A negative delay is not a wait.** `animation-delay: -0.5s` produced
  `active_start_ms: -500` and the prose "after a -0.5s delay". It starts
  immediately, already 500ms in, and now says so.
- **`pending_animations` no longer advises an impossible edit.** For
  `.gallery .card` matched against a `.card` outside any `.gallery`, it said "add
  the 'gallery' class to run it" — which cannot make that rule match. Only a
  class on the element's own compound selector is offered; an ancestor or sibling
  requirement is described as one.
- **`prefers-reduced-motion: no-preference` no longer fires the reduced-motion
  warning.** The check matched the feature name as a substring, so a block that
  applies only when motion IS allowed got a warning whose remedy is backwards.
- **Staggers that are not staggers.** Identical delays across siblings produced
  `{uniform: true, delta_ms: 0.0}`, and an unreadable delay was coerced to 0
  before differencing, turning an unknown into a confident invented spacing.
  Neither is reported now.
- **`editable` is mandatory wherever there are no usable recipes**, whatever the
  record's kind — absence read as "editable". Transitions now carry edit recipes
  of their own, or an explicit `editable: false` with a reason.
- **A retired extraction option degrades instead of destroying the whole clone.**
  `extraction_options={"animations": {"analyze_keyframes": True}}` (a real v1
  option) bound against the new signature and raised `TypeError` at the call
  site — before any coroutine existed, so the per-aspect isolation never saw it —
  turning one stale string into a single error payload for the entire complete
  clone, losing structure, styles, events, assets and related_files. Unknown
  per-aspect options are now dropped and reported in that aspect's `warnings`,
  naming the option and its replacement.

### Fixed — edit recipes pointed at text that is not in your stylesheet (F-849)

The `find` literals in `edits[]` were built from Chrome's `cssText`, which is a
re-serialization rather than the author's source. For a rule written as

    animation: pulse 2.4s cubic-bezier(.68,-0.55,.27,1.55) 0.3s infinite alternate both;

Chrome reports it with the animation NAME moved to the end, `.68` expanded to
`0.68`, spaces added after commas and a `running` keyword injected — so the
recipe advertised `confidence: "high"` for a string that occurs zero times in
the file. Same for values: `opacity: .8` became `opacity: 0.8`. A find/replace
found nothing, which is the failure mode the honesty rule exists to prevent
(the edit fails safely, but M10's entire value proposition was gone).

Recipes are now resolved against the author's real bytes, read from
`<style>` elements via `ownerNode.textContent` — nothing is re-fetched over the
network. A `find` is emitted only when the declaration was located in that text,
scoped to the rule's own span (and, inside `@keyframes`, to the individual
keyframe block, so a recipe for the `100%` frame stops returning the `0%`
frame's declaration). Where the author's text is unavailable (a linked or
cross-origin sheet) or the rule is ambiguous (the same selector declared twice),
the recipe degrades to a rule pointer with `confidence: "low"` and no `find`;
Chrome's form is still carried, but as `computed_declaration`, which is never a
find target. A `sources[]` entry now reports `source_text_available` and carries
the author's `source_text` when it is readable.

Two related honesty fixes: an animation applied through a pseudo-element rule
(`#hero::before`) came back with `edits: []`, no `editable: false` and no reason
— silence where its rule was sitting in the same `<style>` block; it now gets
real recipes, and any animation that genuinely has nothing to edit says so.
`keyframes[].raw_css_text` is renamed to `computed_css_text`, because it was
never raw author text and the name invited exactly the mistake above.

**Breaking:** `keyframes[].raw_css_text` → `computed_css_text`;
`sources[].css_text` → `computed_css_text`.

### Fixed — animation keyframes arrived as unusable serialization garbage (F-846)

`extract_element_animations` returned a nested object from `tab.evaluate`, and
`tab.evaluate` deep-serializes anything non-primitive: `keyframe_rules` reached
callers as `{"type": "object", "value": [["pulse", {...}]]}` rather than as
keyframes. This is the same hazard class as the fixed F-844 viewport bug, and
it is why nothing downstream could depend on the field. The page now builds one
`JSON.stringify` payload and the engine `json.loads` it, so a keyframe arrives
as a real parsed object with a numeric `offset` and a property map.

`Infinity` is normalized to the string `"infinite"` in the page *before*
stringify: `JSON.stringify` silently turns it into `null`, and a null reads as
"unknown" rather than "forever".

### Fixed — keyframes came back empty whenever an element had 2+ animations (F-847)

The lookup compared the whole computed `animation-name` list — the literal
string `"pulse, spin"` — against each `CSSKeyframesRule.name`. It therefore
matched nothing in exactly the case the feature exists for. Animations are now
split into one record per animation, with the CSS list-cycling rule applied
where it belongs (a single `animation-delay` against two names now gives both
animations that delay, instead of dropping one). The UA-default `all 0s ease
0s` transition every element reports is suppressed, so `transitions` carries
motion rather than noise.

### Added — animation extraction rebuilt for models that have to edit the CSS (F-848)

Schema v2, aimed at a consumer that will open the stylesheet and change it. Per
animation: a generated `summary`; `semantics` (motion kind, easing class);
`timeline` typed `time`/`scroll`/`view`; `timing` with every duration as a
`*_ms` number beside its `*_raw` CSS token; `derived` (cycle, active window,
total, stagger deltas) so no arithmetic is needed; `trigger` attribution;
resolved `keyframes`; `checkpoints`; and `edits` — per knob, the file plus a
`find` literal *verified unique in its rule*, which turns an edit from CSS
comprehension into find/replace. Alongside them: `interactions[]`, the
precomputed conflicts with remedies (a scroll-driven animation whose duration
edits would do nothing; two animations writing one property; an inline style
that overrides the rule you were about to edit), `sources[]` with stylesheet
href and rule path, and named `warnings[]` where a cross-origin sheet used to
be swallowed by a bare `catch {}`.

`getAnimations({subtree: true})` is now covered, so a running
`element.animate()`, a `::before` animation and descendant animations are
reported at all — previously the payload said an element was static while it
was visibly moving. A live animation with no CSS declaration is marked
`editable: false` with the reason, because editing CSS would not affect it.

Every derived field is emitted only when it is mechanically decidable, carries a
`confidence`, or is omitted — no value is interpolated by this tool and
presented as if it were measured.

**Breaking:** `css_animations`, `css_transitions` and `keyframe_rules` are
removed (the last of these only ever carried the F-846 garbage). The
`include_css_animations` / `include_transitions` / `include_transforms` /
`analyze_keyframes` arguments are replaced by `include_subtree` and
`include_waapi`; the removed flags gated v1 keys that no longer exist, and the
stylesheet walk they toggled now also feeds sources, triggers and edit recipes.

## 2.0.9

### Fixed — a backend that dies with a call in flight now heals instead of disconnecting (F-843)

The F-838 self-heal had a blind spot that turned out to be THE remaining
user-visible disconnect: it only healed deaths the ~12 s liveness watchdog got
to condemn. A backend that died *while a client call was in flight* broke the
HTTP bridge in milliseconds, and the bridge's own teardown cancelled the
watchdog before it could reach a verdict — so the proxy took the pre-F-838
exit and the session was dead ~1 s after the kill, every time (idle sessions
healed fine, which is why the gap survived testing). F-838's own motivating
incidents — the OOM crash, the CTRL_BREAK — were fast deaths it never covered.

The discriminator is now "did the backend leg end for a reason recovery
answers", not "did the watchdog condemn it". A bridge that breaks after the
backend had genuinely served us runs the same identity+readiness confirmation
the watchdog's own verdict phase uses: confirmed gone → the existing heal loop
(same `ensure_server_running`, same cold-start lock, same flap budget);
still alive → re-bridge quietly. Client-gone and never-became-ready keep their
honest exits. The F-827 lifecycle reports gain a `cause` field
(`watchdog` / `connection_lost` / `connection_reset`) so the two witnesses are
distinguishable in telemetry — closing the observability blind spot where a
fast death tore down before reporting anything at all.

### Fixed — `get_instance_state` reported `partial: true` on every call (F-844)

Three stacked bugs, each able to spoil the whole state read: the cookie
collection called `.get("cookies", [])` on nodriver's already-deserialized
`list[Cookie]` (an `AttributeError` on every call since the nodriver
migration); behind it, the viewport `tab.evaluate` of an object literal comes
back CDP deep-serialized (`[['width', {...}], ...]`) rather than as the object,
failing `PageState` validation; and a fractional `devicePixelRatio` (Windows
125 % scaling, Retina) failed the `dict[str, int]` viewport annotation.
Cookies now serialize via `Cookie.to_json()`, the viewport read asks the page
for a `JSON.stringify(...)` string (the one shape deep serialization passes
through), and the viewport model admits floats. Verified over real Chrome +
real stdio: `partial: false` with genuine cookies and viewport.

### Fixed — closing the active tab no longer strands the instance on a dead tab (F-845)

`close_tab` sent `Target.closeTarget` and returned without re-pointing the
stored active tab, so every subsequent tab-scoped tool on that instance hit
Chrome's DevTools endpoint with the dead target id — surfacing as the baffling
`server rejected WebSocket connection: HTTP 500` until a manual `switch_tab`.
Closing the active tab now re-points to the first surviving target under the
instance lock (the closed id excluded explicitly — nodriver's own target list
drops it only on a racing `Target.targetDestroyed` event); closing a
non-active tab pays nothing; closing the last tab leaves the typed
"no tab" error instead of a lie.

### Documented — python `mcp`-SDK clients tree-kill the shared backend on close (F-842)

The official python SDK's stdio client terminates the launched server's whole
process tree on close. Our detached shared backend is still in the
lock-winning proxy's tree, so closing that one session kills the backend under
every other session. Claude Code does not tree-kill, so production is
unaffected — but every python-SDK harness and third-party integration is.
Filed with a proposed double-spawn fix direction
(`audit/stage2/finding_F842_python_client_tree_kill_kills_shared_backend.md`);
not fixed in this batch.

## 2.0.8

### Fixed — the boot log no longer grows without bound (F-830)

`~/.stealth-mcp/logs/backend-boot.log` reached **794 MB** on a single developer
machine: ~13 million uvicorn HTTP access-log lines — mostly the client
watchdog's ~2 s probe of every live stdio proxy — appended to one shared file
across every backend the machine had ever started. Nothing could rotate it: the
file is a raw `Popen` stdout/stderr redirect, so the running backend holds its
descriptor for life, an in-process rotating handler never sees those bytes, and
an external rename either fails (Windows) or leaves the child writing to the
old inode (POSIX). The age-based log pruner skipped it too, because a live
backend refreshes its mtime continuously.

Fixed on both sides. The backend's uvicorn run-config now sets
`access_log=False`, so the per-request spam is never emitted — tool calls are
still logged, with a correlation id and a duration, by the existing
`stealth.backend` logger into the size-rotated per-pid file. And the launcher
rolls the boot log aside when it exceeds 16 MB, keeping two numbered siblings:
`singleton._start_server_process` does it on the line where it opens the file
for a *new* backend, which is the only moment in the system's life at which
that rotation is safe. Both the setting and the rotation live in
`logging_setup.py`, the observability spine. An existing oversize file is
rolled at the next backend spawn; the `.1` sibling it becomes can then be
deleted freely, because nothing holds it open.

### Fixed — the log pruner no longer destroys crash post-mortems (F-840)

`prune_old_logs` swept purely on recency, and that is backwards for exactly
the files that matter: a *live* backend keeps refreshing its log's mtime, while
a *dead* one never does, so the sweep preferentially deleted the logs of
processes that had crashed. On 2026-08-30 an OOM-killed worker's
`backend-<pid>.log` and `backend-<pid>-fault.log` were gone by the next
morning and the investigation started blind — the fault log especially, since
`faulthandler` writes it at the C level for exactly the hard crashes that leave
no other trace.

Dead-backend logs now get a retention exemption. The three most recent backend
log sets (the per-pid log, its rotations and its fault log) are kept whatever
their age, and no `*-fault.log` younger than 14 days is ever pruned. The
exemption is deliberately narrow: proxy logs, older surplus backend sets and
`backend-boot.log`'s own rotations are still swept exactly as before, so this
cannot re-open F-830. The backend's startup line also now records its `argv`,
so a post-mortem can tell a console-attached `serve --http` birth from the
detached spawn path.
### Fixed — the stdio proxy reports to Sentry: condemnations, heals, teardowns and evictions now ship (F-827)

`sentry_init()` had exactly two callers — the HTTP backend and the ops CLI. The
stdio proxy had none: the thin entrypoint's stdio branch returns after
`run_stdio_proxy()` and never reaches the `runpy` load that would have brought
the backend's own init into the process. So the one component that owns the
liveness watchdog, the eviction decision and (since F-838) the heal loop — the
component that *decides to disconnect you* — reported nothing at all. The whole
2026-08-30 disconnect saga (F-820 / F-829 / F-838 / F-839) had to be
reconstructed from local log files on one machine; every other install produced
silence.

The proxy now initializes error reporting in its own branch, and only there:
placing it at the top of `main()` would run a *second* init in the same process
the moment `runpy` loads the backend, which is a class of bug this repo has
already paid for once. Because `sentry_sdk` costs ~1.5–2.5 s to import and
initialize — and the proxy's whole value is answering the client's `initialize`
locally and instantly — the init runs on a daemon thread instead of ahead of
the handshake, the same way the backend cold start already does. The proxy's
log handler is now installed in the same place, before the cold-start thread
that writes to it.

Four transitions now ship as structured events: a backend **condemned** by the
watchdog (with the strike timing), a **heal** that re-bridged onto a
replacement (old port → new port, generation), a heal that failed and **tore
the session down** (the only user-visible disconnect left after F-838, reported
as an error), and a backend **evicted for a genuine source change** — never for
F-829's unreadable digest. Every existing log line keeps its exact level and
text; the reports piggyback, they do not replace. Reporting still honours
`STEALTH_MCP_NO_ERROR_REPORTING`, still passes through the one PII scrubber,
and no capture path can raise: a telemetry call that throws cannot cost you a
backend.

Full write-up: `audit/stage2/finding_F827_proxy_invisible_to_sentry.md`.

### Fixed — a file the OS could not read no longer counts as "you edited the source" (F-829)

Reuse identity is the package version plus a SHA-256 of the package's `*.py`
source, and the hash used to return `""` for any OS read error — the same value
the reuse gate reads as "does not match". So a single unreadable file (this
tree lives under OneDrive, where a file being synced is briefly locked) made a
healthy shared backend look source-stale: the next session's cold-start lock
terminated it, disconnected everyone on it, and logged `backend stale (source
changed), evicting` for an edit that never happened. A backend that was
*spawned* during such a hiccup recorded `""` and was then guaranteed to be
evicted by the following session.

The fingerprint now has the third state it always needed. A failed read is
retried three times, 50 ms apart, and only then yields `None` — "unreadable",
which `backend_registry.fingerprint_mismatch` (the one reading of that field)
treats as *unknown*, never as a mismatch: nothing is evicted, no rival backend
is started, and the WARNING names the real cause (`source fingerprint
unreadable: <error>`) instead of blaming a source change. A backend recorded
while the source was unreadable stamps the sentinel deliberately, so the same
"unknown" rule applies to it later. A genuine digest mismatch, a version
mismatch, and a legacy record with no digest all still evict exactly as before.

Full write-up:
`audit/stage2/finding_F829_transient_fingerprint_read_evicts_healthy_backend.md`.

### Fixed — a closing terminal can no longer take the shared backend down with it (F-839)

On 2026-08-30 at 18:43:57 the backend serving every live session — healthy,
its last tool call completed normally two and a half hours earlier — logged
`Received signal 21, initiating cleanup...` and shut down cleanly. Signal 21
on Windows is **SIGBREAK**, a console control event: it can only arrive from a
shared console. Four proxies then confirmed a genuinely dead backend within
thirteen seconds and every attached Claude session disconnected at once. This
is the residual "stealth randomly disconnects" left after 2.0.7's F-820 fix:
that one stopped *false* condemnations of a busy backend; this one stops the
backend actually dying for a reason it was never supposed to be reachable by.

Nothing in the product sends SIGBREAK. Eviction and the `stop` / `restart`
verbs all terminate through `TerminateProcess`, which runs no signal handler
at all — so honoring SIGBREAK served only accidental, session-scoped killers:
a terminal closing, or a client killing its child process tree on exit. One
process shared by N sessions had its lifetime tethered to one of them.

The backend now installs `SIG_IGN` for SIGBREAK. SIGTERM and SIGINT keep the
F-809 hand-off unchanged, so every deliberate stop — including Ctrl+C on a
foreground `serve --http` — behaves exactly as before.

### Fixed — a dead backend no longer takes your session with it (F-838)

When the liveness watchdog confirmed the shared backend was genuinely dead (not
merely busy — that distinction is F-820's and is untouched), the stdio proxy
logged `backend became unreachable; tearing down for reconnect` and exited, on
the assumption that the MCP client would respawn it. Clients do not reliably
respawn a stdio server mid-session, so every real backend death — an OOM crash,
a console `CTRL_BREAK` on a backend born through the foreground `serve --http`
path — showed up as a dead `stealth` server until you reconnected by hand.

The proxy now **heals in place**. On a confirmed death it obtains a replacement
through the very same startup path it used at boot — the same reuse gate, the
same F-808 adoption order, the same cold-start lock — and re-bridges onto it
with a fresh `initialize` handshake, while your stdio connection never drops.
When a shared backend dies and every proxy on it reacts at once, that lock does
what it already does for a startup herd: one cold-starts, the rest adopt.

Calls that were in flight when the backend died are answered with a clear error
naming the method, and are deliberately **not** replayed against the
replacement. Healing is bounded (two attempts, and at most three back-to-back
recoveries before a long-lived generation earns the budget back); when it is
spent, the pre-existing teardown runs exactly as before. Net effect: one slow or
failed call instead of a dead server. New home: `embedded/proxy_selfheal.py`.

Full write-up: `audit/stage2/finding_F838_proxy_exits_instead_of_healing.md`.
### Fixed — concurrent `spawn_browser` calls no longer kill each other's browsers (F-834)

Under an agent fleet (several clients spawning against one backend) most
spawns failed with nodriver's `Failed to connect to browser … you need to pass
no_sandbox=True`, and — worse — a spawn occasionally returned `state: "ready"`
with an `instance_id` whose browser was dead by the very next call. The client
had done nothing wrong: it was the product's own cleanup doing the killing.

The retry/fallback profile clone was named `{base}-{os.getpid()}-{suffix}`.
That pid is the **backend's**, identical for every concurrent spawn in the
process, and the only guard — "does a browser already run in this directory?" —
is false for *all* of them during their pre-launch window. Every loser of the
master-profile race therefore copied into and launched Chrome from the **same**
directory; then a deferred profile delete fired against that shared path and
removed it out from under the one attempt already reported ready.

Three layers, so no single one has to hold alone:

- **Per-attempt directories.** `clone_storage` now stamps a monotonic
  per-attempt token into the name, and consults the existing in-flight
  reservation set (`_protect_clone_dir`) as well as liveness when choosing a
  directory. Liveness is a check, not a reservation — the `-{pid}` /
  `-{pid}-{index}` ladder had the same hole and is gone with it.
- **Cleanup ownership, re-asked at fire time.** `cleanup_deferred_profiles`
  deferred these deletes arbitrarily long ago, so it no longer trusts the
  live-profile snapshot it took at sweep start, and no profile directory a
  *live tracked instance* owns is deleted for another instance's sake — the
  skip is logged.
- **Honest error text.** A spawn that raced siblings now says so and explicitly
  disowns nodriver's root/`no_sandbox` advice, which is a red herring for this
  failure mode and cost two independent diagnosing agents real time. New leaf
  `embedded/spawn_contention.py`, appended at the same one composition site as
  F-811's exhaustion hint.
### Fixed — a page whose JavaScript throws no longer crashes `get_page_content` (F-822)

nodriver's `Tab.evaluate` **returns** the CDP `ExceptionDetails` record in the
value's place when the evaluated JS throws, instead of raising — and returns a
bare `RemoteObject` whenever the value is falsy. F-795 installed the one guard
for that on the `execute_script` path; `dom_handler.get_page_content` calls
`evaluate` three more times, unguarded, so on any page where `document.body` is
null (a bare XML/JSON document, a page caught mid-navigation, a CSP-blocked
eval) a CDP dataclass landed under `text` — and the large-response handler's
very first act, `json.dumps`, died on it:
`TypeError: Object of type ExceptionDetails is not JSON serializable`. The CDP
work had already succeeded; the call died while *measuring* the answer.

The fix is one conversion at the transport boundary, not a per-tool check:
`response_handler.json_safe` returns a payload unchanged when it is already
pure JSON data and otherwise converts every foreign object to plain data,
preferring the object's own `to_json()` so a converted record still carries its
real `text` / `exception` / `className`. `handle_response` applies it once,
before the size estimate, covering both exits (inline and spilled) and all six
call sites. `estimate_tokens` and the spill write also take `default=str`:
measuring or storing a payload must never be able to fail the tool that
produced it. Deliberately a *converter*, not `tool_errors._require_js_value`'s
raise — a page whose `innerText` threw still has real HTML, URL and title to
return. Details in
`audit/stage2/finding_F822_estimate_tokens_crashes_on_cdp_objects.md`.

### Fixed — responses too big to deliver are no longer too small to divert (F-837)

The inline/file threshold sat *above* the MCP client's practical token ceiling,
so there was a dead band. Measured live on 2026-08-30: a **59,734-char**
response came back inline and the client rejected it with "result exceeds
maximum allowed tokens", while 138.91 KB and 282.83 KB diverted to file
correctly. The caller got neither the content nor a file path.

Two compounding errors: the 20,000-token ceiling was too high, and the
`len // 4` estimate is optimistic for the markup-heavy payloads this handler
carries — the rejected response estimated at just 14,933 tokens. The new
`INLINE_TOKEN_CEILING = 10_000` is derived from that failure rather than
rounded to it: the rejection proves under ~2.4 chars/token against a 25,000-token
client cap, so taking 2.0 chars/token as the worst case and budgeting 20,000
real tokens (80% of the cap) gives 10,000 estimated tokens, about 40,000 chars.
The regression size now clears the threshold by 49%; the two already-diverting
sizes still divert; small responses are untouched. Pinned by tests using the
measured 59,734-char size. Details in
`audit/stage2/finding_F837_inline_threshold_above_client_ceiling.md`.

### Fixed — half an emoji in page content no longer destroys the whole tool result (F-823)

Sentry, on `execute_script`: `PydanticSerializationError: Error serializing to
JSON: UnicodeEncodeError: 'utf-8' codec can't encode character '\ud83d' in
position 5811: surrogates not allowed`. `\ud83d` is the *high half* of an emoji
pair — what a page hands back whenever a JS `slice`/`substring` (which indexes
by UTF-16 code unit) cuts between the two halves of a `😀`, or content
arrives mis-decoded. Python's `str` stores it happily; UTF-8 has no encoding
for an unpaired surrogate, so FastMCP's serializer
(`pydantic_core.to_json(data, fallback=str)`) raised and the entire result was
lost — including the ~5,800 characters of good content in front of it.

The repair is one string policy at the one boundary every tool return travels:
`response_handler.surrogate_safe` rewrites each unpaired surrogate to a single
U+FFFD REPLACEMENT CHARACTER and returns the payload **unchanged, by identity**
when there is nothing to repair, and `tool_registry.section_tool` — already the
single registration chokepoint — now applies it to the return of all 94 tools.
It could not live in the large-response handler: `execute_script` and 86 other
tools never touch it, and F-822's `json_safe` probe (`json.dumps`) *succeeds*
on a lone surrogate, because serializable and encodable are different
properties. `json_safe` now calls the same helper, so the file-fallback spill
path and its caller-supplied metadata get one policy rather than a second
implementation.

Deliberately narrower than `json_safe`: this touches strings only and returns
every other leaf by identity, so no tool's payload shape changes. Valid emoji
and other astral characters pass through byte-identically — CPython stores them
as one code point, never as a pair, so a surrogate in a payload is always
broken. U+FFFD rather than `errors="replace"`'s `?`, so the loss is visible and
not confusable with a question mark the page really contained. Details in
`audit/stage2/finding_F823_lone_surrogates_crash_tool_returns.md`.
### Fixed — advertised XPath selectors now work in every tool that advertises them (F-831, [#15](https://github.com/DevinoSolutions/stealth-chrome-devtools-mcp/issues/15))

Seven element-interaction tools document their `selector` parameter as "CSS
selector or XPath" — `query_elements`, `click_element`, `upload_file`,
`type_text`, `paste_text`, `get_element_state`, `wait_for_element`. Only
`query_elements` honoured one, and it did so through its own
`selector.startswith("//")` branch calling `tab.xpath` **inside the tool path**.
The other six handed the XPath string to `DOM.querySelector` as if it were CSS
and failed. A user reading the tool schema had no way to tell which was which.

Choosing between the two selector *languages* is part of resolving a selector,
so it now lives in `element_resolution` — the one home selector resolution
already routes through:

* `xpath_expression` / `is_xpath` are the one place the choice is made, purely
  syntactically. An explicit `xpath=` prefix (case-insensitive, stripped before
  dispatch) is XPath; otherwise a selector whose first non-space character is
  `/` or `(` is XPath — `//a`, `/html/body`, `(//div)[1]`, and everything the
  deleted branch accepted. No CSS selector may begin with either character, so
  nothing is taken from CSS. `#id`, `.cls`, `div > a` stay CSS, including
  `./div` (use `xpath=./div` for the relative form).
* `resolve_element`, `resolve_elements` and `query_selector_all` all dispatch,
  and all run the XPath call inside the **same** retry/race-recovery the CSS
  paths use — one classifier, one loop, one bound, both languages. An XPath in
  `query_elements` previously got none of that recovery, so a DOM mutation
  mid-query surfaced a raw CDP `-32000` to the caller.
* The `query_elements` branch is **deleted**; it now resolves like every other
  tool. Its returned shape is unchanged and pinned.

Also fixed in passing: `select_option`'s `value`/`index` arms re-resolved the
selector a second time with `document.querySelector(...)` in the page. They now
act on the element already resolved, so they cannot silently match nothing and
still report success.

### Fixed — the nodriver race classifier now reaches `navigate` (F-824)

F-817 taught `element_resolution` to recover from nodriver's two known races:
the CDP `-32000` stale-document error, and the `KeyError(<cdp event class>)`
that `Tab.wait`'s bare `del self.handlers[evt_dom]` raises when two waits
overlap on one tab. Every selector-driven tool inherited that recovery —
**but `navigate` never resolves a selector**, so it never passed through it.
It classified its own errors from a substring list ("connection dropped",
"target closed", …), and a `KeyError` whose argument is a CDP event class
matches none of them: `STEALTH-CHROME-DEVTOOLS-MCP-3N` is exactly that error
escaping `navigate` → `tab.get(url)` → `Tab.wait` → `remove_handler` on the
first of its two attempts, as a raw `KeyError` at the caller.

The fix is reach, not a second classifier. `element_resolution.recoverable_race`
is now the public, single home for "is this one of the known nodriver races",
and `BrowserManager._is_recoverable_navigation_error` asks it instead of
re-listing the signals. Retry budgets are untouched on both sides: `navigate`
still makes at most two attempts, `element_resolution` still re-resolves at
most three times. A genuinely fatal navigation error is still refused on the
first attempt.

### Fixed — a stale document that says "DOM Error while querying" is now recovered (F-828)

The stale-document classifier matched one exact CDP message, "Could not find
node with given id". Chromium has a second reply for the same situation: when
the query reaches the renderer and fails there, Blink answers with its blanket
`DOM Error while querying`. Two live Sentry issues are that message
(`STEALTH-CHROME-DEVTOOLS-MCP-3F`, `-23`) — one of them carrying no numeric
code at all, because nodriver only fills `ProtocolException.code` when the CDP
error object supplies it. Both escaped the retry and crashed the calling tool
(`wait_for_element`, `query_elements`).

The one classifier now matches either message, on message text and never on the
numeric code, so both code-carrying and code-less variants are recovered. The
bound is unchanged: after `_MAX_RESOLVES` re-resolves the original
`ProtocolException` surfaces to the caller exactly as before.
### Fixed — `execute_script` returns your value, not a CDP envelope (F-832, closes #17)

`execute_script` evaluated through `nodriver`'s `Tab.evaluate`, which asks Chrome
for a **deep-serialized** result — a BiDi-shaped graph of `{"type": …, "value": …}`
nodes, capped at depth 10 — and then reads it back with two truthiness tests. Two
things went wrong, from one root cause: the value was *inferred* rather than read.

An object came back as an envelope to unwrap instead of its JSON (the reported
issue), and anything past depth 10 was gone. Worse, `if remote_object.value:`
cannot tell "there is no value" from "the value is falsy" — so a script
evaluating to `0`, `""`, `false` or `null` failed that test and fell through to a
bare `RemoteObject` husk in place of the number, string or boolean you asked for.

The eval now goes through a raw `Runtime.evaluate` with `return_by_value=True`
(no `serializationOptions`, which CDP documents as *overriding* it; `userGesture`
and `allowUnsafeEvalBlockedByCSP` are carried over so CSP-strict pages and
activation-gated handlers do not regress), and the answer is read with an
explicit None-vs-absent check: `undefined` → `None`, `null` → `None` by its own
branch, a present value verbatim however falsy, `Infinity`/`NaN` as their token,
and anything Chrome could not send by value as its description — a `RemoteObject`
is never handed to the transport.

The two behaviours that ride on this path are unchanged: a script that **throws**
still raises, through the same single `_require_js_value` guard (F-795), now fed
the `exceptionDetails` explicitly rather than in the value's place; and a
top-level `return` still gets exactly one retry as a function body (F-812) — by
value too, since that is the path most agent-written scripts actually take.
Details and residuals in
`audit/stage2/finding_F832_execute_script_shallow_serialization.md`.
### Fixed — `set_cookie(same_site=…)` could not set a cookie at all (F-821)

Every `set_cookie` call that supplied `same_site` failed with
`Failed to set cookie: 'str' object has no attribute 'to_json'`; omitting the
attribute worked, which is why the tool looked healthy. nodriver's CDP commands
build their request frame while being advanced and serialise `same_site` with
`.to_json()`, so the plain string an MCP argument carries killed the command
before it reached Chrome. The one CDP cookie boundary
(`network_interceptor.to_cookie_same_site`) now converts it to the real
`cdp.network.CookieSameSite` enum, accepting `Strict` / `Lax` / `None` in any
case and raising a `ToolError` that names the valid values for anything else.

Fixes `STEALTH-CHROME-DEVTOOLS-MCP-3P` (9 events).

### Changed — `search_network_requests` says which argument filters the URL (F-825)

Its summary line was "Search network requests with advanced filters and
pagination", which names no filter at all, so a caller reaching for the obvious
one guessed `url=` or `pattern=` and got a validation error. The summary now
names `url_pattern`, and every filter states how it actually matches
(case-insensitive substring for `url_pattern` / `response_contains` /
`payload_contains` / `resource_type`, whole-value for `method`, exact for
`status_code`).

### Fixed — the environment validator no longer recommends args the stealth filter strips (F-836)

As root or in a container, `validate_browser_environment_tool` returned
`recommended_args: ["--no-sandbox", "--disable-setuid-sandbox", …]` — the exact
flags the stealth filter blocks out of caller-supplied `browser_args`. Anyone
who followed the advice got "Stripped 4 detectable arg(s)" and no effect. The
recommendation is now derived *through* the filter, so it can never name a
blocked flag again, and the flags the environment genuinely needs are reported
in `recommendations` as what they are: applied automatically by `spawn_browser`
after the filter runs, not something to pass by hand. The launch policy itself
is unchanged, and on a normal desktop the tool's output is identical to before.
### Fixed — error reports no longer carry OAuth tokens or email addresses (F-826)

Error reporting is on by default, and this product's exceptions quote the thing
that failed — which is page content. The 2.0.4 scrubber removed what a machine
leaks about *itself* (its hostname, the username in every path) but let the
exception's own message through verbatim. The project's Sentry consequently held
OAuth authorization URLs with `access_token` still in the query, and email
addresses, from third-party installs as well as the maintainer's machine.

`_scrub_event` — still the one `before_send`, still one walk over the event —
now applies two more rules to every string it visits:

* **email addresses** become `[redacted-email]`;
* **URLs** keep their scheme, host and path and lose their secrets:
  `user:pass@` becomes `[redacted]@`, the query becomes `?[redacted-query]`, the
  fragment becomes `#[redacted-fragment]` (the implicit OAuth flow puts the token
  there).

The redaction is deliberately **targeted, not wholesale**: a message that has
been blanked is an issue nobody can act on, which is a slower way of turning
reporting off. `GET https://api.example.com/v1/instances/42 returned 500` is
untouched, and so are the `@`-shaped things that are not addresses —
`/opt/homebrew/opt/python@3.11/…`, `sentry-sdk@2.64.0`, `@sentry/browser`.

Two behaviours are unchanged: an expected `ToolError` is still dropped whole
before any of this runs (F-815), and the username in a path is still `~` rather
than a new spelling. One behaviour is tightened: if the scrub walk itself fails,
the event is still sent — with its type, module, mechanism, frames and tags —
but the free-text fields it could not vouch for are dropped instead of shipped
raw.

No new environment knobs; `STEALTH_MCP_NO_ERROR_REPORTING=true` still disables
reporting entirely.

### Fixed — a tool that fails is now visible in `get_debug_view` (F-835)

After 24 consecutive failed `spawn_browser` calls — a total spawn outage —
`get_debug_view` still reported `total_errors: 0`. The surface an operator
watches to answer "is this thing healthy" said it was, while nothing could
launch. The raised `ToolError`'s only copy went to the MCP client; the failure
path emitted INFO lines and nothing ever turned "this call raised" into an
error record.

The fix is at the one wrapper every registered tool passes through
(`logging_setup.with_correlation_id`, the `section_tool` chokepoint), so it is
**all 94 tools**, not just spawn: an escaping exception is recorded in the debug
ring — filed under component `tool` with the tool's own name, the message, and
the call's correlation id — and then re-raised **unchanged**. Recording never
transforms the error, never records the same exception twice, and can never
break a tool call (a throwing debug ring loses only the recording). Repeats
still dedup as they always have, so 24 identical failures read as one entry with
`stats["tool.spawn_browser.errors"] == 24` — what can no longer happen is `0`.

Scope, deliberately: the **in-memory ring only**, not the backend log file. A
failure message echoes the caller's own arguments, and F-782's condition for
logging it — redact the record first — is unanswered (F-826). The ring is
process-local and returns only to the client that already holds those bytes; the
log is durable and Sentry-bridged, so it stays clean and F-782 keeps its log
half.

`clear_debug_view` now also forgets the de-duplication signatures. Without that,
"clear the view and watch" — the operator loop for a live outage — would show an
empty ring forever, because each repeat was deduped against a signature whose
entry had just been cleared.

### Fixed — `go_back`, `go_forward`, `reload_page` and `new_tab` stop reporting success over a Chrome error page (F-833)

`navigate` has been truthful since F-802: a navigation Chrome could not perform
still *completes* — Chrome commits a `chrome-error://` page and every
Python-side step around it succeeds — so the tool raises instead of answering
success over it. The four other tools that move a tab never got that guard. A
dead history entry, an offline reload, and a new tab whose initial URL will not
load each landed on the same error page, and each still said it worked; the
caller's next `query_elements` or `get_page_content` then described Chrome's
error page as the page they thought they were on.

All four now raise, through the *same* guard `navigate` uses — one error-page
detector, five call sites — naming which move failed and what it landed on. The
loaded-page half is unchanged and asserted alongside it: a 404, a redirect,
`data:` and `about:blank` are landings, not failures. `new_tab` closes the tab it
could not land, so the honest error does not cost you a stranded tab.

Two things this deliberately does not change: `reload_page(ignore_cache=…)` is
still dropped (F-800, open), and a `go_back` with no history entry behind it
still reports success for a move that never happened — a different kind of
untruth, pinned as characterization and written up in
`audit/stage2/finding_F833_navigation_tools_lack_truthfulness_guard.md` with the
residual settle race.

## 2.0.7

### Fixed — the watchdog no longer disconnects every session when the shared backend is briefly slow (F-820)

This is the user-reported "stealth randomly disconnects", and it was neither
random nor per-session. The stdio proxy's liveness watchdog tore itself down
after three consecutive misses of its 2s `initialize` probe — about six
seconds of slowness. Under a multi-session fleet the one shared backend
answers that probe in more than 2s for stretches of 20–40s while serving
everyone perfectly well, and because every proxy probes the *same* backend
they all reached the same wrong verdict in the same second: production logs
for 2026-08-30 show four waves (7, 30, 3 and 10 proxies) torn down while
backend pid 52396 went on serving `navigate` and `screenshot` throughout, with
the strike counters visibly resetting in between — the signature of slow, not
gone.

Three strikes now open a **confirmation phase** instead of passing sentence,
and the verdict comes from the gate the cold-start lock already trusts
(`_same_identity_backend_ready`, F-807) rather than a second busy-vs-dead
policy: **busy** answers inside the existing 60s patience window and the proxy
stays up; **dead** fails on the first refused connection and buys none of it,
so hard-down detection keeps its ~12s window; **wedged** (socket open, nothing
answering) is still condemned, only now confirmed first — which costs it up to
60s more. The fast loop, its interval, its timeout and its strike counter are
unchanged. Details and residuals in
`audit/stage2/finding_F820_watchdog_condemns_busy_backend.md`.

### Fixed — the masked User-Agent no longer advertises a Chrome version the browser no longer has (F-806)

The stealth mask renders the browser's major version into a `--user-agent=`
launch flag, and that version was probed once and cached on the executable's
**path**. Chrome updates in place, so under the long-lived backend the cache
could not see an upgrade: the mask kept claiming `Chrome/150` while the browser
it was masking — and the `sec-ch-ua` client hints Chrome generates from its own
build — said `151`. A User-Agent that contradicts its own client hints is a
sharper tell than the headless token the mask exists to remove. It turned the
macOS stealth-gate cell red against byte-identical product code.

Three defenses now.

**The Windows probe reads the binary.** It used to list the version-named
directories beside `chrome.exe` and take the newest. Chrome's updater lands that
directory long before it swaps the launcher stub, and the browser keeps running
the old build until it next restarts — days on a workstation — so during that
whole window the probe answered with a version Chrome would not run, and the
first spawn of every fresh backend shipped a skewed UA. It now reads
`chrome.exe`'s own embedded file-version resource, which is the executable
answering for itself; the directory scan remains as the fallback for a binary
whose resource cannot be read, so no machine gets a worse answer than before.
(Windows still does not shell out: `chrome.exe --version` hands the flag to an
already-running Chrome instead of printing.)

**The memo expires with the binary.** The version probe is memoized on the
executable's on-disk identity — `(mtime_ns, size)` — rather than on its path, so
an in-place upgrade expires it while an unchanged binary is still probed only
once.

**The launched browser has the last word.** Every spawn reads CDP
`Browser.getVersion` after launch and writes the *actual* launched version back,
so a version that changed between probe and launch corrects every later spawn.
`Browser.getVersion`'s `product` field is not rewritten by `--user-agent=`,
which is what makes it authoritative — the regression test re-measures that on
every run rather than assuming it.

That third defense is now **bounded**. This fix shipped in 2.0.3 and was pulled
back out of it: the post-launch read was the first await of every spawn and had
no timeout, so against a stale or dead CDP connection a probe that must never
even *fail* a spawn could hang one indefinitely. It waits 10 seconds — the same
bound the pre-launch version probe already uses for the same question — then
cancels the read, logs, and leaves the mask exactly as the pre-launch probe set
it. A spawn is never delayed by more than that, and never fails because of it.

### Fixed — CI: the image's Chrome is frozen at run start, so a red macOS cell means red (F-819)

No product change. `tools/resolve_chrome.py` — the one home of the expected Chrome
identity — gains `--freeze-updater`, and every CI invocation now passes it.

GitHub's macOS runners let Google's Keystone updater upgrade Chrome Stable in place
*while a job is running*. The gate resolves the image's Chrome identity at the top of
each browser job and then trusts it minutes later, when the browser actually launches,
so an upgrade in between makes the two readings describe two different binaries. PR
#64 showed it twice on byte-identical trees: CDP `Browser.getVersion` reported
`Chrome/151.0.7922.76` against a resolved identity of `150.0.7871.187`, and on the
re-run the same swap surfaced through the UA-coherence gates instead. No product fix
can close that — F-806 already narrowed the product-side window as far as measurement
allows; a program cannot make a binary hold still between two measurements.

So the run environment is frozen instead. Before the version is read, the flag
neutralises the OS's updater: on macOS it unloads and deletes Keystone's launchd jobs
and both `GoogleSoftwareUpdate` trees, then leaves each path as a root-owned
unwritable stub inside a root-owned parent — Chrome re-registers Keystone every time
it launches, and this run launches Chrome, so removal alone would not survive the very
act it has to survive. On Windows it stops and disables the two Google Update
services, disables the machine update tasks, and sets the enterprise policy that
forbids updates. On Linux it does nothing and says so — the images ship no background
updater.

Every sub-step is best-effort: exit codes are recorded, never checked, and an absent
service, task, plist or directory is the normal case on at least one OS. The freeze
narrates to stderr; stdout stays the identity JSON alone. Without the flag, behaviour
is byte-identical to before, and `resolve_chrome()` itself remains side-effect-free,
so importing the module can never touch a developer's machine.

## 2.0.6

### Fixed — a failed spawn tells you the machine is out of process capacity (F-811)

When Chrome could not launch because the machine had run out of process capacity,
`spawn_browser` surfaced nodriver's raw
`ToolError: Failed to spawn browser: --- Failed to connect to browser ---` with no
indication that hundreds of browser processes were live. The caller — usually an
agent — read an opaque string and retried, which made the exhaustion worse.

Everything needed to make that error actionable was already present and simply not
consulted: the CLI ships the remedies, `browser_pid_registry` knows which browsers
are tracked, and psutil is already a dependency. A failed spawn on a machine showing
an exhaustion signal now appends a paragraph naming the live Chromium-family process
count and the tracked-browser count, then the two remedy commands in order —
`stealth-chrome-devtools kill-orphans --force` (with why `--force` is required: the
command refuses while a backend is alive, and a spawn failure is by definition raised
by a live one), then `stealth-chrome-devtools cleanup --apply` to reclaim the profile
directories — and the honest limit that processes we do not track are not ours to
reap.

Below the threshold the error is byte-identical to before. Nothing is killed,
throttled, or retried differently, and nothing runs on the success path: the
measurement happens exactly once, on a spawn that has already failed. The threshold
is a module constant, not a new `STEALTH_MCP_*` knob, and it fires on the measured
signal rather than on nodriver's message text, so a nodriver upgrade cannot silently
switch it off.

## 2.0.5

### Fixed — a headed spawn just works, even from a backend with no desktop (F-810)

2.0.4 made an invisible headed spawn impossible by **refusing** it (F-808). Refusing
is honest, but it is not what you asked for: you asked for a browser you can see.

On Windows, `spawn_browser(headless=False)` from a backend whose display context
cannot show a window now delegates Chrome's **process creation** to Task Scheduler —
a one-shot task that runs "only when the user is logged on" — so **Windows itself**
puts the process in the logged-on user's interactive session and the window is
visible by construction. The same backend then attaches to it over CDP, so there is
still exactly one backend, the instance appears in `list_instances` like any other,
and all 94 tools work unchanged. No env knob, no installer, on by default.

This amends the F-808 ruling in mechanism, not in spirit: the tool still never picks
or enters a session, and `display_context.py` is unchanged and still observational.
The one new OS read answers "is anyone logged on at all", never "which session".

The F-808 refusal is now the **fallback** — it fires only when delegation is
impossible (not Windows, nobody logged on) or fails, and its message says so. That is
exactly the situation a loud error is correct for.

### Fixed — a clean backend stop no longer ships ERROR noise to Sentry (F-809)

Stopping the backend cleanly (`stealth-chrome-devtools stop`, or SIGTERM) produced
1-3 ERROR-level Sentry events per shutdown: process_cleanup's signal handler
**replaced** uvicorn's own handler and `sys.exit`-ed from inside it, unwinding the
event loop abnormally. Every clean stop looked like a crash in the error stream,
burying real errors.

The handler now records the disposition that was installed before it and **hands
the signal back** after cleanup, and uvicorn gets a positive graceful-shutdown
timeout so in-flight requests drain instead of erroring. A clean POSIX stop now
exits via SIGTERM's default disposition with zero ERROR lines — pinned by an e2e
test that accepts *only* exit 0 or `-SIGTERM` (a crash still fails it).

Closing the loop on Ctrl+C: handing SIGINT back meant uvicorn re-raised it as a
`KeyboardInterrupt` that escaped `main()` — a traceback and an unhandled-exception
Sentry event per Ctrl+C, on both the HTTP backend and the default stdio `serve`
(where Ctrl+C is the only way out). The entry-point shim now converts it to a
quiet exit 130; the interrupted frame is still logged at DEBUG so an interrupt
during a wedged startup keeps its diagnosis.

## 2.0.4

### Fixed — a headed spawn opens a browser you can actually see, or says why not (F-808)

`spawn_browser(headless=False)` could return `state: "ready"`, `headless: false`
and `window_size.measured: true` while producing a browser that was **permanently
invisible**. Chrome inherits its parent's window station, so visibility is decided
by whoever launched the backend — not by the `headless` flag and not by the caller.
One session cold-starting the shared backend from an SSH login or a Windows service
session (Session 0, isolated since Vista) poisoned headed browsing for **every**
session on the machine, including the ones running on the physical desktop. Every
signal the server had said success, because none of them observed a window: CDP
attaches to the process, and `take_screenshot` captures the compositor surface
whether or not it is displayed. This was a regression from 1.0.0, where each client
ran the server in-process and Chrome was always a descendant of the session that
asked.

The fix has two halves, and the first is the one that closes the report.

- **The backend a session adopts now depends on where windows can be shown.**
  `server.json` records one backend per **display context** — an observed token
  naming the desktop a process could put a window on (`win-session-N`,
  `wayland-…`, `x11-…`, `aqua-<uid>`, or `headless` / `unverified`). Discovery
  prefers a window-capable backend, and adoption is deliberately asymmetric: a
  client that cannot prove it has a desktop adopts **any** backend, window-capable
  first — which is exactly what makes an SSH session's headed spawn land on the
  desktop backend and open on the real screen — while a client that can prove one
  adopts only its own context's backend. Nothing tries to *find* the interactive
  session: on the reporting machine the active console session was 2 while the
  user's desktop was session 1, so every "pick the interactive session" heuristic
  is wrong on somebody's machine. The cost is one extra backend process on a
  desktop box that is also SSH'd into, which is the correct trade against invisible
  browsing.
- **Where no window-capable backend exists, the spawn raises.** A headed spawn in a
  context that cannot display a window now fails with a `ToolError` naming the
  context and both remedies — start a backend from a desktop session, or pass
  `headless=True` — instead of handing back a browser nobody can see. It refuses
  before cloning a profile directory, so a doomed spawn costs no disk. There is no
  silent headed→headless degradation; that is the same defect wearing a different
  hat. **Headless spawns are unaffected from any context**, which is what CI
  depends on.

`stealth-chrome-devtools doctor` now prints one line per recorded backend with its
display context and whether that context can show a window, plus an explicit remedy
line when none of them can.

Fixes `STEALTH-CHROME-DEVTOOLS-MCP-K` — 66 nodriver "Failed to connect to browser"
events on 2.0.3, all from headed spawns driven over the magent/psmux SSH path
against a backend that had no desktop to put a window on. That is F-808's signature
seen from the other end, and it is closed by the adoption fix above.

### Changed — `server.json` is schema v2, and your existing record is not evicted

The record grew from a flat `{port, version, pid, source_fingerprint}` to
`{"schema": 2, "backends": {"<display context>": {…}}}`, so one machine can hold a
headless backend and a desktop backend at once. **Records written by 2.0.3 and
earlier still read**, as one backend classified `unverified` — which every client
treats as adoptable — so upgrading does not evict the backend you are currently
using. The v1 entry is superseded in place the first time a 2.0.4 backend records
itself on that port: recording supersedes any other entry claiming the same port,
because only one process can hold a loopback listener, so a second entry naming it
is by construction a leftover. Without that rule the stale entry would sort first
forever and force a kill-and-respawn of the shared backend on every proxy start.
Reading the record belongs to `embedded/backend_registry.py`; nothing outside it
branches on the schema.

### Fixed — concurrent backends stop erasing each other's tracked browsers

`browser_pids.json` was read and rewritten whole by every writer, so two backends
running at once — which schema v2 now makes an ordinary state — clobbered each
other's entries, and the loser's browsers became untrackable orphans nothing would
ever reap. Every write now read-merge-writes under a sibling lock
(`browser_pids.json.lock`), with the record's schema, its owner stamp, and that
protocol living in one new module, `embedded/browser_pid_registry.py`.

Entries also carry the identity of the backend that started them (`owner_pid` and
`owner_create_time`), and recovery reaps only browsers whose owner backend is
**dead** — the distinction the old `create_time` guard could not draw, since every
already-running backend's browsers predate a starting backend's import. `kill-orphans`
now drops only the entries it actually reaped, leaving other backends' entries
alone, and `--force` bypasses the ownership check as well as the live-backend
refusal, so it still does what an operator reaches for it to do. There is
deliberately **no schema bump**: an entry with no owner keys is a 2.0.3 entry, and
that absence is exactly what makes it a reclaimable orphan after an upgrade.

### Fixed — the window-size clamp is attributed to the right desktop (corrects F-804)

2.0.1 reported window sizes truthfully but explained the clamp as headed Chrome
fitting "the desktop work area", read as an ordinary monitor limit. That reasoning
concluded a workstation driving an RTX 3080 had a ~1024x768 screen. The real clamp
was **Session 0's small default desktop** — the same root cause as F-808. The
remedy is unchanged (`spawn_diagnostics.window_size` still reports `requested`,
`actual`, `inner_viewport` and `clamped`); the docstrings on `spawn_browser` and
`window_sizing` now say the clamp is to the **launching** context's desktop,
which is the user's monitor only when the backend runs on it.

### Fixed — test runs no longer ship injected failures to the real Sentry

Error reporting is on by default and `LoggingIntegration` forwards every
ERROR-level log, so a local test campaign — which deliberately injects failures —
pushed roughly 50,000 noise events into the live project in 15 hours. `conftest.py`
now sets `STEALTH_MCP_NO_ERROR_REPORTING=1` as a session-wide default alongside its
existing env guards, and because the singleton strips only
`STEALTH_MCP_NO_AUTO_RECOVERY` from a spawned backend's environment, real-Chrome
integration backends inherit the mute too. An explicitly-set value still wins, so a
CI cell that *wants* reporting keeps it.

### Changed — error reports no longer carry your username or machine name

Error reporting is on by default, and this release is the one that stopped
pretending it only ever runs here. Events arriving from third-party installs of
2.0.3 carried **their** Windows usernames — in stacktrace frame paths, in the
recorded command line, and inside exception messages such as
`No such file or directory: 'C:\Users\<name>\…'` — plus **their** machine names, as
Sentry's `server_name`.

The reporting stays: it is how two real bugs on machines nobody here owns were
found. What changes is that every event now passes through a scrubber before it
leaves your machine. `server_name` is dropped, and the home-directory segment of
every path is replaced with `~` — `C:\Users\~\…`, `/home/~/…`, `/Users/~/…`, plus
UNC shares and the `/var/home` layouts — regardless of which OS produced the
event, since a Windows maintainer receives Linux users' reports and the reverse.
Account names containing spaces are handled too.

Separately, **local variables are no longer captured**. The SDK records every
frame's locals by default, and in this product a local can hold a proxy
password, an `Authorization` or `Cookie` header, or a script you passed in —
values that are secret in themselves, which no amount of path scrubbing would
have fixed. The project's own canary suite already treats those classes as
release blockers on every other surface; error reports now match.

What a maintainer actually debugs from is deliberately untouched: the release,
the environment, the exception type and mechanism, the failing source line, and
the module path *after* the home segment.

This is universal — there is no maintainer-only exemption and no way to opt back
into sending the identifying fields. The README now discloses what a report
contains and how to switch it off (`STEALTH_MCP_NO_ERROR_REPORTING=true`).

### Known gaps

Recorded, not fixed here; each is a row in the `DESIGN.md` §10 known-debt ledger.

- A clean shutdown on Linux and macOS still logs at ERROR, so every graceful stop
  ships Sentry events (`STEALTH-CHROME-DEVTOOLS-MCP-1J`, `-1H`). Two independent
  causes: our signal handler replaces the HTTP server's rather than handing control
  back to it, and FastMCP pins a zero-second graceful-shutdown budget, which always
  times out. Windows is unaffected. (F-809)
- A cold-start lock **loser** can poll a port the winner never bound for up to 120 s
  before self-healing, when a foreign process squats the preferred port (F-509 A2).
- Handled tool errors reach Sentry at full volume: the durable debug log is
  deliberately un-deduped, and the same records feed error reporting. One user-script
  `SyntaxError` produced 132 events (`STEALTH-CHROME-DEVTOOLS-MCP-P`).
- `debug_logger` records emitted inside a **stdio proxy** reach no log file — only the
  backend role has a handler for them.
- A single unreproduced WebSocket 404 during post-launch window measurement
  (`STEALTH-CHROME-DEVTOOLS-MCP-1E`); measurement is already guarded, so the visible
  cost is `measured: false`.
- `~/.stealth-mcp/server.port` is still written and still has no reader.
- A clone directory shielded from the storage sweep stays shielded if its spawn dies
  before the instance exists.

## 2.0.3

### Fixed — the shared backend no longer absorbs the host project's `.env` (#56)

`Settings` read `.env` from the **current working directory**, and MCP clients
launch this server with cwd set to whatever project folder the user opened. The
backend therefore configured itself from that project's application config. Under
the model's `extra="forbid"` schema this was fatal, not merely wrong: a folder
whose `.env` held nothing but `DATABASE_URL` and `NEXT_PUBLIC_*` killed the
backend at startup with a `ValidationError`, for **every** session connected to
it — an ordinary Next.js repo was enough. The same read silently adopted a host
`PORT=3000` or `DEBUG=true` as this server's own.

The `.env` file is now read from `~/.stealth-mcp/.env` — the state dir that
already holds the logs, the port file and `server.json`. A project-local `.env`
is never read. `extra="forbid"` is kept deliberately: with the file scoped to our
own state dir, strictness protects the operator from typos in a file they wrote
instead of punishing them for one they did not. Operators who had put keys in a
project `.env` must move them to `~/.stealth-mcp/.env` (see `.env.example`).

### Changed — error reporting is on by default and reads no `SENTRY_DSN` (#55)

`SENTRY_DSN` is the single most common key in a product repo's `.env`, so the
opt-in knob for *our* error reporting was in practice a switch the host project
flipped: the backend adopted the app's DSN and shipped this tool's crashes into
someone else's project. There is no `sentry_dsn` setting any more.

Reporting now goes to this project's own hardcoded DSN — the one previously
published in the README, and public by design, since a DSN is an ingest address
and not a credential. `sentry-sdk` moved from the `[sentry]` extra into the
package's dependencies (a default-on feature that only works if you remembered to
install something is not on), and the extra is kept, empty, so existing
`pip install stealth-chrome-devtools-mcp[sentry]` command lines keep resolving.
`sentry_init()` can no longer raise: a missing SDK degrades to a logged warning,
where it used to abort startup with a `RuntimeError`. Opt out with
`STEALTH_MCP_NO_ERROR_REPORTING=true`.

## 2.0.2

### Fixed — multi-session cold start can no longer evict the backend it is racing (F-807)

The singleton's cold-start lock used to be released when the backend's socket
bound, while the reuse gate demands an answered MCP `initialize` on a single 2s
probe. A session acquiring the freed lock inside that gap — or while the backend
was busy absorbing a fleet of simultaneous startups — concluded "not reusable",
**terminated** the healthy backend everyone else was using, and double-spawned.
The winner now holds the lock until the backend is genuinely MCP-ready, and a
lock-holder gives a same-identity backend (version AND source fingerprint both
match) up to 60s of retried probes before it may evict. A stale record still
evicts immediately (upgrades take effect now), and a dead one (no socket, no
live process) skips the wait entirely, so crash-recovery cold starts stay fast.

### Added — startup-herd scale test

`tests/test_startup_herd.py` starts **40 real stdio launcher processes at
once** against a cold isolated workspace and requires every session to finish
`initialize` + `tools/list` within 30s, with exactly one logical backend
spawned, plus a warm-join bound for a 41st session. Measured on a Windows
workstation: full 40-session cold herd usable in **7.9s**, warm join **1.0s**.

## 2.0.1

### Fixed — two tools no longer report success for an operation that failed

Both defects had the same shape: the operation failed *at the browser* while every
Python-side step around it succeeded, so the tool assembled a payload whose `success`
said it worked.

- **`navigate` raises instead of reporting a Chrome error page as a success (F-802).**
  Navigating to a host that does not resolve (or refuses the connection, or fails the
  TLS handshake) used to return `{"url": "chrome-error://chromewebdata/", "success":
  true}`. It now raises a `ToolError` naming the requested URL and the error page. A
  page that merely answered 404/500, a redirect to a different final URL, `about:blank`
  and `data:` URLs are **not** failures and are unaffected.
- **`execute_script` raises when the script throws (F-795).** `nodriver`'s
  `Tab.evaluate` returns the CDP `ExceptionDetails` record *in the value's place*
  instead of raising, so a throwing script came back as `{"success": true, "error":
  null}` with the exception nested inside `result`. It now raises a `ToolError`
  carrying the exception text. The success envelope is unchanged.

Callers that branched on `result["success"]` will now see a raised tool error where they
previously saw a success they could not act on.

### Fixed — spawn can no longer hang forever on a silent client (F-790)

The default (unnamed) `spawn_browser` path sends a `roots/list` request to the MCP
client and awaited the answer with no deadline. MCP roots is an *optional* client
capability, so a conforming client that never answers parked the tool call forever.
The round trip is now bounded by `STEALTH_MCP_CLIENT_ROOTS_TIMEOUT_SECONDS`
(default 5 s, `0` = never ask); on expiry the spawn falls back to the same local
seed chain an unsupported client already used. Clients that answer are unaffected.

### Fixed — network capture rows are typed, filterable, and free of browser noise (F-803)

- `resource_type` was `null` on every captured request in every prior release:
  nodriver's CDP dataclasses spell the field `type_`, and the interceptor read
  `event.type` behind a `hasattr` guard that turned the permanent miss into `None`.
  It is now populated (Document, XHR, Fetch, Script, …).
- Consequently `list_network_requests(filter_type=…)` could never match anything;
  it now works, case-insensitively.
- Browser-internal traffic (`chrome://`, `chrome-extension://`, `devtools://`,
  `chrome-error://`, `about:`) is no longer captured by default — it drowned real
  requests 24-to-1 on an ordinary page load. Opt back in per instance via
  `set_network_capture_filters(capture_internal_urls=True)` or process-wide via
  `STEALTH_MCP_NETWORK_CAPTURE_INTERNAL_URLS`.

### Fixed — window size is reported truthfully (F-804)

Headed Chrome clamps its window to the desktop work area; the spawn result echoed
the *requested* size as if applied (1920x1080 requested, ~1028x617 delivered).
Spawn diagnostics now report `requested`, measured `actual`, the real inner
viewport, and a `clamped` flag; `instance.viewport` is the measured size.
Headless remains unclamped and exact.

### Added — real-transport soak coverage

A 62-operation soak journey (`tests/test_soak_stability.py`) drives one instance
over real stdio with a hard per-call deadline: navigations (including deliberately
unresolvable hosts), throwing scripts, tab churn, screenshots, cookies. Any overdue
reply fails the suite by name; the journey ends with a clean close and a
no-leftover-Chrome-children assertion. It also characterized **F-805** (a selector
that never resolves costs nodriver's default 10 s regardless of the caller's
timeout) as a strict xfail pending its fix.

## 2.0.0

The first release since the foundational audit. It carries ~85 commits since 1.2.0 and
fixes four defects that were present in every prior release and invisible to the old
test suite, because none of them can be reproduced through the in-process test seam —
they only appear over the real stdio transport a client actually uses.

### ⚠️ Breaking

- **`STEALTH_MCP_SESSION_STORAGE_CAP_GB` is now `STEALTH_MCP_BROWSER_SESSION_STORAGE_CAP_GB`.**
- **`--session-cap-gb` is now `--browser-session-cap-gb`.**

  There is **no back-compat alias**. The old names are simply not read, so if you set
  either one it stops taking effect **silently** on upgrade — your storage cap reverts to
  the default. The rename removes a genuine ambiguity: "session" meant three different
  things across this codebase (an MCP protocol session, a Claude Code session, and a
  profile-backed browser session), and only the last one was ever meant here.

  Note the environment namespace is strict: an unrecognised `STEALTH_MCP_*` variable is
  rejected at startup rather than ignored, so a stale name fails loudly at the *next*
  restart even though the setting itself silently lapsed.

### Fixed

- **Browsers were destroyed every ~2 seconds over real stdio.** FastMCP runs the server
  lifespan once per *MCP session*, and the liveness watchdog's probe sessions each re-ran
  orphan recovery and its destructive teardown — killing every live browser instance
  belonging to the real session. Anyone driving this server the normal way (stdio proxy →
  detached backend) had instances disappear underneath them. The lifespan is now
  session-reentrant.
- **`list_tabs` raised a bare `TypeError` after any `close_tab`.** nodriver re-adds
  rediscovered targets as raw `Connection` objects, which are not awaitable, and the tool
  awaited each one. Once a tab had been closed the failure was permanent for that
  browser, not transient.
- **Every navigation after a `close_tab` silently switched tabs and leaked one.** The
  same root cause, but swallowed by a broad exception handler: the tracked tab was found
  correctly, the liveness check on it raised, and the handler concluded the tab was
  "missing or invalid" and replaced it — without closing the original. No error surfaced;
  navigation simply happened in a different tab each time, and the abandoned tabs
  accumulated.
- **`close_tab` returned `False` for a closeable tab**, and **`switch_to_tab` failed to
  activate**, for the same class of rediscovered target. Both now address the target by
  id through CDP, which works regardless of object type.
- **Headless mode advertised `HeadlessChrome` in its User-Agent.** That is the cheapest
  bot check that exists — one server-side substring test, before any JavaScript runs —
  and it contradicted the product's central claim. A default headless spawn now presents
  the same User-Agent the same binary presents headed, on the page, on the wire, and at
  the CDP level. An explicitly supplied `user_agent` still wins. See *Known limitations*
  for what this does **not** fix.
- **Every spawn enabled catch-all network interception, even with no hooks defined.**
  Chrome paused every request and waited for a resume that only the hook handler would
  send, so all traffic paid a pause plus a CDP round-trip for no benefit. Interception is
  now armed only when there is something to intercept — and, relatedly, a hook created
  *after* spawn now arms interception through the same path instead of relying on the
  catch-all's accidental coverage.
- **Selector resolution could hit stale-node `-32000` errors under DOM churn**, because
  nodriver's `select`/`find`/`query_selector` are not atomic. All selector resolution now
  routes through a single resolver that survives document-node invalidation.
- A Tier-A pass on silent-correctness and "lying success" defects — cases where a tool
  reported success without having done the thing (PR #41).

### Added

- A **three-OS release gate** (Ubuntu x64, Windows x64, macOS ARM64) that exercises the
  real stdio transport against real Chrome, asserts the exact Chrome binary identity, and
  gates on a single aggregate check. Previous releases were verified on Ubuntu only.
- **Build-once packaging.** The distribution is built exactly once per commit, hashed,
  verified, and installed from that same artifact in smoke tests; the publish step
  downloads those bytes, re-checks their SHA-256, and uploads them without rebuilding.
  What was tested is what ships.
- A **deterministic offline stealth suite** asserting anti-detection invariants against a
  vanilla-Chrome control, so a regression that reintroduces an automation tell fails the
  build.
- The **source distribution shrank from 15 MB to 592 KB.** It had been shipping 12.8 MB
  of demo media and 2.8 MB of internal audit documents. The wheel — what `pip` and `uvx`
  actually install — is unchanged at 192 KB; this only affects installing from source.

### Known limitations

Stated explicitly rather than by omission.

- **macOS: navigation is unverified.** On GitHub-hosted macOS/ARM64 runners, Chrome
  launched by the detached backend completes no network navigation (reproducible 11/11);
  a connection to a *closed* port hangs rather than being refused, so the request never
  reaches the network stack. The cause is unknown and it has **never been reproduced on a
  real Mac** — hosted runners differ in ways that plausibly matter. The gate therefore
  excludes the macOS transport cell and runs macOS install-smoke without navigation. This
  release makes **no claim that macOS navigation works, and none that it is broken.**
  Linux x64 and Windows x64 are verified.
- **Headless is not "undetectable".** The User-Agent fix closes the cheapest and most
  widely deployed check, but supplying a User-Agent override makes Chrome blank its
  high-entropy client hints (`architecture`, `bitness`, `platformVersion`,
  `uaFullVersion`, `fullVersionList`). Low-entropy hints and every `sec-ch-ua*` header on
  the wire remain correct and coherent, so the residue is reachable only from JavaScript
  that explicitly calls `getHighEntropyValues()` — a strictly smaller and more expensive
  tell than the one it replaces, but a real one.
- **`switch_to_tab` can still store a rediscovered target** as an instance's main tab.
  Activation is fixed; the storage path is not. It fails loudly if it fires.
- **The HTTP transport is unauthenticated and loopback-default by design.** All
  verification here covers stdio; stdio evidence licenses no HTTP claim.
- **Not evidenced in this release:** scheduled drift observation, deterministic
  site-breadth corpus, manual-QA parity tripwire, performance and resource budgets,
  fault-injection/resilience, runnable-documentation checks, the security/trust-boundary
  matrix, wire concurrency/cancellation and independent-client interoperability,
  upgrade/migration smoke, failure-observability, and worker/PWA/internationalized site
  shapes. These are planned work that has **not** been performed — do not read their
  absence as a passing result.
- **Per-tool verification depth varies, and the release contract says so per tool.** All
  94 tools have end-to-end coverage driving real Chrome against a local fixture,
  enforced by a set-equality tripwire (94 covered, 0 exempt). But only `set_cookie`,
  `get_cookies` and `clear_cookies` are additionally verified over the **real stdio
  transport** your client actually speaks; the rest are exercised through an in-process
  test seam that bypasses the wire. That distinction is not academic — every one of the
  transport bugs fixed above was invisible to the seam. It is a gap in test placement
  rather than a known defect in those 91 tools, which is why the contract calls them
  *served* rather than *release-qualified*.
- A known flake exists in one packaging smoke cell (`install-smoke (sdist Linux/X64)`) on
  Chrome cold-spawn; it passes on re-run.

### Upgrading from 1.x

1. Rename `STEALTH_MCP_SESSION_STORAGE_CAP_GB` → `STEALTH_MCP_BROWSER_SESSION_STORAGE_CAP_GB`
   and `--session-cap-gb` → `--browser-session-cap-gb` wherever you set them.
2. Pin the new version, e.g. `uvx stealth-chrome-devtools-mcp==2.0.0`.
3. Restart the backend. Code changes apply via a fresh backend process — the singleton is
   version-gated, so an old backend is evicted rather than reused.

## 1.2.0 and earlier

Not tracked in this file; see the repository history.
