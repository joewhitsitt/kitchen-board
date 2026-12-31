#!/usr/bin/env python3
"""Tests for scripts/google_auth.py and scripts/list_calendars.py (stdlib only, no network)."""

import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
AUTH_SCRIPT = REPO_ROOT / "scripts" / "google_auth.py"
LIST_SCRIPT = REPO_ROOT / "scripts" / "list_calendars.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ga = load_module("google_auth_script", AUTH_SCRIPT)
lc = load_module("list_calendars_script", LIST_SCRIPT)


class FakeResponse:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestBuildAuthUrl(unittest.TestCase):
    def test_contains_required_params(self):
        url = ga.build_auth_url("cid.apps.googleusercontent.com", "http://127.0.0.1:1234/", "state123")
        self.assertTrue(url.startswith("https://accounts.google.com/o/oauth2/v2/auth?"))
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(q["client_id"], ["cid.apps.googleusercontent.com"])
        self.assertEqual(q["redirect_uri"], ["http://127.0.0.1:1234/"])
        self.assertEqual(q["state"], ["state123"])
        self.assertEqual(q["scope"], ["https://www.googleapis.com/auth/calendar.readonly"])
        self.assertEqual(q["access_type"], ["offline"])
        self.assertEqual(q["prompt"], ["consent"])
        self.assertEqual(q["response_type"], ["code"])


class TestReadClientSecret(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        p = self.dir / "secret.json"
        p.write_text(json.dumps(data))
        return p

    def test_installed_shape(self):
        p = self.write({"installed": {"client_id": "a", "client_secret": "b",
                                      "token_uri": "https://example.test/token"}})
        creds = ga.read_client_secret(p)
        self.assertEqual(creds["client_id"], "a")
        self.assertEqual(creds["client_secret"], "b")
        self.assertEqual(creds["token_uri"], "https://example.test/token")
        self.assertEqual(creds["type"], "installed")

    def test_web_shape_warns(self):
        p = self.write({"web": {"client_id": "w", "client_secret": "x"}})
        with mock.patch("sys.stderr") as err:
            creds = ga.read_client_secret(p)
        self.assertEqual((creds["client_id"], creds["client_secret"]), ("w", "x"))
        self.assertEqual(creds["token_uri"], ga.TOKEN_URL)
        written = "".join(call.args[0] for call in err.write.call_args_list)
        self.assertIn("Desktop app", written)

    def test_flat_shape(self):
        p = self.write({"client_id": "f", "client_secret": "g"})
        creds = ga.read_client_secret(p)
        self.assertEqual((creds["client_id"], creds["client_secret"]), ("f", "g"))

    def test_missing_file_errors(self):
        with self.assertRaises(ValueError):
            ga.read_client_secret(self.dir / "nope.json")

    def test_bad_json_errors(self):
        p = self.dir / "bad.json"
        p.write_text("{not json")
        with self.assertRaises(ValueError):
            ga.read_client_secret(p)

    def test_unknown_shape_errors(self):
        p = self.write({"foo": "bar"})
        with self.assertRaises(ValueError):
            ga.read_client_secret(p)


class TestExchangeCode(unittest.TestCase):
    def test_parses_fake_token_response(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            seen["data"] = urllib.parse.parse_qs(req.data.decode())
            return FakeResponse({"access_token": "at", "refresh_token": "rt",
                                 "scope": ga.SCOPE, "expires_in": 3599})

        out = ga.exchange_code("cid", "csecret", "thecode", "http://127.0.0.1:99/",
                               opener=fake_urlopen)
        self.assertEqual(out["refresh_token"], "rt")
        self.assertEqual(seen["url"], ga.TOKEN_URL)
        self.assertEqual(seen["data"]["grant_type"], ["authorization_code"])
        self.assertEqual(seen["data"]["code"], ["thecode"])
        self.assertEqual(seen["data"]["client_id"], ["cid"])
        self.assertEqual(seen["data"]["redirect_uri"], ["http://127.0.0.1:99/"])

    def test_monkeypatched_urlopen(self):
        with mock.patch.object(ga.urllib.request, "urlopen",
                               return_value=FakeResponse({"refresh_token": "rt2"})) as m:
            out = ga.exchange_code("c", "s", "code", "http://127.0.0.1:1/")
        self.assertEqual(out["refresh_token"], "rt2")
        m.assert_called_once()


class TestWriteTokenFile(unittest.TestCase):
    def test_writes_json_mode_600_creates_parents(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "dir" / "google-tokens.json"
            ga.write_token_file(path, {"refresh_token": "rt", "scope": "sc"}, obtained="2026-12-31")
            data = json.loads(path.read_text())
            self.assertEqual(data, {"refresh_token": "rt", "scope": "sc", "obtained": "2026-12-31"})
            mode = stat.S_IMODE(path.stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_missing_refresh_token_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tokens.json"
            with self.assertRaises(ValueError):
                ga.write_token_file(path, {"scope": "sc"})
            self.assertFalse(path.exists())


class TestConfigDefaults(unittest.TestCase):
    def test_defaults_without_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "config.json"
            secret, token = ga.resolve_config_defaults(missing)
        self.assertEqual(secret, Path.home() / ".config/kitchen-board/client_secret.json")
        self.assertEqual(token, Path.home() / ".config/kitchen-board/google-tokens.json")

    def test_config_file_overrides_and_expands_tilde(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"google": {
                "clientSecretFile": "~/secrets/secret.json",
                "tokenFile": "/tmp/kitchen-tokens.json",
            }}))
            secret, token = ga.resolve_config_defaults(cfg)
        self.assertEqual(secret, Path.home() / "secrets" / "secret.json")
        self.assertEqual(token, Path("/tmp/kitchen-tokens.json"))

    def test_config_partial_falls_back_per_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"google": {"tokenFile": "/tmp/t.json"}}))
            secret, token = ga.resolve_config_defaults(cfg)
        self.assertEqual(secret, Path.home() / ".config/kitchen-board/client_secret.json")
        self.assertEqual(token, Path("/tmp/t.json"))


class TestListCalendarsHelpers(unittest.TestCase):
    def test_normalize_and_table(self):
        raw = [
            {"id": "family@group.calendar.google.com", "summary": "Family",
             "backgroundColor": "#5FCB9E", "primary": True, "accessRole": "owner"},
            {"id": "en.usa#holiday@group.v.calendar.google.com", "summary": "Holidays",
             "backgroundColor": "#4D9DE0"},
        ]
        cals = lc.normalize(raw)
        self.assertEqual(cals[0], {"id": "family@group.calendar.google.com", "name": "Family",
                                   "color": "#5FCB9E", "primary": True, "accessRole": "owner"})
        self.assertFalse(cals[1]["primary"])
        table = lc.format_table(cals)
        self.assertIn("Family", table)
        self.assertIn("PRIMARY", table)
        self.assertIn("holidays", table)

    def test_fetch_calendars_uses_bearer_token(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["auth"] = req.headers.get("Authorization") or req.get_header("Authorization")
            seen["url"] = req.full_url
            return FakeResponse({"items": [{"id": "x", "summary": "X"}]})

        items = lc.fetch_calendars("tok123", opener=fake_urlopen)
        self.assertEqual(items[0]["id"], "x")
        self.assertEqual(seen["auth"], "Bearer tok123")
        self.assertIn("showHidden=true", seen["url"])
        self.assertIn("maxResults=250", seen["url"])


if __name__ == "__main__":
    unittest.main()
