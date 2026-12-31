#!/usr/bin/env python3
"""List Google calendars visible to the authorized account.

  python3 scripts/list_calendars.py [--json]

Prints a table of calendars (name, id, color, flags) so you can fill config.json:
  - copy ids into config.json "calendars" ([{"id","name","color"}, ...])
  - put the family calendar id in "decoration.birthdayCalendars"
  - put the holidays calendar id (ids containing #holiday@) in "decoration.holidayCalendars"
  - put a moon-phase calendar id in "moonCalendar" if wanted

With --json prints a JSON array of {id, name, color, primary, accessRole}.
Uses server.google_access_token() (imported lazily) for the access token.

No Google Cloud setup? You can skip OAuth entirely: in Google Calendar, open
Settings -> Integrate calendar -> "Secret address in iCal format" and put that
URL under an "ics" key on a calendar in config.json instead.
"""

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CALENDAR_LIST_URL = (
    "https://www.googleapis.com/calendar/v3/users/me/calendarList"
    "?maxResults=250&showHidden=true"
    "&fields=items(id,summary,backgroundColor,primary,accessRole,timeZone)"
)


def fetch_calendars(access_token, url=CALENDAR_LIST_URL, opener=None):
    """GET the user's calendarList; returns the list of raw items."""
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {access_token}"})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        raise ValueError(f"Google Calendar API error (HTTP {exc.code}): {detail or exc.reason}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ValueError(f"could not fetch calendar list: {exc}")
    return data.get("items") or []


def normalize(items):
    """Turn raw API items into [{id, name, color, primary, accessRole}]."""
    out = []
    for item in items:
        out.append({
            "id": item.get("id", ""),
            "name": item.get("summary", "(no name)"),
            "color": item.get("backgroundColor", ""),
            "primary": bool(item.get("primary")),
            "accessRole": item.get("accessRole", ""),
        })
    return out


def format_table(calendars):
    rows = []
    for c in calendars:
        flags = []
        if c["primary"]:
            flags.append("PRIMARY")
        if "#holiday@" in c["id"]:
            flags.append("holidays")
        rows.append((c["name"], c["id"], c["color"], ",".join(flags)))
    headers = ("NAME", "ID", "COLOR", "FLAGS")
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) if rows else len(headers[i])
              for i in range(len(headers))]
    lines = ["  ".join(headers[i].ljust(widths[i]) for i in range(len(headers))).rstrip()]
    lines.append("  ".join("-" * widths[i] for i in range(len(headers))))
    for r in rows:
        lines.append("  ".join(r[i].ljust(widths[i]) for i in range(len(headers))).rstrip())
    return "\n".join(lines)


def print_hints(calendars):
    print()
    print("Next steps for config.json:")
    print('  - Copy calendar ids into "calendars": [{"id": "...", "name": "...", "color": "#RRGGBB"}, ...]')
    print('  - Family/birthday calendar id -> "decoration": {"birthdayCalendars": ["<id>", ...]}')
    holiday_ids = [c["id"] for c in calendars if "#holiday@" in c["id"]]
    if holiday_ids:
        print(f'  - Holidays calendar id -> "decoration": {{"holidayCalendars": ["{holiday_ids[0]}", ...]}}')
    else:
        print('  - Holidays calendar id (ids containing #holiday@) -> "decoration": {"holidayCalendars": [...]}')
    print('  - Moon-phase calendar id (if wanted) -> "moonCalendar": "<id>"')
    print('  - No Google Cloud project? Use each calendar\'s secret ICS URL instead (Google Calendar'
          ' Settings -> Integrate calendar -> "Secret address in iCal format") as "ics" in "calendars".')


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "List Google calendars to fill config.json keys: 'calendars', "
            "'decoration.birthdayCalendars', 'decoration.holidayCalendars', and 'moonCalendar'. "
            "Needs Google Cloud OAuth; for ICS-only setups use each calendar's secret iCal URL "
            "(Google Calendar Settings -> Integrate calendar -> Secret address in iCal format) "
            "as the 'ics' key instead — no Google Cloud setup needed."
        )
    )
    parser.add_argument("--json", action="store_true",
                        help="print a JSON array of {id, name, color, primary, accessRole}")
    args = parser.parse_args(argv)
    try:
        sys.path.insert(0, str(REPO_ROOT))
        import server  # lazy import: server.py may be mid-edit
        token = server.google_access_token()
        calendars = normalize(fetch_calendars(token))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(calendars, indent=2))
        return 0
    if not calendars:
        print("No calendars returned.")
        return 0
    print(format_table(calendars))
    print_hints(calendars)
    return 0


if __name__ == "__main__":
    sys.exit(main())
