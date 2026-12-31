# AGENTS.md

Working guide for AI coding agents (Claude Code, Codex, OpenCode, Cursor, ...) in this repo. A human setup guide lives in `README.md`; read it first for what the board is and how it is configured.

## In one breath

One Python stdlib server (`server.py`) that reads calendars (secret `.ics` URLs or Google Calendar API), weather, moon phases and a pluggable grocery list (Apple Reminders via remindctl, Todoist REST API, or your own provider), plus one self-contained page (`static/index.html`) rendered full-screen on an old iPad on the kitchen wall. Household-specific settings live in `config.json` (gitignored), never in the committed code.

## Commands

```bash
# run (needs config.json with a pin; default 127.0.0.1:8787)
python3 server.py
BOARD_CONFIG=/path/to/config.json python3 server.py   # alternate config

# tests (never touch the real config or credentials)
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_server -v

# syntax-check the page's inline script
python3 -c "import re,pathlib; p=pathlib.Path('static/index.html').read_text(); s=re.search(r'<script>(.*?)</script>', p, re.S).group(1); pathlib.Path('/tmp/page.js').write_text(s)" && node --check /tmp/page.js
```

## Layout

| Path | What it is |
|---|---|
| `server.py` | stdlib HTTP server: config loader, per-calendar fetch dispatch (`fetch_calendar_events`), Open-Meteo weather, moon, grocery provider wiring, PIN cookie auth, page render, `/api/*` |
| `ics.py` | stdlib ICS parser + fetch helper (`expand_ics`, fetch/recurrence expansion), used by `server.py`; zero dependencies |
| `providers/` | pluggable grocery-list providers: `__init__.py` (registry, `resolve_name`, `get_provider`), `base.py` (interface + item validation), `reminders.py` (Apple Reminders via remindctl), `todoist.py` (Todoist REST API v2) |
| `static/index.html` | the whole front end: CSS, markup and one inline script; no build step |
| `scripts/google_auth.py` | one-time loopback OAuth for a Google Cloud "Desktop app" client; writes the refresh token file (Google API calendars only) |
| `scripts/list_calendars.py` | prints the account's calendar ids/names/colors to paste into `config.json` (Google API calendars only) |
| `launchd/install-agent.sh` | generates and loads the macOS LaunchAgent for `server.py` |
| `config.example.json` | template for `config.json` (ships with ICS URL examples) |
| `tests/` | `test_server.py`, `test_page_contract.py`, `test_scripts.py`, `test_ics.py`, `test_providers.py`, `config.test.json` (fake config used via `BOARD_CONFIG`) |

## Hard rules (do not break)

- **Server is standard library only.** No pip dependencies, no frameworks. `zoneinfo`, `urllib`, `http.server` cover everything needed.
- **`ics.py` is standard library only too.** No `icalendar`, `recurring-ical-events`, `python-dateutil` or any pip package — parse ICS text by hand and expand recurrence with `datetime`/`zoneinfo` only.
- **`providers/` is standard library only too** (`urllib`, `subprocess`). No `requests`, no vendor SDKs.
- **Never log API tokens or put them in error messages.** `groceries.apiToken` may be a literal or `"${ENV_VAR}"`; resolve the env var at runtime and keep the token out of every exception, log line and HTTP response.
- **Page is one self-contained file.** No external requests, no CDN, no remote fonts, no frameworks, no build step, no npm. All CSS, JS and SVG are inline.
- **DOM is built with `textContent`, `createElement`, `createElementNS`, `setAttribute` only.** Never `innerHTML`, `outerHTML`, `insertAdjacentHTML` or `document.write`. `tests/test_page_contract.py` fails on `innerHTML` and on any external `http(s)` URL except the SVG namespace `http://www.w3.org/2000/svg`.
- **Icons are inline SVG paths.** Font Awesome Free 6.5.2 paths live in the page's registries (`FA_ICONS`, `DECOR_ICONS`); keep the CC BY 4.0 attribution comment.
- **Target browser is Safari 17 on an old iPad (1024x768 landscape).** Write ES5-style `var`/`function` code like the rest of the file; no modules, no optional chaining, no polyfills.
- **Leave the 46 px top-left gutter (`.brand-space`) empty** so iPadOS's close button does not cover the brand.
- **Edit `static/index.html` atomically** (write a temp file in `static/`, then `os.replace`). An open iPad reloads itself whenever the page file's sha1 changes, so a half-saved page can blank the wall.
- **Never weaken the PIN gate.** The `board_auth` cookie is derived from the configured pin; never log the pin, never commit it.
- **Never commit secrets or personal data:** `config.json`, `client_secret*.json`, `google-tokens.json`, `.env`, real calendar ids, family names, API tokens. They are gitignored; keep them that way.

