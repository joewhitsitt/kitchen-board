#!/usr/bin/env python3
"""Tests for kitchen-board server (run: python3 -m unittest discover -s tests -v)."""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

REPO_DIR = Path(__file__).resolve().parent.parent
TEST_CONFIG = Path(__file__).resolve().parent / "config.test.json"
os.environ["BOARD_CONFIG"] = str(TEST_CONFIG)
sys.path.insert(0, str(REPO_DIR))
import server  # noqa: E402
import providers  # noqa: E402

BRAND_TOKEN = "{{" + "BOARD_NAME" + "}}"


def _clear_caches():
    with server._cache_lock:
        server._cache.clear()
    with server._token_lock:
        server._token["value"] = None
        server._token["expires"] = 0.0


class TestWindowAndParse(unittest.TestCase):
    def test_month_window_starts_on_sunday(self):
        start, end = server.month_window("2026-12")
        # 2026-12-01 is a Tuesday, so the grid starts Sunday 2026-11-29.
        self.assertEqual((start.isoformat()[:10], start.weekday()), ("2026-11-29", 6))
        self.assertEqual((end.isoformat()[:10], (end - start).days), ("2027-01-10", 42))

    def test_month_window_sunday_first(self):
        start, _ = server.month_window("2026-01")  # 2026-01-01 is a Thursday
        self.assertEqual(start.isoformat()[:10], "2025-12-28")

    def test_timed_event_utc_becomes_chicago(self):
        ev = {
            "id": "e1",
            "summary": "Church",
            "start": {"dateTime": "2026-12-27T15:30:00Z"},
            "end": {"dateTime": "2026-12-27T16:30:00Z"},
        }
        out = server.parse_event(ev, server.CALENDARS[0])
        self.assertFalse(out["allDay"])
        self.assertEqual(out["start"], "2026-12-27T09:30:00-06:00")
        self.assertEqual(out["end"], "2026-12-27T10:30:00-06:00")
        self.assertEqual(out["date"], "2026-12-27")

    def test_all_day_event_keeps_date(self):
        ev = {"id": "e2", "summary": "Christmas Day",
              "start": {"date": "2026-12-25"}, "end": {"date": "2026-12-26"}}
        out = server.parse_event(ev, server.CALENDARS[1])
        self.assertTrue(out["allDay"])
        self.assertEqual(out["start"], "2026-12-25")
        self.assertEqual(out["date"], "2026-12-25")

    def test_moon_calendar_not_in_grid_list(self):
        ids = [c["id"] for c in server.CALENDARS]
        self.assertNotIn(server.MOON_CAL, ids)
        self.assertNotIn("Moon", [c["name"] for c in server.CALENDARS])

    def test_wmo_label_known_and_fallback(self):
        self.assertEqual(server.WMO_LABELS[71], "Light snow")
        self.assertEqual(server.WMO_LABELS.get(1234, "Weather"), "Weather")


