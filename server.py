#!/usr/bin/env python3
"""Family board server.

Serves one HTML page plus JSON endpoints on 127.0.0.1 (published to the
tailnet with `tailscale serve`), no third-party dependencies.

Settings come from a gitignored config.json next to this file (override the
path with the BOARD_CONFIG environment variable; see config.example.json).
Everything has a safe default, so the server can be imported and tested with
no config file at all.

  GET  /api/health      -> {"ok": true}
  GET  /api/board?month=YYYY-MM
  POST /api/login       {"pin": "1234"}  -> sets the auth cookie
  POST /api/groceries   {"item": "milk"} -> adds to the configured list
"""

import copy
import hashlib
import hmac
import html
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import ics
import providers
from providers import reminders as reminders_provider

BASE_DIR = Path(__file__).resolve().parent
STATIC_HTML = BASE_DIR / "static" / "index.html"

BRAND_TOKEN = "{{BOARD_NAME}}"

COOKIE_NAME = "board_auth"
COOKIE_PAYLOAD = "kitchen-board-v1"

DEFAULTS = {
    "name": "Family Hub",
    "timezone": "America/Chicago",
    "latitude": None,
    "longitude": None,
    "pin": "",
    "host": "127.0.0.1",
    "port": 8787,
    "calendars": [],
    "moonCalendar": None,
    "decoration": {"birthdayCalendars": [], "holidayCalendars": []},
    "groceries": {
        "provider": "",          # "" = auto: "reminders" if "list" is set, else disabled
        "list": None,            # reminders list name; todoist project name or id
        "projectId": "",         # todoist only; wins over "list"
        "tag": "#via-kitchen",   # reminders only: notes hashtag
        "remindctl": "",         # reminders only: path; "" = auto-detect
        "apiToken": "",          # todoist only: literal, or "${ENV_VAR}"
        "apiBase": "https://api.todoist.com/api/v1",  # todoist only
    },
    "google": {
        "clientSecretFile": "~/.config/kitchen-board/client_secret.json",
        "tokenFile": "~/.config/kitchen-board/google-tokens.json",
    },
}


def _html_version():
    """Short content hash of the served page, so open clients notice a new build."""
    try:
        return hashlib.sha1(STATIC_HTML.read_bytes()).hexdigest()[:10]
    except OSError:
        return ""


# ---------------------------------------------------------------- config

def _merge(base, override):
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def config_path():
    env = os.environ.get("BOARD_CONFIG")
    path = Path(env).expanduser() if env else (BASE_DIR / "config.json")
    return path.resolve()


