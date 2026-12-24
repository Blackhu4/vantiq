# Website languages

The website is available in **26 languages** and defaults to English. English, Hungarian, German,
Japanese, Spanish and French are written by hand. The other twenty (`it pt nl pl ro uk ru tr ko zh id vi hi ar cs et th ms tl bn`)
are machine translated: a text that failed the checks (placeholders, commands, numbers, names), the legal pages and the `/roleplay`
descriptions stay in English there. To correct one, edit its line in `translations.<code>.js`. Arabic turns the page right to left.
The bot itself replies in English, Hungarian, German and Japanese. The language menu is in the top bar of every page (also in the footer). A choice is shared across pages using the
`vantiq_lang` localStorage key and a one-year, `SameSite=Lax`, path `/` cookie
(`Secure` on HTTPS). Storage failures do not prevent in-page switching.

The browser preference is separate from the server's bot language setting under
General settings or `/language`. Switching website language does not change that
setting, submit a form, or discard unsaved form values / role-panel drafts.

- `bot/dashboard/static/i18n.js`: shared preference and translation helpers.
- `bot/dashboard/static/translations.de.js`, `translations.ja.js`: German and Japanese,
  under the same Hungarian keys. A missing key falls back to English; the test fails on it.
- `bot/dashboard/static/translations.js`: dashboard/schema/perk/system-message
  catalogue, keyed by authored Hungarian source text with English translations.
- `bot/dashboard/static/home.html`: landing-page catalogue (EN/HU/DE/JA) and markup.
- `bot/core/i18n.py`: translations for server-rendered login errors.

Use `UI.pair(en, hu)` for server data that carries both wordings, `tr(source, variables)` for text, `UI.message(source)` for known API messages,
and the `html` tagged template for authored HTML fragments. Only literal parts
are translated; interpolated server names, role names and saved messages are
never rewritten. Continue escaping interpolated values with `esc()` as before.
Keep machine IDs/values separate from translated labels.

The dependency-free Node.js regression runner `tests/web_i18n.cjs` is executed by
`python -m unittest tests.test_web_i18n`. It checks script execution, defaults,
persistence/fallback, schema labels, all dashboard views and user-content safety.
