# kitchen-board

A self-hosted family wall board for an old iPad: household calendars (month, week, day), your local weather, moon phase, and a grocery list that writes to Apple Reminders, Todoist, or a provider you add. One Python file, one HTML page, no third-party packages.

Self-hosted; no vendor account or subscription.

The server binds loopback (`127.0.0.1`) and is meant to be published to your own tailnet with Tailscale — no LAN listener, no internet exposure. The page itself makes no external requests (all icons are inline SVG), so the board works on a Wi-Fi-only iPad that can reach the server.

## Features

- Month, week, and day calendar views (Sunday-first; multi-calendar with per-calendar colors). Calendars come from either a single secret `.ics` URL or the Google Calendar API — mix and match per calendar.
- Current weather + 3-day forecast from Open-Meteo (no API key).
- Moon phase line in the weather card, read from a Google "moon phase" calendar (optional; Google Calendar API only).
- Grocery list box that adds items to Apple Reminders, Todoist, or your own provider (`providers/<name>.py`) and shows the open items (optional).
- PIN gate with an on-screen keypad; long-lived HttpOnly cookie after login.
- Night dim: after 2 minutes idle between 9:00 pm and 6:00 am the board becomes a black clock (time, date, temp, next event); tap to wake.
- Self-healing page: polls every minute, reloads itself when the served page hash changes, overnight, or if data goes stale.
- Decoration: birthdays, holidays, equinox/solstice, and full moons tint the board and show a motif + greeting, all from data already fetched.
- Configuration in one gitignored `config.json`; server uses only the Python standard library.

## Requirements