## Configuration contract

- `config.json` sits next to `server.py`; `BOARD_CONFIG` overrides the path (tests use it). Keys and defaults are defined in `DEFAULTS` in `server.py`; `README.md` has the user-facing table.
- Defaults must stay generic and safe: missing config file gives defaults, missing `pin` makes `main()` exit with a message, missing lat/lon skips weather, missing `moonCalendar` skips the moon, missing `groceries.list` disables groceries, empty `calendars` skips the Google token call.
- **If you add or rename a config key:** update `DEFAULTS` in `server.py`, `config.example.json`, the README configuration table, and the tests that cover it.
- **Calendar source rule:** each entry in `calendars` is `{id, name, color}` plus an optional `ics` URL. If `ics` is present, fetch that URL and treat `id` as an arbitrary unique slug the user chose (events and `decoration` lists reference that slug); it is read-only and needs no Google credentials. If `ics` is absent, `id` is the Google Calendar API calendar id and the existing OAuth/API path is used. Both kinds coexist in one config.
- **Fetch dispatch lives in `server.fetch_calendar_events`** (per calendar, by source). Do not scatter the `ics` vs Google decision across callers.
- **`expand_ics(text, calendar, start_dt, end_dt, tz)` contract:** returns board-shaped event dicts (same shape as Google Calendar events, with `calendarId` set to the calendar's id/slug) falling inside the requested month window `[start_dt, end_dt)` in `tz`. `ics.py` also owns the fetch helper. Keep its signature stable unless you update `server.py` and `tests/test_ics.py` together.
- **Recurrence expansion must be bounded** (window-limited, no unbounded loops on infinite RRULEs) and covered by offline fixture tests in `tests/test_ics.py` (no network). Supported: `VEVENT` with `DTSTART`/`DTEND`/`DURATION`, `RRULE` `FREQ` DAILY/WEEKLY/MONTHLY/YEARLY with `INTERVAL`, `COUNT`, `UNTIL`, `BYDAY` (incl. ordinals), `BYMONTHDAY`, `BYMONTH`, `BYSETPOS`, plus `EXDATE`, `RDATE`, `RECURRENCE-ID` overrides; cancelled events skip; `VTODO`/`VJOURNAL`/`VTIMEZONE`/`VALARM` ignored.
- **Per-calendar errors are isolated:** an ICS fetch/parse failure (or a Google API failure) for one calendar is recorded in the `/api/board` `errors` array with the calendar name and must never break the other calendars or the rest of the board.
- **ICS-only configs must never call `google_access_token()`** — no Google Cloud project, `client_secret.json`, token file, `google_auth.py` or `list_calendars.py` required. Only call the Google path when a calendar lacks `ics` or `moonCalendar` is set.
- **`moonCalendar` stays a Google Calendar API calendar id** (`moonphase+<epoch ms>` event ids); it is never an ICS slug. Leave it `null` to skip the moon line.
- **Groceries provider rule:** `groceries.provider` is `"reminders"`, `"todoist"` or `"none"`. Absent or empty behaves as `"reminders"` when `list` is set (backward compatible), otherwise groceries are disabled. Provider keys: `list` (Reminders list name; Todoist project name, matched case-insensitively, or a project id), `projectId` (Todoist only, wins over `list`), `tag` (Reminders only, notes hashtag), `remindctl` (Reminders only, path; empty = auto-detect), `apiToken` (Todoist only; literal or `"${ENV_VAR}"`), `apiBase` (Todoist only; default `https://api.todoist.com/api/v1`).
- **Provider interface contract (`providers/base.py`):** each provider exposes `list_items() -> [{"id", "title"}]` for open items and `add_item(item) -> str` returning the cleaned item; `clean_item` strips control characters and enforces 1..120 chars with `ValueError`; service failures raise `RuntimeError` (with HTTP status and a short body snippet, never the token). A new service is a new `providers/<name>.py` plus a registry entry in `providers/__init__.py`, then `DEFAULTS`, `config.example.json`, README table and tests together.
- **Disabled groceries:** provider `none`, or no `list`/`projectId`, hides the groceries tab (`features.groceries` false) and `POST /api/groceries` returns 400 `groceries not configured`. A provider error is recorded in `errors` as `"groceries: ..."` and never breaks the rest of the board.
- **Changing the `calendars` or `groceries` config shape requires updating `config.example.json`, README and tests together** (`config.example.json` must stay valid JSON with the ICS example entries and the groceries provider keys).
- **If you change the `/api/board` payload:** update the page, the README API section, and `tests/test_server.py` together. The page tolerates missing `decor` / `features` (treats as empty / enabled) so an older server still renders.

## Page and API contract

- `GET /api/board?month=YYYY-MM` (PIN cookie) returns `generatedAt`, `version`, `month`, `monthStart`, `weather`, `moon`, `calendars`, `events`, `groceries`, `errors`, plus `decor: {birthdayCalendars, holidayCalendars}` and `features: {groceries}`.
- `version` is the sha1 of the raw `static/index.html`. The page polls, compares, and reloads itself when it changes; reload is deferred while the grocery input has text or the night screen is up.
- `render_page()` replaces the brand token in `static/index.html` with the html-escaped `name` from config. The token stays in exactly three places: `<title>`, the boot screen, and the header brand. Never hardcode a household name in the page.
- Night window (21:00-06:00 local) blacks out decoration visually; the clock and calendar stay.
- Source errors are collected into `errors`; the page only shows an offline banner, not per-source errors.

## Decoration

All client side in `static/index.html`: `DECOR` (order, accent colors, season motif, `seasons` table through 2032, birthday look, `people` overrides, `holidays` regex list, moon look), `DECOR_ICONS` (inline SVG registry), `decorFor()`, `seasonAt()`, `birthdayName()`, `applyDecor()`.

- **Birthday:** all-day event whose title contains "birthday" or "bday" and whose `calendarId` is in `decoration.birthdayCalendars`.
- **Holiday:** event in a `decoration.holidayCalendars` calendar whose title matches an entry in `DECOR.holidays`.
- **Season change:** today's local date matches a `DECOR.seasons[i].at` instant.
- **Full moon:** `moon.last` / `moon.next` from the payload is today.
- First match in `DECOR.order` wins.
- Extend by: adding a `DECOR.holidays` entry `{match, note, accent, motif}`; a person override `DECOR.people['Maya'] = {accent, motif}`; a motif in `DECOR_ICONS` (`{vb, root, parts}`); or a new rule in `decorFor()` plus its name in `DECOR.order`.
- Design rules: the callout banner sits at the top of the weather card, the corner motif in the weather card's corner, the accent underline on the header, the tint on today's cell. Nothing decorates inside calendar cells (other events would cover it). All decorated styling is gated behind `.app.deco` and `--acc` / `--acc-wash` / `--today-bg` so plain days render unchanged.

## Tests

- `tests/test_server.py` sets `BOARD_CONFIG=tests/config.test.json` before importing `server`. New unit tests monkeypatch `fetch_*` / `urllib` so they need no network or Google credentials.
- The live HTTP tests in `test_server.py` start the real server with the fake test config; calendar sources will report errors in the payload and the tests tolerate that. Do not point tests at the real config.
- `tests/test_page_contract.py` enforces the page invariants above.
- `tests/test_scripts.py` covers the OAuth helpers with no network.
- `tests/test_ics.py` covers `ics.py` and recurrence expansion against committed offline ICS fixtures; keep it network-free.
- `tests/test_providers.py` covers the grocery providers offline: monkeypatched `subprocess` for remindctl and a local loopback HTTP server for Todoist; never hit the real Todoist API in tests.
- `tests/config.test.json` must keep a config where calendars use the Google API path (no `ics`) so the existing tests stay meaningful; add ICS coverage in `test_ics.py` / targeted tests instead of pointing the whole suite at remote URLs.
- Add a test with every behavior change; run the full suite before finishing.

## Google auth flow

- `scripts/google_auth.py` runs the loopback OAuth flow (Desktop-app client, scope `calendar.readonly`, `access_type=offline`, `prompt=consent`) and writes `{"refresh_token", "scope", "obtained"}` mode 600.
- `scripts/list_calendars.py` uses `server.google_access_token()` to print the account's calendars for `config.json` (Google API calendars only; ICS-only setups don't need it or `google_auth.py`).
- Secret ICS URLs (Google Calendar → Settings → Integrate calendar → "Secret address in iCal format") are read-only credentials: never log them, never commit them, and mention them as passwords in docs.
- `server.google_access_token()` reads the client secret from `installed`, `web` or flat JSON and the refresh token from `{"refresh_token": ...}` or google-calendar-mcp's `{"default": {"refresh_token": ...}}`. Missing files must produce an error naming the path.

## Style

- Match the existing code: compact ES5-style JS in one IIFE with two-space indent; plain stdlib Python; comments explain why, not what; user-facing strings are short and glanceable (the board is read from across a kitchen).
- Keep changes small and reversible. Commit messages: imperative subject, body says why.
- Do not push or publish anything without asking the repo owner.
