#!/usr/bin/env python3
"""Offline tests for the pluggable grocery providers (run: python3 -m unittest discover -s tests -v).

No external network: reminders is exercised with monkeypatched subprocess, and
the Todoist provider talks to a local ThreadingHTTPServer on 127.0.0.1:0.
"""

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_DIR = Path(__file__).resolve().parent.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

import providers  # noqa: E402
from providers import todoist  # noqa: E402
from providers.base import GroceryProvider, clean_item  # noqa: E402
from providers.reminders import RemindersProvider, resolve_remindctl  # noqa: E402


# ------------------------------------------------------------------ reminders

class TestRemindersProvider(unittest.TestCase):
    def _provider(self, **kw):
        kw.setdefault("list", "Test Groceries")
        kw.setdefault("tag", "#via-kitchen")
        kw.setdefault("remindctl", "/opt/bin/remindctl")
        return RemindersProvider(kw["list"], kw.get("tag"), kw.get("remindctl"))

    def test_list_items_parses_json_and_skips_completed(self):
        rows = [
            {"id": "r1", "title": "milk", "isCompleted": False},
            {"id": "r2", "title": "old", "isCompleted": True},
            {"id": "r3", "title": "eggs"},
        ]
        proc = mock.Mock(returncode=0, stdout=json.dumps(rows), stderr="")
        with mock.patch("providers.reminders.subprocess.run", return_value=proc) as run:
            items = self._provider().list_items()
        self.assertEqual(items, [{"id": "r1", "title": "milk"}, {"id": "r3", "title": "eggs"}])
        argv = run.call_args[0][0]
        self.assertEqual(argv, ["/opt/bin/remindctl", "list", "Test Groceries", "--json"])
        self.assertEqual(run.call_args[1].get("timeout"), 15)

    def test_empty_stdout_is_empty_list(self):
        proc = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch("providers.reminders.subprocess.run", return_value=proc):
            self.assertEqual(self._provider().list_items(), [])

    def test_list_nonzero_returncode_raises_with_stderr(self):
        proc = mock.Mock(returncode=1, stdout="", stderr="list not found: Test Groceries\n")
        with mock.patch("providers.reminders.subprocess.run", return_value=proc):
            with self.assertRaises(RuntimeError) as cm:
                self._provider().list_items()
        self.assertEqual(str(cm.exception), "list not found: Test Groceries")

    def test_add_item_builds_expected_argv_and_cleans(self):
        proc = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch("providers.reminders.subprocess.run", return_value=proc) as run:
            out = self._provider().add_item("  oat\n milk  ")
        self.assertEqual(out, "oat  milk")
        argv = run.call_args[0][0]
        self.assertEqual(argv, ["/opt/bin/remindctl", "add", "--title", "oat  milk",
                                "--list", "Test Groceries", "--notes", "#via-kitchen"])

    def test_add_item_nonzero_returncode_raises(self):
        proc = mock.Mock(returncode=2, stdout="", stderr="permission denied")
        with mock.patch("providers.reminders.subprocess.run", return_value=proc):
            with self.assertRaises(RuntimeError) as cm:
                self._provider().add_item("milk")
        self.assertEqual(str(cm.exception), "permission denied")

    def test_add_item_validates_without_calling_subprocess(self):
        for bad in ("", "   ", "x" * 121, "\x00\x01"):
            with mock.patch("providers.reminders.subprocess.run",
                            side_effect=AssertionError("must not run")):
                with self.assertRaises(ValueError):
                    self._provider().add_item(bad)
        # exactly 120 chars is accepted
        proc = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch("providers.reminders.subprocess.run", return_value=proc):
            self.assertEqual(self._provider().add_item("y" * 120), "y" * 120)

    def test_resolve_remindctl_path_and_autodetect(self):
        self.assertEqual(resolve_remindctl("/opt/bin/remindctl"), "/opt/bin/remindctl")
        self.assertTrue(resolve_remindctl("~/bin/remindctl").startswith(str(Path.home())))
        with mock.patch("providers.reminders.shutil.which", return_value="/usr/local/bin/remindctl"):
            self.assertEqual(resolve_remindctl(""), "/usr/local/bin/remindctl")
        with mock.patch("providers.reminders.shutil.which", return_value=None):
            self.assertEqual(resolve_remindctl(""), "/usr/local/bin/remindctl")