- Python 3.9+ (`python3 --version`). macOS for the LaunchAgent; the server itself is stdlib-only and runs on Linux too.
- Calendars: any provider's secret `.ics` URL (recommended, no Google Cloud setup), **or** a Google account plus a Google Cloud project with the Google Calendar API enabled (free) for Google API calendars and the moon phase line.
- An iPad (tested on an old 2018 iPad, 1024x768 landscape) with Safari 17.
- Optional: [Tailscale](https://tailscale.com) on the Mac and iPad, so the board URL works off-LAN with HTTPS.
- Optional, for the grocery list: [`remindctl`](https://github.com/steipete/remindctl) (`brew install steipete/tap/remindctl`, macOS only) for the Apple Reminders provider, or a Todoist API token for the Todoist provider (any OS).

## Quick start

1. **Get the code** onto the Mac that will serve the board:
   ```bash
   git clone <your-repo-url> kitchen-board
   cd kitchen-board
   ```
2. **Create your config**:
   ```bash
   cp config.example.json config.json
   chmod 600 config.json
   ```
   Edit `config.json`: set `name`, `timezone`, `latitude`/`longitude`, and a `pin`. Calendars come next, in either option below.
3. **Set up calendars — pick Option A or Option B.** You can mix them: any calendar entry with an `"ics"` key is fetched from that URL; any without one uses the Google Calendar API with `"id"` as the Google calendar id.

   ### Option A (recommended): secret `.ics` URLs — no Google Cloud project

   Each calendar is just a read-only URL; you never create a cloud project, enable an API, or run an OAuth flow.

   - In Google Calendar on the web: **Settings → Settings for my calendars → pick a calendar → Integrate calendar → "Secret address in iCal format"**. Copy the URL. (Any other provider's `.ics` URL works too if it is reachable over `https`.)
   - Paste it into `calendars` with a short slug `"id"` of your choosing, e.g.:
     ```json
     "calendars": [
       {"id": "family", "name": "Family", "color": "#5FCB9E", "ics": "https://calendar.google.com/calendar/ical/.../private-.../basic.ics"},
       {"id": "holidays", "name": "Holidays", "color": "#4D9DE0", "ics": "https://calendar.google.com/calendar/ical/en.usa%23holiday%40group.v.calendar.google.com/public/basic.ics"}
     ]
     ```
   - Events and decoration lists reference that slug: set `decoration.birthdayCalendars` to `["family"]` and `decoration.holidayCalendars` to `["holidays"]` (or whatever ids you chose).
   - Leave `moonCalendar` as `null` (it needs the Google Calendar API path; the moon line is simply skipped). Groceries and weather work the same as always — weather only needs `latitude`/`longitude`.
   - Treat the secret `.ics` URL like a password: anyone holding it can read the calendar. Keep it out of git (`config.json` is gitignored).

   Option A needs **neither** `scripts/google_auth.py` nor `scripts/list_calendars.py`.

   ### Option B: Google Calendar API (OAuth)

   Use this for calendars without an `"ics"` key, or for the moon phase line. Steps:

   1. **Create a Google Cloud project** at <https://console.cloud.google.com>: create a project, then **APIs & Services → Library → Google Calendar API → Enable**.
   2. **Configure the OAuth consent screen** (APIs & Services → OAuth consent screen): External is fine; add your own Google account as a **test user**.
   3. **Create an OAuth client**: APIs & Services → Credentials → Create credentials → OAuth client ID → application type **Desktop app** → Create → **Download JSON**. Put it at the default path (create the directory if needed):
      ```bash
      mkdir -p ~/.config/kitchen-board
      mv ~/Downloads/client_secret_*.json ~/.config/kitchen-board/client_secret.json
      ```
      (Any path works — set `google.clientSecretFile` in `config.json`.)
   4. **Authorize Google Calendar** — opens a browser for the consent flow and writes the refresh token to `google.tokenFile`:
      ```bash
      python3 scripts/google_auth.py
      ```
      Flags: `--client-secret <path>`, `--token-file <path>`, `--no-browser` (prints the URL to paste).
   5. **List your calendars** and copy the ids/names/colors into `config.json`:
      ```bash
      python3 scripts/list_calendars.py --json
      ```
      Fill `calendars` **without** an `"ics"` key (e.g. `{"id": "<google-calendar-id>", "name": "Family", "color": "#5FCB9E"}`). Point `decoration.birthdayCalendars` and `decoration.holidayCalendars` at those ids, and optionally set `moonCalendar` to a calendar whose phases are published as `moonphase+<epoch-ms>` events (it stays a Google Calendar API calendar id; leave it `null` to skip the moon line).
4. **Run the server**:
   ```bash
   python3 server.py
   ```
   It prints `kitchen-board listening on http://127.0.0.1:8787`. The `BOARD_CONFIG` environment variable overrides the config path (default `config.json` next to `server.py`).
5. **Open the board** on the Mac at <http://127.0.0.1:8787> and enter your PIN. Check the header renders, calendars load, and the weather card shows your forecast (if `latitude`/`longitude` are set).
6. **Run the tests**:
   ```bash
   python3 -m unittest discover -s tests -v
   ```
   Tests use `tests/config.test.json` via `BOARD_CONFIG`, so they never read your real `config.json` or touch its secrets.

## Optional: grocery list

The grocery box is pluggable. `groceries.provider` picks where the list lives:

| `provider` | Where the list lives | Needs |
|---|---|---|
| `"reminders"` | Apple Reminders list, via `remindctl` | macOS + `remindctl` + Reminders access |
| `"todoist"` | A Todoist project, via the Todoist REST API | A Todoist API token (any OS) |
| `"none"` | Disabled — the tab is hidden | — |

Backward compatibility: with no `provider` set, a non-empty `groceries.list` behaves as `"reminders"`; no `provider` and no `list` (or `"provider": "none"`) disables groceries — the page hides the tab and `POST /api/groceries` returns `400 {"ok": false, "error": "groceries not configured"}`.

### Apple Reminders (macOS only)

1. Install `remindctl`:
   ```bash
   brew install steipete/tap/remindctl
   ```
2. Create a Reminders list (or reuse one) and set `groceries.list` in `config.json` (for example `"Groceries"`). `groceries.tag` is written into each item's notes as a hashtag (Reminders treats hashtags as tags). Leave `groceries.remindctl` empty to auto-detect the binary, or set a path.
3. On first use macOS asks for Reminders access for the process running the server (Terminal, or the LaunchAgent). Approve it in **System Settings → Privacy & Security → Reminders**. Adding an item writes it to the list; the board then shows the open (incomplete) items, which appear on any device sharing that Reminders list.

```json
"groceries": {
  "provider": "reminders",
  "list": "Groceries",
  "tag": "#via-kitchen",
  "remindctl": ""
}
```

### Todoist (any OS)

1. Get an API token: Todoist → **Settings → Integrations → Developer → API token**.
2. Export the token in the environment of the process that runs the server, so it stays out of `config.json`:
   ```bash
   export TODOIST_API_TOKEN="your-token-here"
   ```
   (For the LaunchAgent, add it to the plist's `EnvironmentVariables`, or export it in the shell profile the agent inherits. Alternatively put the literal token in `groceries.apiToken` — the config file is gitignored and `chmod 600`, but `${ENV_VAR}` is safer.)
3. Set `groceries.provider` to `"todoist"` and `groceries.list` to the Todoist **project name** (matched case-insensitively) or a project id. `groceries.projectId` may be given directly to skip the name lookup. `groceries.apiBase` defaults to `https://api.todoist.com/api/v1`; `groceries.tag` is not used by the Todoist provider.
4. Open (incomplete) tasks in that project show as the grocery list; adding an item creates a task with that text as its content in the project.

```json
"groceries": {
  "provider": "todoist",
  "list": "Groceries",
  "projectId": "",
  "apiToken": "${TODOIST_API_TOKEN}",
  "apiBase": "https://api.todoist.com/api/v1"
}
```

`apiToken` is either the literal token or `"${ENV_VAR}"` to read it from an environment variable at request time. Provider failures (bad token, unknown project, network error) are collected in `/api/board` `errors` as `"groceries: ..."` and never break the rest of the board.

### Disable groceries

```json
"groceries": { "provider": "none" }
```

## Optional: Tailscale + LaunchAgent

Publish the loopback server on your tailnet with HTTPS:

```bash
tailscale serve --bg --https=8443 127.0.0.1:8787
```

Open the printed tailnet URL (`https://<machine>.<tailnet>.ts.net:8443`) from the iPad signed in to the same tailnet. Tailscale Serve terminates HTTPS and forwards to loopback, so the server never listens on the LAN.

Start the server at boot as a per-user LaunchAgent. Run this from **Terminal.app** on the Mac (launchctl is blocked in some sandboxes):

```bash
bash launchd/install-agent.sh
```

The script generates `~/Library/LaunchAgents/com.<your-username>.kitchen-board.plist` (label `com.<your-username>.kitchen-board`, `RunAtLoad` + `KeepAlive`, log at `~/Library/Logs/kitchen-board.log`), stops any manual copy (`pkill`), bootstraps the agent, and curls `/api/health`. Re-run it after moving the repo or changing `python3`. The server must have a `config.json` with a `pin` or it exits with a clear message. Follow the log with `tail -f ~/Library/Logs/kitchen-board.log`. The health check uses port 8787 unless `BOARD_PORT` is set in the script's environment.

## iPad: make it an always-on wall board

The lock comes from iPadOS, not Safari — Safari has no kiosk mode. Five minutes, on the iPad:

1. **Tailscale** — App Store → Tailscale → sign in with the same tailnet account as the Mac → leave the VPN on. (The board URL only resolves on the tailnet.)
2. **Open the board** — Safari → `https://<machine>.<tailnet>.ts.net:8443` → enter the PIN on the keypad.
3. **Add to Home Screen** — Share → Add to Home Screen → name it whatever you called board `name`. It now opens standalone with no tabs or address bar.
4. **Auto-Lock never** — Settings → Display & Brightness → Auto-Lock → **Never**.
5. **Guided Access** — Settings → Accessibility → Guided Access → on, set a passcode. Open the Home Screen icon, then **triple-click the Home button** to lock it in. Exit = triple-click Home + Touch ID.
6. **Landscape + power** — rotate to landscape (rotation lock off in Control Center), plug into the wall charger, mount it.

Notes:

- **46px top-left gutter:** the page keeps the top-left 46px of the header clear because iPadOS places its full-screen close button over that corner. Don't move the brand text or controls into it.
- The page polls `/api/board` every minute (calendar, weather, groceries update in place). It reloads itself when the served page version changes, at 4:00–4:15 am nightly, or if data goes stale for 10 minutes; it also re-requests the screen wake lock.
- **Night dim:** between 9:00 pm and 6:00 am the board falls back to a black clock screen (time, date, temp, next event) after 2 minutes without a touch; any tap brings the board back, and it returns to the board by itself at 6:00 am. Outside those hours it never dims. While dimmed, reloads (new build / 4 am) are deferred until the screen is awake.
- **iPad brightness is still the iPad's own:** the page can only turn its pixels near-black, not the backlight. For a darker room, also drop Control Center brightness, or add a Shortcuts personal automation (9:00 pm Set Brightness 0%, 6:00 am back up), and leave Auto-Brightness on in Settings.
- Guided Access removes manual refresh, so the page heals itself.
- A permanently plugged-in wall iPad sits at 100% charge; watch older batteries for swelling over the years.
- If triple-click exit proves too easy to hit, escalate to Apple Configurator Single App Mode (erases the iPad first).

## Configuration reference (`config.json`)

`config.json` lives at the repo root and is gitignored — `chmod 600` it since it holds the PIN and any secret `.ics` URLs. Point `BOARD_CONFIG` at another path if you prefer. Every key is optional; defaults shown.

| Key | Default | Notes |
|---|---|---|
| `name` | `"Family Hub"` | Browser title, boot screen, header brand. |
| `timezone` | `"America/Chicago"` | IANA timezone name for event times and weather dates. |
| `latitude`, `longitude` | `null` | Decimal degrees. If either is missing, weather is skipped. |
| `pin` | `""` | Board PIN. The server refuses to start if empty. |
| `host` | `"127.0.0.1"` | Bind address. Keep loopback unless you know why. |
| `port` | `8787` | HTTP port. |
| `calendars` | `[]` | `[{"id": "...", "name": "Family", "color": "#5FCB9E"}]` — calendars shown in the grid. Add `"ics": "https://.../basic.ics"` to fetch a calendar from its secret ICS URL (here `id` is any unique slug you choose); without `"ics"`, `id` is the Google Calendar API calendar id. |
| `moonCalendar` | `null` | Google Calendar API calendar id for the weather-card moon line (Google API path only); skipped if unset or unreadable. |
| `decoration.birthdayCalendars` | `[]` | Calendar ids (or ICS slugs) scanned for all-day birthday events. |
| `decoration.holidayCalendars` | `[]` | Calendar ids (or ICS slugs) scanned for holiday titles matching `DECOR.holidays`. |
| `groceries.provider` | `""` | Grocery backend: `"reminders"` (Apple Reminders via `remindctl`, macOS), `"todoist"` (Todoist REST API), `"none"` (disabled). Empty with `list` set behaves as `"reminders"`; empty with no `list` disables groceries. |
| `groceries.list` | `null` | Reminders list name (`reminders`) or Todoist project name (case-insensitive) / project id (`todoist`). `null` with no `provider`/`"none"` disables groceries. |
| `groceries.projectId` | `""` | Todoist project id; when set, skips the project-name lookup. |
| `groceries.tag` | `"#via-kitchen"` | `reminders` only: hashtag written into each added item's note. |
| `groceries.remindctl` | `""` | `reminders` only: path to `remindctl`; empty = auto-detect. |
| `groceries.apiToken` | `""` | `todoist` only: API token, or `"${ENV_VAR}"` to read it from the environment (recommended; keeps the token out of `config.json`). |
| `groceries.apiBase` | `"https://api.todoist.com/api/v1"` | `todoist` only: REST API base URL. |
| `google.clientSecretFile` | `"~/.config/kitchen-board/client_secret.json"` | OAuth client JSON downloaded from Google Cloud; `~` expanded. Only needed when some calendar (or `moonCalendar`) uses the Google Calendar API. |
| `google.tokenFile` | `"~/.config/kitchen-board/google-tokens.json"` | Refresh token written by `scripts/google_auth.py`; `~` expanded. |

## API reference

The page is served at `GET /` (with the brand name token in `static/index.html` replaced by `name` at serve time). JSON endpoints:

- `GET /api/health` → `{"ok": true}` (no auth).
- `GET /api/board?month=YYYY-MM` (PIN cookie required) → `generatedAt`, `version` (short hash of the page file; drives the iPad self-reload), `month`, `monthStart`, `weather`, `moon`, `calendars`, `events`, `groceries`, `errors`, `decor` (`{"birthdayCalendars": [...], "holidayCalendars": [...]}`), `features` (`{"groceries": true|false}`). `month` defaults to the current month; malformed months get `400 {"error": ...}`. `moon` = `{phase, last:{name,at}, next:{name,at}}` (e.g. `"phase": "Waning gibbous"`) or `null`. `weather` is `null` when coordinates are unset or Open-Meteo fails. Non-fatal source failures (a calendar, weather, moon, groceries) are collected in `errors` while the rest of the board loads; per-calendar fetch/parse failures include the calendar name.
- `POST /api/login` `{"pin": "1234"}` → `200 {"ok": true}` and sets the `board_auth` cookie (HttpOnly, SameSite=Lax, 1 year); wrong PIN → `401 {"ok": false, "error": "wrong pin"}`.
- `POST /api/groceries` `{"item": "milk"}` (PIN cookie required) → adds the item through the configured provider (Apple Reminders via `remindctl add --title <item> --list <list> --notes "<tag>"`, or a Todoist task with the text as content in the configured project) and returns `200 {"ok": true, "groceries": [...]}` with the open list. When groceries are disabled (`provider: "none"`, or no provider and no `list`) it returns `400 {"ok": false, "error": "groceries not configured"}`.

Data sources:

- **ICS URLs** (per calendar with `"ics"`) — fetched read-only over HTTPS on each board refresh by the stdlib parser in `ics.py`; no Google Cloud project or OAuth token needed. The parser (`ics.py`) handles `VEVENT`s with `DTSTART`/`DTEND`/`DURATION` and `RRULE` `FREQ` DAILY/WEEKLY/MONTHLY/YEARLY with `INTERVAL`, `COUNT`, `UNTIL`, `BYDAY` (including ordinals), `BYMONTHDAY`, `BYMONTH`, `BYSETPOS`, plus `EXDATE`, `RDATE` and `RECURRENCE-ID` overrides; cancelled events are skipped, and `VTODO`/`VJOURNAL`/`VTIMEZONE`/`VALARM` are ignored. A per-calendar fetch or parse error appears in the `/api/board` `errors` array with the calendar name and never breaks the other calendars.
- **Google Calendar API** (calendars without `"ics"`, and `moonCalendar`) — OAuth refresh token from `google.tokenFile`, client from `google.clientSecretFile`. Event times are converted from UTC to `timezone`. Accepts token files shaped `{"refresh_token": ...}` (written by `google_auth.py`) or `{"default": {"refresh_token": ...}}` (google-calendar-mcp style). Only needed for calendars (or the moon) that use this path — an ICS-only setup never reads the token.
- **Open-Meteo** — no API key; current temp + WMO label, today's high/low, precip chance, 3-day daily block. The page maps WMO codes to weather icons.
- **Moon calendar** (optional, Google API only) — phase events whose ids carry the exact instant (`moonphase+<epoch ms>`); the current phase name is interpolated from the last phase plus the next phase's date. Cached 12 h.
- **Groceries** — via the configured provider in the `providers/` package: Apple Reminders through `remindctl` (`list <list> --json`, `add --title ... --list ... --notes ...`, macOS only) or Todoist through its REST API (`Authorization: Bearer <token>`, `GET /projects`, `GET /tasks`, `POST /tasks`). Provider failures are reported in the `errors` array as `"groceries: ..."` without breaking the rest of the board.

## Adding another grocery provider

Providers live in the `providers/` package (`providers/__init__.py` registry, `providers/reminders.py`, `providers/todoist.py`; shared base/validation in the package). Each provider implements:

- `list_items() -> [{"id": ..., "title": ...}]` — the open items.
- `add_item(item) -> str` — validates the item (`ValueError` on a bad item), adds it, returns the new item's id.

To add a service:

1. Write `providers/<name>.py` with those two methods. Standard library only (`urllib`, `subprocess`); raise `RuntimeError` with the HTTP status and a short body snippet on service failures, and never include the token in an error.
2. Register it in `providers/__init__.py` under its provider name.
3. Add its config keys to `groceries` in `server.py`'s `DEFAULTS`, `config.example.json`, and the table above.
4. Add offline tests (`tests/test_providers.py` covers providers with a local HTTP server and monkeypatched `subprocess`; never hit a real service).

## Decoration

The page takes a small pop of color from the day, using only data it already fetches (no extra API call, no external requests):

| Trigger | Source | Example |
|---|---|---|
| birthday | All-day event in a `decoration.birthdayCalendars` calendar whose title contains `birthday` or `bday` (name is parsed from the title, e.g. "Maya's birthday") | `HAPPY BIRTHDAY, MAYA` |
| holiday | Event in a `decoration.holidayCalendars` calendar whose title matches an entry in `DECOR.holidays` | `NEW YEAR'S EVE`, `ST. PATRICK'S DAY` |
| season | equinox / solstice instant in `DECOR.seasons` (table through 2032), on its local calendar date | `FIRST DAY OF SPRING` |
| full moon | `moon.last` or `moon.next` is `Full moon` on today's date | `FULL MOON` |

`decoration.birthdayCalendars` and `decoration.holidayCalendars` hold calendar ids — the ICS slug for ICS calendars, or the Google calendar id for API calendars. Triggers are tried in `DECOR.order` and the first one that fires wins (a birthday beats a holiday on the same date). On a decorated day the weather card shows a banner (motif + greeting) at the top and puts the motif in its corner, the header underline takes the day's accent with a faint wash on the left, and today's cell (or week row) is tinted with a colored day number. On a plain day only the season's motif (snow, blossom, sun, leaf) sits in the weather card corner. Calendar cells themselves are never decorated — that's a deliberate design choice to keep the grid readable.

All of it lives in `static/index.html` (`DECOR`, `DECOR_ICONS`, `decorFor`, `applyDecor`). To extend:

- **new holiday/occasion:** add `{ match: /^title$/i, note: '...', accent: '#hex', motif: 'name' }` to `DECOR.holidays`; its `match` regex is tested against event titles in `decoration.holidayCalendars`.
- **someone's own colors:** `DECOR.people['Maya'] = { accent: '#F07A93', motif: 'heart' }` (keyed by first name parsed from the birthday event).
- **new motif art:** add an entry to `DECOR_ICONS` (inline SVG parts: `vb`, `root` attrs, `parts` list).
- **new trigger kind:** add a rule in `decorFor` and put its name in `DECOR.order`.
- **different calendars to watch:** edit `decoration.birthdayCalendars` / `decoration.holidayCalendars` in `config.json` (no page edit needed).

Season instants run through 2032; extend `DECOR.seasons` (UTC times) after that. Holidays not in `DECOR.holidays` (Daylight Saving Time, Tax Day, etc.) stay plain.

## Project layout

| Piece | Where |
|---|---|
| Server (Python stdlib, no deps) | `server.py` → `127.0.0.1:8787` |
| Stdlib ICS parser + fetch helper | `ics.py` |
| Grocery providers (registry, reminders, todoist) | `providers/` (`providers/__init__.py`, `providers/reminders.py`, `providers/todoist.py`) |
| Board page (single HTML file, inline CSS/JS/SVG) | `static/index.html` |
| Example config | `config.example.json` (copy to `config.json`) |
| Google OAuth helper (writes refresh token; Option B only) | `scripts/google_auth.py` |
| Calendar id lister (Option B only) | `scripts/list_calendars.py` |
| LaunchAgent installer (generates plist at run time) | `launchd/install-agent.sh` |
| Tests | `tests/` (`tests/config.test.json` via `BOARD_CONFIG`; `tests/test_ics.py` covers the ICS parser offline; `tests/test_providers.py` covers the grocery providers offline) |
| Agent working guide | `AGENTS.md` |
| License | `LICENSE` (MIT) |

## Security notes

- The board is protected by a PIN gate; `POST /api/login` sets an HttpOnly cookie valid for one year. Treat the PIN as a household speed bump, not strong auth — keep the server off the public internet and on loopback/tailnet only.
- **Secret `.ics` URLs are credentials.** Anyone with the URL can read that calendar without signing in. Never commit them; `config.json` is gitignored and `chmod 600`. If a URL leaks, use Google Calendar's "Reset" on the secret address in the Integrate calendar settings to invalidate it.
- Never commit `config.json` (it holds the PIN, any ICS URLs, and any literal `groceries.apiToken`), `client_secret*.json`, `google-tokens.json`, or `.env*`; all are gitignored. `chmod 600` `config.json` and your token/client-secret files (they live outside the repo by default, under `~/.config/kitchen-board/`). Prefer `"apiToken": "${TODOIST_API_TOKEN}"` so the token lives in an environment variable instead of `config.json`; provider errors never include the token.
- The server sends `Cache-Control: no-store` on everything, including the page, and the page reloads on page-hash change.
- No third-party libraries or CDNs: icons are inline SVG paths, fonts are system fonts, no external requests from the page.

## Attribution

Weather and UI icons are Font Awesome Free 6.5.2 by Fonticons, Inc. (<https://fontawesome.com>), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), inlined as SVG paths — see the comment in `static/index.html`. Moon phase glyphs are drawn in the page. Weather data from [Open-Meteo](https://open-meteo.com). Calendar data from the Google Calendar API or calendar ICS feeds.

## Troubleshooting

- **Server exits: "pin is not set"** — add `"pin": "1234"` (your choice) to `config.json` or set `BOARD_CONFIG` to the right file.
- **Google sign-in says "Access blocked"** — add your Google account as a test user on the OAuth consent screen, or publish the app. (ICS-only setups never see this.)
- **`invalid_grant` / calendar errors after a while** — re-run `python3 scripts/google_auth.py`.
- **ICS calendar shows nothing / errors** — its fetch or parse error is listed in the `/api/board` payload's `errors` array with the calendar name (and never breaks the other calendars). Check the URL is the exact secret iCal address, is reachable over HTTPS, and that its `"id"` slug matches what `decoration.birthdayCalendars` / `decoration.holidayCalendars` reference.
- **ICS recurrence looks wrong** — the stdlib parser supports `RRULE` `FREQ` DAILY/WEEKLY/MONTHLY/YEARLY with `INTERVAL`, `COUNT`, `UNTIL`, `BYDAY` (incl. ordinals), `BYMONTHDAY`, `BYMONTH`, `BYSETPOS`, plus `EXDATE`, `RDATE` and `RECURRENCE-ID` overrides. Other RRULE parts are ignored, so exotic rules may place or skip occurrences; cancelled events are skipped.
- **Calendar / weather / moon / groceries errors** — they're collected in the `/api/board` payload's `errors` array (the page itself only shows an offline banner, not per-source errors); check the payload or `~/Library/Logs/kitchen-board.log`. A bad calendar id only breaks that calendar.
- **Groceries tab missing or `groceries not configured`** — groceries are disabled: `groceries.provider` is `"none"`, or there is no `provider` and no `list`. Set `provider` to `"reminders"` or `"todoist"` and a list / project name.
- **Groceries provider errors** — they appear in the `/api/board` `errors` array as `"groceries: ..."` (a non-2xx response becomes a `RuntimeError` with the status and a short body snippet, never the token). If a `"${ENV_VAR}"` token is set, confirm the variable is exported in the server process's environment.
- **Reminders provider: "remindctl not found"** — install `brew install steipete/tap/remindctl`, or set `groceries.remindctl` to its full path; allow Reminders access in System Settings → Privacy & Security.
- **Todoist 401 / unauthorized** — `groceries.apiToken` is wrong, expired, or the `${ENV_VAR}` it names is unset in the server's environment. Copy a fresh token from Todoist → Settings → Integrations → Developer → API token.
- **Todoist project not found** — `groceries.list` doesn't match any Todoist project name (matched case-insensitively); set `groceries.projectId` to the project id directly, or fix the name.
- **Weather card empty** — `latitude`/`longitude` unset, or Open-Meteo unreachable; check `timezone` is a valid IANA name.
- **Moon line missing** — `moonCalendar` unset (expected in ICS-only setups), the calendar isn't shared with your Google account, its event ids don't carry `moonphase+<epoch ms>`, or the Google Calendar API path (OAuth setup) isn't configured. The moon line requires the Google API path, not an ICS URL.
- **Safari shows an old page** — the server is `no-store` and the page reloads when `version` changes, but an iPad Home Screen app can hold on; close it from the app switcher or wait for the nightly 4 am reload. If you just edited `static/index.html`, the next poll picks up the new hash.
- **`launchctl` says "Operation not permitted"** — run `launchd/install-agent.sh` from Terminal.app, not inside a sandboxed runner.
- **Port already in use** — change `port` in `config.json` (and set `BOARD_PORT` for the installer's health check), or stop the old server with `pkill -f server.py`.
- **Board not reachable from the iPad** — confirm Tailscale is on on both devices and `tailscale serve --bg --https=8443 127.0.0.1:8787` is running on the Mac; open the exact `https://…:8443` URL.
