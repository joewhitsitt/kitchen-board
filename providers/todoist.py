"""Todoist provider (REST API v2, stdlib urllib only).

Config keys (see DEFAULTS["groceries"] in server.py):
  list       project name (matched case-insensitively) or a project id
  projectId  optional project id; wins over "list" when both are set
  apiToken   literal token, or "${ENV_VAR}" to read the token from the environment
  apiBase    override for tests/self-hosted; default https://api.todoist.com/api/v1

The token is only ever placed in the Authorization header: never logged, never
part of an error message (errors quote the response body, which the API does
not echo the token into).
"""

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from .base import GroceryProvider

DEFAULT_API_BASE = "https://api.todoist.com/api/v1"
TIMEOUT = 15


def resolve_token(raw):
    """Literal token, or "${VAR}" -> os.environ["VAR"]. Missing -> RuntimeError."""
    raw = raw.strip() if isinstance(raw, str) else ""
    if not raw:
        raise RuntimeError("todoist apiToken not set")
    m = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", raw)
    if m:
        name = m.group(1)
        token = (os.environ.get(name) or "").strip()
        if not token:
            raise RuntimeError(f"todoist apiToken not set: ${name} is empty")
        return token
    return raw


def _snippet(text, limit=160):
    return " ".join((text or "").split())[:limit]


def _read_error_body(exc):
    try:
        raw = exc.read() or b""
    except Exception:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw)


def _as_id(value):
    return str(value) if value not in (None, "") else ""


def _extract_list(payload, key):
    """Items from a plain list or a {"results": [...], "next_cursor": ...} page."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []


def _next_cursor(payload):
    if isinstance(payload, dict):
        cursor = payload.get("next_cursor")
        return cursor if cursor not in (None, "") else None
    return None


class TodoistProvider(GroceryProvider):
    name = "todoist"

    def __init__(self, project_id="", list_name="", api_token="", api_base=DEFAULT_API_BASE):
        if not project_id and not list_name:
            raise ValueError("todoist provider needs a project id or list name")
        self.project_id = _as_id(project_id)
        self.list_name = str(list_name) if list_name else ""
        self._api_token_setting = api_token or ""
        self.api_base = (api_base or DEFAULT_API_BASE).rstrip("/")
        self._token = None   # resolved lazily so a missing token only errors on use
        self._resolved_project_id = ""

    # ------------------------------------------------------------ HTTP
    def _auth_token(self):
        if self._token is None:
            self._token = resolve_token(self._api_token_setting)
        return self._token

    def _request(self, method, path, query=None, body=None):
        url = self.api_base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Authorization": "Bearer " + self._auth_token(), "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                status = getattr(resp, "status", 200)
                raw = resp.read() or b""
        except urllib.error.HTTPError as exc:
            snippet = _snippet(_read_error_body(exc))
            exc.close()
            raise RuntimeError(
                f"todoist {method} {path} failed with HTTP {exc.code}: {snippet}"
            ) from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"todoist {method} {path} failed: {exc.reason}") from None
        except OSError as exc:
            raise RuntimeError(f"todoist {method} {path} failed: {exc}") from None
        if not (200 <= status < 300):
            raise RuntimeError(
                f"todoist {method} {path} failed with HTTP {status}: "
                f"{_snippet(raw.decode('utf-8', 'replace'))}"
            )
        if status == 204 or not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise RuntimeError(f"todoist {method} {path} returned invalid JSON") from None

    def _get_all(self, path, key):
        """Yield every item across pages (plain list, or next_cursor pagination)."""
        payload = self._request("GET", path)
        while True:
            for item in _extract_list(payload, key):
                yield item
            cursor = _next_cursor(payload)
            if cursor is None:
                return
            payload = self._request("GET", path, query={"cursor": cursor})

    # ------------------------------------------------------------ projects
    def _resolve_project_id(self):
        """Configured project id, or a lazily looked-up id by (case-insensitive) name."""
        if self.project_id:
            return self.project_id
        if self._resolved_project_id:
            return self._resolved_project_id
        wanted = self.list_name.strip().casefold()
        for proj in self._get_all("/projects", "results"):
            if str(proj.get("name") or "").strip().casefold() == wanted:
                self._resolved_project_id = _as_id(proj.get("id"))
                return self._resolved_project_id
        raise RuntimeError(f"todoist project not found: {self.list_name}")

    # ------------------------------------------------------------ provider API
    def list_items(self):
        project_id = self._resolve_project_id()
        out = []
        for task in self._get_all("/tasks", "results"):
            if _as_id(task.get("project_id")) != project_id:
                continue
            out.append({"id": _as_id(task.get("id")), "title": str(task.get("content") or "")})
        return out

    def _add(self, item):
        project_id = self._resolve_project_id()
        self._request("POST", "/tasks", body={"content": item, "project_id": project_id})


def make(settings):
    project_id = _as_id(settings.get("projectId"))
    list_name = settings.get("list") or ""
    if not project_id and not list_name:
        return None
    return TodoistProvider(project_id=project_id, list_name=list_name,
                           api_token=settings.get("apiToken") or "",
                           api_base=settings.get("apiBase") or DEFAULT_API_BASE)