# ------------------------------------------------------------------ base

class TestBase(unittest.TestCase):
    def test_clean_item_strips_controls_and_validates(self):
        self.assertEqual(clean_item("  milk\n"), "milk")
        self.assertEqual(clean_item("a\tb"), "a b")
        self.assertEqual(clean_item("a\x00\x01b"), "a b")
        with self.assertRaises(ValueError):
            clean_item("")
        with self.assertRaises(ValueError):
            clean_item("z" * 121)

    def test_base_add_item_delegates_to_add(self):
        seen = []

        class P(GroceryProvider):
            def _add(self, item):
                seen.append(item)

            def list_items(self):
                return []

        self.assertEqual(P().add_item("  bread  "), "bread")
        self.assertEqual(seen, ["bread"])


# ------------------------------------------------------------------ fake todoist api

class FakeTodoist:
    """A tiny Todoist REST v2 emulator for the provider tests (loopback only)."""

    def __init__(self):
        self.projects = [
            {"id": "p1", "name": "Groceries"},
            {"id": "p2", "name": "Work"},
        ]
        self.pages = {
            (None, None): {"results": [
                {"id": "t1", "content": "milk", "project_id": "p1"},
                {"id": "t2", "content": "report", "project_id": "p2"},
            ], "next_cursor": "c1"},
            (None, "c1"): {"results": [
                {"id": "t3", "content": "eggs", "project_id": "p1"},
            ], "next_cursor": None},
        }
        self.status = 200
        self.posted = []
        self.requests = []
        self.plain_tasks = None  # when set, GET /tasks returns this plain list
        self.expected_token = "test-token-123"
        tag = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, code, payload):
                body = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(code)
                if body:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(url.query)
                tag.requests.append(("GET", url.path, qs.get("cursor", [None])[0],
                                     self.headers.get("Authorization")))
                if self.headers.get("Authorization") != "Bearer " + tag.expected_token:
                    return self._reply(401, {"error": "unauthorized"})
                if tag.status != 200:
                    return self._reply(tag.status, {"error": "boom"})
                if url.path == "/projects":
                    return self._reply(200, {"results": tag.projects, "next_cursor": None})
                if url.path == "/tasks":
                    if tag.plain_tasks is not None:
                        return self._reply(200, tag.plain_tasks)
                    cursor = (qs.get("cursor") or [None])[0]
                    if (None, cursor) in tag.pages:
                        return self._reply(200, tag.pages[(None, cursor)])
                    return self._reply(200, {"results": [], "next_cursor": None})
                return self._reply(404, {"error": "not found"})

            def do_POST(self):
                url = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length).decode("utf-8") if length else ""
                data = json.loads(raw) if raw else None
                tag.requests.append(("POST", url.path, data, self.headers.get("Authorization")))
                if self.headers.get("Authorization") != "Bearer " + tag.expected_token:
                    return self._reply(401, {"error": "unauthorized"})
                if tag.status != 200:
                    return self._reply(tag.status, {"error": "boom"})
                if url.path == "/tasks":
                    tag.posted.append(data)
                    return self._reply(204, None)
                return self._reply(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TestTodoistProvider(unittest.TestCase):
    def setUp(self):
        self.api = FakeTodoist()
        self.addCleanup(self.api.close)
        self.token_env = mock.patch.dict(os.environ, {"TODOIST_TEST_TOKEN": "test-token-123"})
        self.token_env.start()
        self.addCleanup(self.token_env.stop)

    def _provider(self, **kw):
        kw.setdefault("list_name", "groceries")
        kw.setdefault("api_token", "${TODOIST_TEST_TOKEN}")
        kw.setdefault("api_base", self.api.base)
        return todoist.TodoistProvider(**kw)

    def test_list_items_paginates_and_filters_by_project_name(self):
        items = self._provider().list_items()
        self.assertEqual(items, [{"id": "t1", "title": "milk"},
                                 {"id": "t3", "title": "eggs"}])
        # Followed next_cursor and sent the bearer token on every request.
        gets = [r for r in self.api.requests if r[0] == "GET"]
        self.assertIn(("GET", "/tasks", "c1", "Bearer test-token-123"), gets)
        self.assertIn(("GET", "/projects", None, "Bearer test-token-123"), gets)

    def test_list_items_by_project_id_skips_projects_lookup(self):
        items = self._provider(project_id="p2", list_name="").list_items()
        self.assertEqual(items, [{"id": "t2", "title": "report"}])
        paths = [r[1] for r in self.api.requests if r[0] == "GET"]
        self.assertNotIn("/projects", paths)

    def test_list_items_plain_list_response_and_unpaginated(self):
        # Server doesn't paginate: GET /tasks returns a plain list.
        self.api.plain_tasks = [
            {"id": "t1", "content": "milk", "project_id": "p1"},
            {"id": "t9", "content": "ignored", "project_id": "p2"},
        ]
        items = self._provider().list_items()
        self.assertEqual(items, [{"id": "t1", "title": "milk"}])
        # no cursor query was ever sent
        self.assertEqual([r[2] for r in self.api.requests if r[1] == "/tasks"], [None])

    def test_add_item_posts_content_and_resolved_project_id(self):
        out = self._provider().add_item("  oat milk  ")
        self.assertEqual(out, "oat milk")
        self.assertEqual(self.api.posted, [{"content": "oat milk", "project_id": "p1"}])

    def test_add_item_by_project_id_sends_it_directly(self):
        p = self._provider(project_id="p2", list_name="")
        self.assertEqual(p.add_item("bread"), "bread")
        self.assertEqual(self.api.posted, [{"content": "bread", "project_id": "p2"}])
        self.assertNotIn("/projects", [r[1] for r in self.api.requests])

    def test_add_item_quick_add_text_is_verbatim_content(self):
        p = self._provider(project_id="p1", list_name="")
        p.add_item("milk 2% @Saturday #dairy")
        self.assertEqual(self.api.posted[0]["content"], "milk 2% @Saturday #dairy")

    def test_add_item_validates_before_any_request(self):
        with self.assertRaises(ValueError):
            self._provider().add_item("")
        with self.assertRaises(ValueError):
            self._provider().add_item("x" * 121)
        self.assertEqual(self.api.requests, [])

    def test_missing_project_name_raises_clear_error(self):
        with self.assertRaises(RuntimeError) as cm:
            self._provider(list_name="Nope").list_items()
        self.assertIn("todoist project not found: Nope", str(cm.exception))

    def test_unauthorized_error_has_status_and_no_token(self):
        with mock.patch.dict(os.environ, {"TODOIST_TEST_TOKEN": "bad-token"}):
            p = self._provider(api_token="${TODOIST_TEST_TOKEN}")
            with self.assertRaises(RuntimeError) as cm:
                p.list_items()
        msg = str(cm.exception)
        self.assertIn("401", msg)
        self.assertNotIn("bad-token", msg)
        self.assertNotIn("test-token-123", msg)

    def test_server_error_body_snippet_no_token(self):
        self.api.status = 500
        with self.assertRaises(RuntimeError) as cm:
            self._provider().list_items()
        msg = str(cm.exception)
        self.assertIn("500", msg)
        self.assertIn("boom", msg)
        self.assertNotIn("test-token-123", msg)

    def test_post_non_2xx_raises(self):
        self.api.status = 500
        p = self._provider(project_id="p1", list_name="")
        with self.assertRaises(RuntimeError) as cm:
            p.add_item("milk")
        self.assertIn("500", str(cm.exception))


class TestTodoistToken(unittest.TestCase):
    def test_resolve_token_env_and_literal(self):
        with mock.patch.dict(os.environ, {"KITCHEN_TODOIST": "abc"}, clear=False):
            self.assertEqual(todoist.resolve_token("${KITCHEN_TODOIST}"), "abc")
        self.assertEqual(todoist.resolve_token("literal-token"), "literal-token")

    def test_resolve_token_missing_raises(self):
        for raw in ("", "   ", None):
            with self.assertRaises(RuntimeError) as cm:
                todoist.resolve_token(raw)
            self.assertEqual(str(cm.exception), "todoist apiToken not set")
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError) as cm:
                todoist.resolve_token("${MISSING_VAR}")
        self.assertIn("MISSING_VAR", str(cm.exception))

    def test_provider_with_missing_token_errors_on_use_not_construction(self):
        p = todoist.TodoistProvider(list_name="Groceries", api_token="",
                                    api_base="http://127.0.0.1:1")
        with self.assertRaises(RuntimeError) as cm:
            p.list_items()
        self.assertEqual(str(cm.exception), "todoist apiToken not set")