def load_config(path=None):
    """Load config.json merged over DEFAULTS. Missing file -> defaults.

    Pure: does not mutate module state. Raises ValueError (naming the file) on
    invalid JSON.
    """
    cfg_path = Path(path).expanduser().resolve() if path is not None else config_path()
    cfg = copy.deepcopy(DEFAULTS)
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON in config file {cfg_path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ValueError(f"config file {cfg_path} must contain a JSON object")
        cfg = _merge(cfg, raw)
    google = cfg.get("google")
    if not isinstance(google, dict):
        google = {}
    for key in ("clientSecretFile", "tokenFile"):
        val = google.get(key)
        if isinstance(val, str):
            google[key] = str(Path(val).expanduser())
    cfg["google"] = google
    return cfg


def _resolve_remindctl(value):
    return reminders_provider.resolve_remindctl(value)


CONFIG_PATH = config_path()
CFG = load_config()
PIN = str(CFG.get("pin") or "")
HOST = str(CFG.get("host") or "127.0.0.1")
PORT = int(CFG.get("port") or 8787)
TZ_NAME = str(CFG.get("timezone") or "America/Chicago")
TZ = ZoneInfo(TZ_NAME)
LAT = CFG.get("latitude")
LON = CFG.get("longitude")
CALENDARS = list(CFG.get("calendars") or [])
MOON_CAL = CFG.get("moonCalendar") or None
BOARD_NAME = str(CFG.get("name") or "Family Hub")
DECOR = {
    "birthdayCalendars": list((CFG.get("decoration") or {}).get("birthdayCalendars") or []),
    "holidayCalendars": list((CFG.get("decoration") or {}).get("holidayCalendars") or []),
}
_groc = CFG.get("groceries") or {}
# Backward-compatible module attributes: tests and scripts still read/patch these.
# GROCERY_LIST is the configured list/project name (None/"" = groceries disabled).
GROCERY_LIST = _groc.get("list") or None
GROCERY_TAG = _groc.get("tag", "#via-kitchen")
REMINDCTL = _resolve_remindctl(_groc.get("remindctl") or "")
# Effective provider name: "reminders" (default when a list is set), "todoist", or "none".
GROCERY_PROVIDER = providers.resolve_name(_groc)
# True when the groceries block is complete enough for the provider to run.
GROCERIES_CONFIGURED = providers.is_configured(_groc, GROCERY_PROVIDER)
# The resolved provider instance, or None when groceries are disabled/unconfigured.
GROCERIES = providers.get_provider(GROCERY_PROVIDER, _groc) if GROCERIES_CONFIGURED else None
GOOGLE_CREDENTIALS = Path((CFG.get("google") or {}).get("clientSecretFile") or DEFAULTS["google"]["clientSecretFile"]).expanduser()
GOOGLE_TOKENS = Path((CFG.get("google") or {}).get("tokenFile") or DEFAULTS["google"]["tokenFile"]).expanduser()

AUTH_VALUE = hmac.new(PIN.encode(), COOKIE_PAYLOAD.encode(), hashlib.sha256).hexdigest() if PIN else ""

WMO_LABELS = {
    0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Freezing fog", 51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow",
    77: "Snow grains", 80: "Rain showers", 81: "Rain showers", 82: "Heavy showers",
    85: "Snow showers", 86: "Heavy snow showers", 95: "Thunderstorm",
    96: "Thunderstorm, hail", 99: "Thunderstorm, hail",
}

CAL_TTL = 300
WEATHER_TTL = 600
GROCERY_TTL = 20

_cache = {}
_cache_lock = threading.Lock()
_token_lock = threading.Lock()
_token = {"value": None, "expires": 0.0}


def render_page(path=None):
    """Read the page and substitute the brand token with the html-escaped name."""
    page_path = Path(path) if path is not None else STATIC_HTML
    text = page_path.read_text(encoding="utf-8")
    return text.replace(BRAND_TOKEN, html.escape(str(BOARD_NAME))).encode("utf-8")


def cache_get(key, ttl):
    with _cache_lock:
        hit = _cache.get(key)
    if hit is not None and hit[0] > time.time():
        return hit[1]
    return None


def cache_put(key, value, ttl):
    with _cache_lock:
        _cache[key] = (time.time() + ttl, value)


# ---------------------------------------------------------------- http helpers

def http_get_json(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _load_client_secret():
    if not GOOGLE_CREDENTIALS.exists():
        raise FileNotFoundError(f"google client secret file not found: {GOOGLE_CREDENTIALS}")
    raw = json.loads(GOOGLE_CREDENTIALS.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        if isinstance(raw.get("installed"), dict):
            return raw["installed"]
        if isinstance(raw.get("web"), dict):
            return raw["web"]
        if "client_id" in raw and "client_secret" in raw:
            return raw
    raise ValueError(f"google client secret file has no client_id/client_secret: {GOOGLE_CREDENTIALS}")


def _load_token():
    if not GOOGLE_TOKENS.exists():
        raise FileNotFoundError(
            f"google token file not found: {GOOGLE_TOKENS} (run scripts/google_auth.py)"
        )
    raw = json.loads(GOOGLE_TOKENS.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        if isinstance(raw.get("refresh_token"), str):
            return raw
        if isinstance(raw.get("default"), dict) and isinstance(raw["default"].get("refresh_token"), str):
            return raw["default"]
    raise ValueError(f"google token file has no refresh_token: {GOOGLE_TOKENS}")


def google_access_token():
    with _token_lock:
        if _token["value"] and _token["expires"] > time.time() + 60:
            return _token["value"]
        cred = _load_client_secret()
        tokens = _load_token()
        body = urllib.parse.urlencode({
            "client_id": cred["client_id"],
            "client_secret": cred["client_secret"],
            "refresh_token": tokens["refresh_token"],
            "grant_type": "refresh_token",
        }).encode()
        req = urllib.request.Request(cred.get("token_uri", "https://oauth2.googleapis.com/token"), data=body)
        with urllib.request.urlopen(req, timeout=20) as r:
            tok = json.load(r)
        _token["value"] = tok["access_token"]
        _token["expires"] = time.time() + int(tok.get("expires_in", 3300))
        return _token["value"]


# ---------------------------------------------------------------- data sources

def parse_event(ev, calendar):
    s = ev.get("start") or {}
    e = ev.get("end") or {}
    title = ev.get("summary") or "(no title)"
    base = {"id": ev.get("id", ""), "calendarId": calendar["id"], "title": title}
    if s.get("date"):
        base.update({
            "start": s["date"], "end": e.get("date", s["date"]),
            "allDay": True, "date": s["date"],
        })
        return base
    sdt = datetime.fromisoformat(s["dateTime"].replace("Z", "+00:00")).astimezone(TZ)
    edt = datetime.fromisoformat(e["dateTime"].replace("Z", "+00:00")).astimezone(TZ) \
        if e.get("dateTime") else sdt + timedelta(hours=1)
    base.update({
        "start": sdt.isoformat(timespec="seconds"),
        "end": edt.isoformat(timespec="seconds"),
        "allDay": False,
        "date": sdt.date().isoformat(),
    })
    return base


def month_window(month_str):
    """Return (grid_start, grid_end) as tz-aware datetimes for a YYYY-MM month."""
    y, m = (int(x) for x in month_str.split("-"))
    first = date(y, m, 1)
    grid_start = first - timedelta(days=(first.weekday() + 1) % 7)  # Sunday on/before the 1st
    grid_end = grid_start + timedelta(days=42)            # exclusive, 6 rows
    start_dt = datetime(grid_start.year, grid_start.month, grid_start.day, tzinfo=TZ)
    end_dt = datetime(grid_end.year, grid_end.month, grid_end.day, tzinfo=TZ)
    return start_dt, end_dt


def fetch_calendar_events(month_str):
    if not CALENDARS:
        return [], []
    start_dt, end_dt = month_window(month_str)
    tmin = start_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmax = end_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # ICS-only setups must not need Google credentials at all.
    needs_google = any(not cal.get("ics") for cal in CALENDARS)
    headers = {}
    if needs_google:
        token = google_access_token()
        headers = {"Authorization": "Bearer " + token}
    events, errors = [], []
    for cal in CALENDARS:
        name = cal.get("name") or cal.get("id") or "(calendar)"
        try:
            if cal.get("ics"):
                if not cal.get("id"):
                    raise ValueError("calendar is missing \"id\"")
                text = ics.fetch_ics(cal["ics"])
                events.extend(ics.expand_ics(text, cal, start_dt, end_dt, TZ))
                continue
            if not cal.get("id"):
                raise ValueError("calendar needs \"id\" or \"ics\"")
            cid = urllib.parse.quote(cal["id"], safe="")
            qs = urllib.parse.urlencode({
                "timeMin": tmin, "timeMax": tmax, "singleEvents": "true",
                "orderBy": "startTime", "maxResults": "250",
            })
            url = f"https://www.googleapis.com/calendar/v3/calendars/{cid}/events?{qs}"
            data = http_get_json(url, headers=headers)
            for ev in data.get("items", []):
                if ev.get("status") == "cancelled":
                    continue
                events.append(parse_event(ev, cal))
        except Exception as exc:  # keep the other calendars
            errors.append(f"{name}: {exc}")
    events.sort(key=lambda e: (e["date"], not e["allDay"], e["start"], e["title"]))
    return events, errors


def fetch_weather():
    qs = urllib.parse.urlencode({
        "latitude": LAT, "longitude": LON,
        "current": "temperature_2m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "temperature_unit": "fahrenheit",
        "timezone": TZ_NAME,
        "forecast_days": "3",
    })
    data = http_get_json("https://api.open-meteo.com/v1/forecast?" + qs)
    cur = data.get("current", {})
    day = data.get("daily", {})
    code = int(cur.get("weather_code", 0))
    days = []
    for i, when in enumerate(day.get("time") or []):
        dcode = int((day.get("weather_code") or [0] * (i + 1))[i] or 0)
        days.append({
            "date": when,
            "code": dcode,
            "label": WMO_LABELS.get(dcode, "Weather"),
            "highF": round(float((day.get("temperature_2m_max") or [0])[i]), 1),
            "lowF": round(float((day.get("temperature_2m_min") or [0])[i]), 1),
            "precipChance": int((day.get("precipitation_probability_max") or [0])[i] or 0),
        })
    return {
        "tempF": round(float(cur.get("temperature_2m", 0)), 1),
        "code": code,
        "label": WMO_LABELS.get(code, "Weather"),
        "highF": round(float((day.get("temperature_2m_max") or [0])[0]), 1),
        "lowF": round(float((day.get("temperature_2m_min") or [0])[0]), 1),
        "precipChance": int((day.get("precipitation_probability_max") or [0])[0] or 0),
        "days": days,
    }


MOON_TTL = 12 * 3600

MOON_NEXT_NAME = {
    "New moon": "Waxing crescent",
    "First quarter": "Waxing gibbous",
    "Full moon": "Waning gibbous",
    "Last quarter": "Waning crescent",
}


def _moon_label(title):
    """'Full moon 7:28pm' -> 'Full moon'."""
    return re.sub(r"\s+\d{1,2}:\d{2}\s*[ap]m$", "", title, flags=re.I).strip()


def fetch_moon():
    """Current lunar phase and the next phase change, from the Moon calendar.

    The calendar's event ids carry the exact phase instant: moonphase+<epoch ms>.
    """
    if not MOON_CAL:
        return None
    now = datetime.now(TZ)
    tmin = (now - timedelta(days=20)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmax = (now + timedelta(days=20)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    token = google_access_token()
    cid = urllib.parse.quote(MOON_CAL, safe="")
    qs = urllib.parse.urlencode({"timeMin": tmin, "timeMax": tmax, "singleEvents": "true",
                                 "orderBy": "startTime", "maxResults": "50"})
    data = http_get_json(f"https://www.googleapis.com/calendar/v3/calendars/{cid}/events?{qs}",
                         headers={"Authorization": "Bearer " + token})
    phases = []
    for ev in data.get("items", []):
        m = re.match(r"^moonphase\+(\d+)$", ev.get("id", ""))
        if not m:
            continue
        phases.append({
            "at": datetime.fromtimestamp(int(m.group(1)) / 1000, TZ),
            "name": _moon_label(ev.get("summary") or ""),
        })
    if not phases:
        raise RuntimeError("no moon phase events")
    phases.sort(key=lambda p: p["at"])
    past = [p for p in phases if p["at"] <= now]
    future = [p for p in phases if p["at"] > now]
    if not past or not future:
        raise RuntimeError("moon phase window too narrow")
    last, nxt = past[-1], future[0]
    if last["at"].date() == now.date():
        phase = last["name"]
    else:
        phase = MOON_NEXT_NAME.get(last["name"], last["name"])
    return {
        "phase": phase,
        "last": {"name": last["name"], "at": last["at"].isoformat(timespec="minutes")},
        "next": {"name": nxt["name"], "at": nxt["at"].isoformat(timespec="minutes")},
    }


def _grocery_provider():
    """The active provider, or None when groceries are disabled.

    Honors a test-patched GROCERY_LIST: if it is falsy, groceries are disabled
    even if a provider was resolved at import; if a reminders provider was
    resolved at import but GROCERY_LIST/GROCERY_TAG/REMINDCTL were patched,
    build a reminders provider from the patched values so existing tests keep
    working.
    """
    if GROCERIES is None or not GROCERIES_CONFIGURED:
        return None
    if isinstance(GROCERIES, reminders_provider.RemindersProvider):
        if not GROCERY_LIST:
            return None
        return reminders_provider.RemindersProvider(GROCERY_LIST, GROCERY_TAG, REMINDCTL)
    return GROCERIES


def fetch_groceries():
    provider = _grocery_provider()
    if provider is None:
        raise RuntimeError("groceries not configured")
    return provider.list_items()


def add_grocery(item):
    provider = _grocery_provider()
    if provider is None:
        raise RuntimeError("groceries not configured")
    # The provider cleans/validates the item (ValueError -> 400) before calling out.
    return provider.add_item(item)


def _groceries_enabled():
    """Groceries are enabled only when a provider resolved and the config is complete.

    A test-patched falsy GROCERY_LIST disables reminders mode as before.
    """
    if not (GROCERIES_CONFIGURED and GROCERIES is not None):
        return False
    if isinstance(GROCERIES, reminders_provider.RemindersProvider) and not GROCERY_LIST:
        return False
    return True


def build_board(month_str):
    now = datetime.now(TZ)
    if not month_str:
        month_str = now.strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month_str):
        raise ValueError("month must be YYYY-MM")

    errors = []
    if not CALENDARS:
        events = []
    else:
        events = cache_get(("events", month_str), CAL_TTL)
        if events is None:
            try:
                events, cal_errors = fetch_calendar_events(month_str)
                errors.extend(cal_errors)
                if not cal_errors:
                    cache_put(("events", month_str), events, CAL_TTL)
            except Exception as exc:
                errors.append(f"calendars: {exc}")
                events = []

    if LAT is None or LON is None:
        weather = None
    else:
        weather = cache_get("weather", WEATHER_TTL)
        if weather is None:
            try:
                weather = fetch_weather()
                cache_put("weather", weather, WEATHER_TTL)
            except Exception as exc:
                errors.append(f"weather: {exc}")
                weather = None

    if not MOON_CAL:
        moon = None
    else:
        moon = cache_get("moon", MOON_TTL)
        if moon is None:
            try:
                moon = fetch_moon()
                cache_put("moon", moon, MOON_TTL)
            except Exception as exc:
                errors.append(f"moon: {exc}")
                moon = None

    if not _groceries_enabled():
        groceries = None
    else:
        groceries = cache_get("groceries", GROCERY_TTL)
        if groceries is None:
            try:
                groceries = fetch_groceries()
                cache_put("groceries", groceries, GROCERY_TTL)
            except Exception as exc:
                errors.append(f"groceries: {exc}")
                groceries = None

    return {
        "generatedAt": now.isoformat(timespec="seconds"),
        "version": _html_version(),
        "month": month_str,
        "monthStart": month_str + "-01",
        "weather": weather,
        "moon": moon,
        "calendars": [
            {"id": c.get("id", ""), "name": c.get("name") or c.get("id") or "Calendar",
             "color": c.get("color") or "#888888"}
            for c in CALENDARS
        ],
        "events": events,
        "groceries": groceries,
        "errors": errors,
        "decor": {
            "birthdayCalendars": list(DECOR.get("birthdayCalendars") or []),
            "holidayCalendars": list(DECOR.get("holidayCalendars") or []),
        },
        "features": {"groceries": _groceries_enabled()},
    }


# ---------------------------------------------------------------- HTTP handler

class Handler(BaseHTTPRequestHandler):
    server_version = "kitchen-board/1.0"

    def log_message(self, format, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), format % args))

    # --- helpers
    def _send(self, code, body, ctype="application/json", extra_headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _authed(self):
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k == COOKIE_NAME and AUTH_VALUE and hmac.compare_digest(v.strip(), AUTH_VALUE):
                    return True
        return False

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 4096:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode())
        except Exception:
            return {}

    # --- routes
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        path, qs = url.path, urllib.parse.parse_qs(url.query)

        if path in ("/", "/index.html"):
            if STATIC_HTML.exists():
                try:
                    body = render_page()
                except OSError as exc:
                    return self._send(503, f"board page unavailable: {exc}", "text/plain; charset=utf-8")
                return self._send(200, body, "text/html; charset=utf-8")
            return self._send(503, "board page missing", "text/plain; charset=utf-8")
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if path == "/api/health":
            return self._send(200, {"ok": True})
        if path == "/api/board":
            if not self._authed():
                return self._send(401, {"error": "pin required"})
            try:
                payload = build_board((qs.get("month") or [""])[0])
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            except Exception as exc:
                return self._send(500, {"error": str(exc)[:200]})
            return self._send(200, payload)
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        path = url.path

        if path == "/api/login":
            body = self._body()
            pin = str(body.get("pin", "")).strip()
            if PIN and hmac.compare_digest(pin, PIN):
                cookie = f"{COOKIE_NAME}={AUTH_VALUE}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
                return self._send(200, {"ok": True}, extra_headers={"Set-Cookie": cookie})
            time.sleep(0.35)
            return self._send(401, {"ok": False, "error": "wrong pin"})

        if path == "/api/groceries":
            if not self._authed():
                return self._send(401, {"ok": False, "error": "pin required"})
            if not _groceries_enabled():
                return self._send(400, {"ok": False, "error": "groceries not configured"})
            body = self._body()
            item = str(body.get("item", ""))
            try:
                add_grocery(item)
            except ValueError as exc:
                return self._send(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                return self._send(500, {"ok": False, "error": str(exc)[:200]})
            try:
                groceries = fetch_groceries()
                cache_put("groceries", groceries, GROCERY_TTL)
            except Exception:
                groceries = None
            return self._send(200, {"ok": True, "groceries": groceries})

        return self._send(404, {"error": "not found"})


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):
        # Skip HTTPServer.server_bind's socket.getfqdn(): the reverse lookup
        # over mDNS stalls for tens of seconds on this Mac.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


def main():
    if not PIN:
        sys.exit(
            "pin is not set: copy config.example.json to config.json next to server.py "
            f"(config path: {CONFIG_PATH}) and set \"pin\""
        )
    srv = BoardServer((HOST, PORT), Handler)
    print(f"board listening on http://{HOST}:{PORT} (tz {TZ})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