class TestConfig(unittest.TestCase):
    def test_missing_file_returns_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = server.load_config(Path(td) / "does-not-exist.json")
        self.assertEqual(cfg["name"], "Family Hub")
        self.assertEqual(cfg["timezone"], "America/Chicago")
        self.assertIsNone(cfg["latitude"])
        self.assertIsNone(cfg["longitude"])
        self.assertEqual(cfg["pin"], "")
        self.assertEqual(cfg["host"], "127.0.0.1")
        self.assertEqual(cfg["port"], 8787)
        self.assertEqual(cfg["calendars"], [])
        self.assertIsNone(cfg["moonCalendar"])
        self.assertEqual(cfg["decoration"]["birthdayCalendars"], [])
        self.assertEqual(cfg["decoration"]["holidayCalendars"], [])
        self.assertEqual(cfg["groceries"]["list"], None)
        self.assertEqual(cfg["groceries"]["tag"], "#via-kitchen")
        self.assertEqual(cfg["groceries"]["remindctl"], "")
        self.assertEqual(cfg["groceries"]["provider"], "")
        self.assertEqual(cfg["groceries"]["projectId"], "")
        self.assertEqual(cfg["groceries"]["apiToken"], "")
        self.assertEqual(cfg["groceries"]["apiBase"], "https://api.todoist.com/api/v1")
        home = str(Path.home())
        self.assertEqual(
            cfg["google"]["clientSecretFile"],
            str(Path("~/.config/kitchen-board/client_secret.json").expanduser()),
        )
        self.assertEqual(
            cfg["google"]["tokenFile"],
            str(Path("~/.config/kitchen-board/google-tokens.json").expanduser()),
        )
        self.assertTrue(cfg["google"]["clientSecretFile"].startswith(home))

    def test_partial_merge_nested_dicts_and_list_replace_and_tilde(self):
        partial = {
            "name": "Another House",
            "calendars": [{"id": "c1", "name": "Home", "color": "#111111"}],
            "decoration": {"birthdayCalendars": ["c1"]},
            "groceries": {"list": "Shopping", "remindctl": "/opt/bin/remindctl"},
            "google": {"tokenFile": "~/custom/tokens.json"},
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text(json.dumps(partial), encoding="utf-8")
            cfg = server.load_config(p)
        # top-level override, untouched keys keep defaults
        self.assertEqual(cfg["name"], "Another House")
        self.assertEqual(cfg["timezone"], "America/Chicago")
        self.assertEqual(cfg["port"], 8787)
        self.assertEqual(cfg["pin"], "")
        self.assertIsNone(cfg["moonCalendar"])
        self.assertEqual(cfg["calendars"], partial["calendars"])  # lists replace
        # nested dict merged, not replaced
        self.assertEqual(cfg["decoration"]["birthdayCalendars"], ["c1"])
        self.assertEqual(cfg["decoration"]["holidayCalendars"], [])
        self.assertEqual(cfg["groceries"]["list"], "Shopping")
        self.assertEqual(cfg["groceries"]["tag"], "#via-kitchen")
        self.assertEqual(cfg["groceries"]["remindctl"], "/opt/bin/remindctl")
        # provider auto-resolves to reminders (backward compatible)
        self.assertEqual(providers.resolve_name(cfg["groceries"]), "reminders")
        # ~ expansion on google paths
        self.assertEqual(cfg["google"]["tokenFile"], str(Path("~/custom/tokens.json").expanduser()))
        self.assertTrue(cfg["google"]["tokenFile"].startswith(str(Path.home())))
        self.assertEqual(
            cfg["google"]["clientSecretFile"],
            str(Path("~/.config/kitchen-board/client_secret.json").expanduser()),
        )

    def test_invalid_json_raises_value_error_naming_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad-config.json"
            p.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                server.load_config(p)
            self.assertIn(str(p.resolve()), str(cm.exception))

    def test_env_config_path_is_used_by_default(self):
        self.assertEqual(server.config_path(), TEST_CONFIG.resolve())
        self.assertEqual(server.CFG["name"], "Test Hub")
        self.assertEqual(server.PIN, "4321")
        self.assertEqual(len(server.CALENDARS), 2)

    def test_render_page_substitutes_brand_token(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "index.html"
            p.write_text(f"<html><title>{BRAND_TOKEN}</title><h1>{BRAND_TOKEN}</h1></html>", encoding="utf-8")
            with mock.patch.object(server, "STATIC_HTML", p), \
                    mock.patch.object(server, "BOARD_NAME", "Test Hub"):
                body = server.render_page()
        self.assertEqual(body.decode("utf-8"), "<html><title>Test Hub</title><h1>Test Hub</h1></html>")
        self.assertNotIn(BRAND_TOKEN.encode(), body)

    def test_render_page_escapes_html_in_name(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "index.html"
            p.write_text(f"<p>{BRAND_TOKEN}</p>", encoding="utf-8")
            with mock.patch.object(server, "STATIC_HTML", p), \
                    mock.patch.object(server, "BOARD_NAME", '<b>Joe & "Co"</b>'):
                body = server.render_page()
        self.assertEqual(body.decode("utf-8"), "<p>&lt;b&gt;Joe &amp; &quot;Co&quot;&lt;/b&gt;</p>")


class TestGoogleAuth(unittest.TestCase):
    def setUp(self):
        _clear_caches()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.cred = self.dir / "client_secret.json"
        self.tok = self.dir / "tokens.json"

    def _run_token(self, cred_obj, tok_obj):
        self.cred.write_text(json.dumps(cred_obj), encoding="utf-8")
        self.tok.write_text(json.dumps(tok_obj), encoding="utf-8")
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["body"] = urllib.parse.parse_qs(req.data.decode())
            return io.BytesIO(json.dumps({"access_token": "tok-123", "expires_in": 3600}).encode())

        with mock.patch.object(server, "GOOGLE_CREDENTIALS", self.cred), \
                mock.patch.object(server, "GOOGLE_TOKENS", self.tok), \
                mock.patch.object(server.urllib.request, "urlopen", side_effect=fake_urlopen):
            value = server.google_access_token()
        return value, seen

    def test_token_flat_shape_and_installed_client(self):
        value, seen = self._run_token(
            {"installed": {"client_id": "cid", "client_secret": "csec"}},
            {"refresh_token": "flat-refresh"},
        )
        self.assertEqual(value, "tok-123")
        self.assertEqual(seen["body"]["refresh_token"], ["flat-refresh"])
        self.assertEqual(seen["body"]["client_id"], ["cid"])
        self.assertEqual(seen["body"]["client_secret"], ["csec"])
        self.assertEqual(seen["body"]["grant_type"], ["refresh_token"])

    def test_token_default_shape_and_web_client(self):
        value, seen = self._run_token(
            {"web": {"client_id": "wid", "client_secret": "wsec"}},
            {"default": {"refresh_token": "nested-refresh"}},
        )
        self.assertEqual(value, "tok-123")
        self.assertEqual(seen["body"]["refresh_token"], ["nested-refresh"])
        self.assertEqual(seen["body"]["client_id"], ["wid"])

    def test_token_flat_client_and_nested_tokens(self):
        value, seen = self._run_token(
            {"client_id": "fid", "client_secret": "fsec"},
            {"default": {"refresh_token": "nested-refresh"}},
        )
        self.assertEqual(value, "tok-123")
        self.assertEqual(seen["body"]["client_id"], ["fid"])
        self.assertEqual(seen["body"]["refresh_token"], ["nested-refresh"])

    def test_missing_client_secret_names_file(self):
        missing = self.dir / "nope-client.json"
        with mock.patch.object(server, "GOOGLE_CREDENTIALS", missing), \
                mock.patch.object(server, "GOOGLE_TOKENS", self.tok):
            with self.assertRaises(FileNotFoundError) as cm:
                server.google_access_token()
        self.assertEqual(str(cm.exception), f"google client secret file not found: {missing}")

    def test_missing_token_names_file(self):
        missing = self.dir / "nope-tokens.json"
        self.cred.write_text(json.dumps({"installed": {"client_id": "c", "client_secret": "s"}}), encoding="utf-8")
        with mock.patch.object(server, "GOOGLE_CREDENTIALS", self.cred), \
                mock.patch.object(server, "GOOGLE_TOKENS", missing):
            with self.assertRaises(FileNotFoundError) as cm:
                server.google_access_token()
        self.assertEqual(str(cm.exception),
                         f"google token file not found: {missing} (run scripts/google_auth.py)")


class TestBoardPayload(unittest.TestCase):
    def setUp(self):
        _clear_caches()
        self.addCleanup(_clear_caches)

    def _build(self, month="2026-12"):
        return server.build_board(month)

    def test_payload_has_decor_and_features(self):
        with mock.patch.object(server, "fetch_calendar_events", return_value=([], [])), \
                mock.patch.object(server, "fetch_weather", return_value={"tempF": 50.0, "days": []}), \
                mock.patch.object(server, "fetch_moon", return_value=None), \
                mock.patch.object(server, "fetch_groceries", return_value=[{"id": "1", "title": "milk"}]):
            board = self._build()
        for key in ("generatedAt", "version", "month", "monthStart", "weather", "moon",
                    "calendars", "events", "groceries", "errors", "decor", "features"):
            self.assertIn(key, board)
        self.assertEqual(board["decor"]["birthdayCalendars"], server.DECOR["birthdayCalendars"])
        self.assertEqual(board["decor"]["holidayCalendars"], server.DECOR["holidayCalendars"])
        self.assertIsInstance(board["decor"]["birthdayCalendars"], list)
        self.assertIsInstance(board["decor"]["holidayCalendars"], list)
        self.assertEqual(board["features"], {"groceries": True})
        self.assertEqual(board["groceries"], [{"id": "1", "title": "milk"}])

    def test_groceries_disabled_returns_null_with_no_error(self):
        with mock.patch.object(server, "GROCERY_LIST", ""), \
                mock.patch.object(server, "fetch_calendar_events", return_value=([], [])), \
                mock.patch.object(server, "fetch_weather", return_value={"tempF": 50.0, "days": []}), \
                mock.patch.object(server, "fetch_moon", return_value=None), \
                mock.patch.object(server, "fetch_groceries", side_effect=AssertionError("must not fetch")):
            board = self._build()
        self.assertIsNone(board["groceries"])
        self.assertFalse(board["features"]["groceries"])
        self.assertFalse(any("groceries" in e for e in board["errors"]))

    def test_moon_skipped_when_no_moon_calendar(self):
        with mock.patch.object(server, "MOON_CAL", ""), \
                mock.patch.object(server, "fetch_calendar_events", return_value=([], [])), \
                mock.patch.object(server, "fetch_weather", return_value={"tempF": 50.0, "days": []}), \
                mock.patch.object(server, "fetch_moon", side_effect=AssertionError("must not fetch")), \
                mock.patch.object(server, "fetch_groceries", return_value=[]):
            board = self._build()
        self.assertIsNone(board["moon"])
        self.assertFalse(any("moon" in e for e in board["errors"]))

    def test_empty_calendars_skips_token_call_and_has_no_error(self):
        with mock.patch.object(server, "CALENDARS", []), \
                mock.patch.object(server, "google_access_token", side_effect=AssertionError("no token")), \
                mock.patch.object(server, "fetch_weather", return_value={"tempF": 50.0, "days": []}), \
                mock.patch.object(server, "fetch_moon", return_value=None), \
                mock.patch.object(server, "fetch_groceries", return_value=[]):
            board = self._build()
        self.assertEqual(board["events"], [])
        self.assertEqual(board["calendars"], [])
        self.assertEqual(board["errors"], [])

    def test_weather_skipped_when_coordinates_missing(self):
        with mock.patch.object(server, "LAT", None), \
                mock.patch.object(server, "fetch_calendar_events", return_value=([], [])), \
                mock.patch.object(server, "fetch_weather", side_effect=AssertionError("must not fetch")), \
                mock.patch.object(server, "fetch_moon", return_value=None), \
                mock.patch.object(server, "fetch_groceries", return_value=[]):
            board = self._build()
        self.assertIsNone(board["weather"])
        self.assertEqual(board["errors"], [])

    def test_add_grocery_uses_configured_list_and_tag(self):
        proc = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(server, "GROCERY_LIST", "Test Groceries"), \
                mock.patch.object(server, "GROCERY_TAG", "#via-kitchen"), \
                mock.patch.object(server.subprocess, "run", return_value=proc) as run:
            item = server.add_grocery("oat milk")
        self.assertEqual(item, "oat milk")
        argv = run.call_args[0][0]
        self.assertEqual(argv[0], server.REMINDCTL)
        self.assertEqual(argv[1:3], ["add", "--title"])
        self.assertIn("--list", argv)
        self.assertEqual(argv[argv.index("--list") + 1], "Test Groceries")
        self.assertEqual(argv[argv.index("--notes") + 1], "#via-kitchen")

    def test_config_test_resolves_to_reminders_provider(self):
        self.assertEqual(server.GROCERY_PROVIDER, "reminders")
        self.assertTrue(server.GROCERIES_CONFIGURED)
        self.assertIsInstance(server.GROCERIES, providers.reminders.RemindersProvider)
        self.assertEqual(server.GROCERY_LIST, "Test Groceries")

    def test_fetch_groceries_delegates_to_provider(self):
        provider = mock.Mock()
        provider.list_items.return_value = [{"id": "1", "title": "milk"}]
        with mock.patch.object(server, "GROCERIES", provider):
            got = server.fetch_groceries()
        self.assertEqual(got, [{"id": "1", "title": "milk"}])
        provider.list_items.assert_called_once_with()

    def test_add_grocery_delegates_to_non_reminders_provider(self):
        provider = mock.Mock()
        provider.add_item.return_value = "milk"
        with mock.patch.object(server, "GROCERIES", provider):
            self.assertEqual(server.add_grocery("  milk  "), "milk")
        provider.add_item.assert_called_once_with("  milk  ")

    def test_fetch_and_add_groceries_disabled_raise(self):
        with mock.patch.object(server, "GROCERY_LIST", ""):
            with self.assertRaises(RuntimeError) as cm:
                server.fetch_groceries()
            self.assertEqual(str(cm.exception), "groceries not configured")
            with self.assertRaises(RuntimeError):
                server.add_grocery("milk")

    def test_groceries_disabled_when_provider_none(self):
        with mock.patch.object(server, "GROCERIES", None), \
                mock.patch.object(server, "fetch_calendar_events", return_value=([], [])), \
                mock.patch.object(server, "fetch_weather", return_value={"tempF": 50.0, "days": []}), \
                mock.patch.object(server, "fetch_moon", return_value=None), \
                mock.patch.object(server, "fetch_groceries", side_effect=AssertionError("must not fetch")):
            board = server.build_board("2026-12")
        self.assertIsNone(board["groceries"])
        self.assertFalse(board["features"]["groceries"])


class TestIcsCalendars(unittest.TestCase):
    ICS_FAMILY = "\n".join([
        "BEGIN:VCALENDAR",
        "BEGIN:VEVENT",
        "UID:family-dinner",
        "SUMMARY:Family dinner",
        "DTSTART;VALUE=DATE:20261225",
        "DTEND;VALUE=DATE:20261226",
        "END:VEVENT",
        "END:VCALENDAR",
    ])

    def setUp(self):
        _clear_caches()
        self.addCleanup(_clear_caches)

    def test_ics_only_config_never_calls_google_token(self):
        cals = [{"id": "family", "name": "Family", "color": "#5FCB9E",
                 "ics": "https://calendar.example/secret/family.ics"}]
        with mock.patch.object(server, "CALENDARS", cals), \
                mock.patch.object(server, "google_access_token",
                                  side_effect=AssertionError("no token call")), \
                mock.patch.object(server.ics, "fetch_ics", return_value=self.ICS_FAMILY) as fetch:
            events, errors = server.fetch_calendar_events("2026-12")
        self.assertEqual(errors, [])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["calendarId"], "family")
        self.assertEqual(events[0]["title"], "Family dinner")
        fetch.assert_called_once_with("https://calendar.example/secret/family.ics")

    def test_mixed_config_merges_google_and_ics_events(self):
        cals = [
            {"id": "google-cal@example.com", "name": "Google", "color": "#4D9DE0"},
            {"id": "holidays", "name": "Holidays", "color": "#F5A623",
             "ics": "https://calendar.example/secret/holidays.ics"},
        ]
        google_data = {"items": [{
            "id": "g1", "summary": "Google event",
            "start": {"dateTime": "2026-12-27T15:30:00Z"},
            "end": {"dateTime": "2026-12-27T16:30:00Z"},
        }]}
        with mock.patch.object(server, "CALENDARS", cals), \
                mock.patch.object(server, "google_access_token", return_value="tok"), \
                mock.patch.object(server, "http_get_json", return_value=google_data) as get_json, \
                mock.patch.object(server.ics, "fetch_ics", return_value=self.ICS_FAMILY):
            events, errors = server.fetch_calendar_events("2026-12")
        self.assertEqual(errors, [])
        by_id = {e["calendarId"]: e for e in events}
        self.assertEqual(set(by_id), {"google-cal@example.com", "holidays"})
        self.assertEqual(by_id["holidays"]["title"], "Family dinner")
        self.assertTrue(by_id["google-cal@example.com"]["allDay"] is False)
        self.assertIn("Bearer tok", get_json.call_args[1]["headers"]["Authorization"])

    def test_ics_failure_lands_in_errors_and_others_still_return_events(self):
        cals = [
            {"id": "broken", "name": "Broken feed", "color": "#111111",
             "ics": "https://calendar.example/secret/broken.ics"},
            {"id": "family", "name": "Family", "color": "#5FCB9E",
             "ics": "https://calendar.example/secret/family.ics"},
        ]

        def fake_fetch(url, timeout=20):
            if "broken" in url:
                raise RuntimeError("ICS feed calendar.example returned HTTP 404")
            return self.ICS_FAMILY

        with mock.patch.object(server, "CALENDARS", cals), \
                mock.patch.object(server, "google_access_token",
                                  side_effect=AssertionError("no token call")), \
                mock.patch.object(server.ics, "fetch_ics", side_effect=fake_fetch):
            events, errors = server.fetch_calendar_events("2026-12")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["calendarId"], "family")
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("Broken feed: "))
        self.assertIn("404", errors[0])

    def test_malformed_calendar_entry_errors_per_calendar(self):
        cals = [
            {"name": "No id or ics", "color": "#111111"},
            {"id": "family", "name": "Family", "color": "#5FCB9E",
             "ics": "https://calendar.example/secret/family.ics"},
        ]
        with mock.patch.object(server, "CALENDARS", cals), \
                mock.patch.object(server, "google_access_token", return_value="tok"), \
                mock.patch.object(server.ics, "fetch_ics", return_value=self.ICS_FAMILY):
            events, errors = server.fetch_calendar_events("2026-12")
        self.assertEqual(len(events), 1)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("No id or ics: "))

    def test_ics_only_board_skips_token_and_builds_events(self):
        cals = [{"id": "family", "name": "Family", "color": "#5FCB9E",
                 "ics": "https://calendar.example/secret/family.ics"}]
        with mock.patch.object(server, "CALENDARS", cals), \
                mock.patch.object(server, "MOON_CAL", None), \
                mock.patch.object(server, "google_access_token",
                                  side_effect=AssertionError("no token call")), \
                mock.patch.object(server.ics, "fetch_ics", return_value=self.ICS_FAMILY), \
                mock.patch.object(server, "fetch_weather", return_value={"tempF": 50.0, "days": []}), \
                mock.patch.object(server, "fetch_moon", return_value=None), \
                mock.patch.object(server, "fetch_groceries", return_value=[]):
            board = server.build_board("2026-12")
        self.assertEqual(board["errors"], [])
        self.assertEqual([e["title"] for e in board["events"]], ["Family dinner"])
        self.assertEqual(board["calendars"][0]["id"], "family")


class TestLiveServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.BoardServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        _clear_caches()

    def req(self, path, data=None, cookie=None, method=None):
        body = json.dumps(data).encode() if data is not None else None
        r = urllib.request.Request(self.base + path, data=body, method=method or ("POST" if body else "GET"))
        if body is not None:
            r.add_header("Content-Type", "application/json")
        if cookie:
            r.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def login(self):
        code, _, headers = self.req("/api/login", {"pin": server.PIN})
        self.assertEqual(code, 200)
        return headers.get("Set-Cookie", "").split(";", 1)[0]

    def test_health(self):
        code, body, _ = self.req("/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ok": True})

    def test_board_requires_pin(self):
        code, _, _ = self.req("/api/board")
        self.assertEqual(code, 401)

    def test_groceries_post_requires_pin(self):
        code, _, _ = self.req("/api/groceries", {"item": "milk"})
        self.assertEqual(code, 401)

    def test_login_wrong_then_right_and_board_shape(self):
        code, _, _ = self.req("/api/login", {"pin": "0000"})
        self.assertEqual(code, 401)
        cookie = self.login()
        self.assertIn("board_auth=", cookie + ";")

        with mock.patch.object(server, "fetch_calendar_events", return_value=([], [])), \
                mock.patch.object(server, "fetch_weather", return_value={"tempF": 50.0, "days": []}), \
                mock.patch.object(server, "fetch_moon", return_value=None), \
                mock.patch.object(server, "fetch_groceries", return_value=[]):
            code, body, _ = self.req("/api/board", cookie=cookie)
        self.assertEqual(code, 200)
        board = json.loads(body)
        for key in ("generatedAt", "month", "calendars", "events", "groceries", "errors",
                    "decor", "features"):
            self.assertIn(key, board)
        self.assertEqual(len(board["calendars"]), len(server.CALENDARS))
        self.assertIsInstance(board["events"], list)
        for ev in board["events"]:
            for key in ("id", "calendarId", "title", "start", "end", "allDay", "date"):
                self.assertIn(key, ev)
            # timed events carry a -06:00/-05:00 offset, all-day are plain dates
            if ev["allDay"]:
                self.assertRegex(ev["date"], r"^\d{4}-\d{2}-\d{2}$")
            else:
                self.assertRegex(ev["start"], r"T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")
                self.assertEqual(ev["date"], ev["start"][:10])
        if not board["errors"]:
            self.assertIsNotNone(board["weather"])
            self.assertIn("tempF", board["weather"])

    def test_bad_month_rejected(self):
        cookie = self.login()
        code, _, _ = self.req("/api/board?month=2026-13", cookie=cookie)
        self.assertEqual(code, 400)

    def test_groceries_disabled_post_returns_400(self):
        cookie = self.login()
        with mock.patch.object(server, "GROCERY_LIST", ""):
            code, body, _ = self.req("/api/groceries", {"item": "milk"}, cookie=cookie)
        self.assertEqual(code, 400)
        self.assertEqual(json.loads(body), {"ok": False, "error": "groceries not configured"})

    def test_groceries_post_adds_refetches_and_caches(self):
        cookie = self.login()
        provider = mock.Mock()
        provider.add_item.return_value = "milk"
        provider.list_items.return_value = [{"id": "1", "title": "milk"}]
        with mock.patch.object(server, "GROCERIES", provider):
            code, body, _ = self.req("/api/groceries", {"item": "  milk  "}, cookie=cookie)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ok": True, "groceries": [{"id": "1", "title": "milk"}]})
        provider.add_item.assert_called_once_with("  milk  ")
        provider.list_items.assert_called_once_with()

    def test_groceries_post_invalid_item_returns_400(self):
        cookie = self.login()
        provider = mock.Mock()
        provider.add_item.side_effect = ValueError("item must be 1-120 characters")
        with mock.patch.object(server, "GROCERIES", provider):
            code, body, _ = self.req("/api/groceries", {"item": ""}, cookie=cookie)
        self.assertEqual(code, 400)
        self.assertEqual(json.loads(body), {"ok": False, "error": "item must be 1-120 characters"})

    def test_groceries_post_provider_failure_returns_500_with_short_error(self):
        cookie = self.login()
        provider = mock.Mock()
        provider.add_item.side_effect = RuntimeError("todoist POST /tasks failed with HTTP 500: boom")
        with mock.patch.object(server, "GROCERIES", provider):
            code, body, _ = self.req("/api/groceries", {"item": "milk"}, cookie=cookie)
        self.assertEqual(code, 500)
        self.assertFalse(json.loads(body)["ok"])
        self.assertIn("HTTP 500", json.loads(body)["error"])

    def test_page_served(self):
        code, body, _ = self.req("/")
        self.assertEqual(code, 200)
        self.assertIn(b"<html", body.lower())
        self.assertNotIn(BRAND_TOKEN.encode(), body)


if __name__ == "__main__":
    unittest.main()