# ------------------------------------------------------------------ registry

class TestRegistry(unittest.TestCase):
    def test_no_provider_with_list_resolves_to_reminders(self):
        self.assertEqual(providers.resolve_name({"list": "Groceries"}), "reminders")
        p = providers.get_provider(providers.resolve_name({"list": "Groceries"}),
                                   {"list": "Groceries"})
        self.assertIsInstance(p, RemindersProvider)
        self.assertEqual(p.list, "Groceries")

    def test_empty_provider_and_no_list_disabled(self):
        self.assertEqual(providers.resolve_name({}), "none")
        self.assertEqual(providers.resolve_name({"list": None}), "none")
        self.assertIsNone(providers.get_provider(providers.resolve_name({}), {}))

    def test_explicit_none_is_disabled(self):
        settings = {"provider": "none", "list": "Groceries"}
        self.assertEqual(providers.resolve_name(settings), "none")
        self.assertIsNone(providers.get_provider("none", settings))
        self.assertFalse(providers.is_configured(settings))

    def test_explicit_todoist(self):
        settings = {"provider": "todoist", "list": "Groceries",
                    "apiToken": "tok", "apiBase": "http://127.0.0.1:1"}
        self.assertEqual(providers.resolve_name(settings), "todoist")
        p = providers.get_provider("todoist", settings)
        self.assertIsInstance(p, todoist.TodoistProvider)
        self.assertTrue(providers.is_configured(settings))

    def test_todoist_without_list_or_project_id_is_disabled(self):
        settings = {"provider": "todoist", "apiToken": "tok",
                    "apiBase": "http://127.0.0.1:1"}
        self.assertEqual(providers.resolve_name(settings), "todoist")
        self.assertFalse(providers.is_configured(settings))
        self.assertIsNone(providers.get_provider("todoist", settings))

    def test_todoist_with_project_id_only_is_configured(self):
        settings = {"provider": "todoist", "projectId": "p1", "apiToken": "tok",
                    "apiBase": "http://127.0.0.1:1"}
        self.assertTrue(providers.is_configured(settings))
        p = providers.get_provider("todoist", settings)
        self.assertIsInstance(p, todoist.TodoistProvider)
        self.assertEqual(p.project_id, "p1")

    def test_reminders_without_list_is_disabled(self):
        settings = {"provider": "reminders", "tag": "#x"}
        self.assertEqual(providers.resolve_name(settings), "reminders")
        self.assertFalse(providers.is_configured(settings))
        self.assertIsNone(providers.get_provider("reminders", settings))

    def test_unknown_provider_raises(self):
        with self.assertRaises(ValueError):
            providers.get_provider("redis", {"list": "Groceries"})
        self.assertNotIn("redis", providers.REGISTRY)


if __name__ == "__main__":
    unittest.main()
