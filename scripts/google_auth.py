#!/usr/bin/env python3
"""One-time Google Calendar OAuth for the kitchen-board (stdlib only).

Authorizes a Google "Desktop app" OAuth client and writes a refresh token:
  python3 scripts/google_auth.py [--client-secret PATH] [--token-file PATH] [--no-browser]

Defaults come from config.json in the repo root:
  google.clientSecretFile -> default ~/.config/kitchen-board/client_secret.json
  google.tokenFile        -> default ~/.config/kitchen-board/google-tokens.json
"""

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config.json"

DEFAULT_CLIENT_SECRET = Path.home() / ".config/kitchen-board/client_secret.json"
DEFAULT_TOKEN_FILE = Path.home() / ".config/kitchen-board/google-tokens.json"

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/calendar.readonly"


def expand_path(value):
    return Path(os.path.expandvars(os.path.expanduser(str(value))))


def resolve_config_defaults(config_path=None):
    """Return (client_secret_path, token_file_path) from config.json or defaults."""
    cpath = Path(config_path) if config_path else CONFIG_PATH
    google = {}
    if cpath.exists():
        try:
            data = json.loads(cpath.read_text())
            if isinstance(data, dict) and isinstance(data.get("google"), dict):
                google = data["google"]
        except (OSError, ValueError):
            google = {}
    client = google.get("clientSecretFile")
    token = google.get("tokenFile")
    return (
        expand_path(client) if client else DEFAULT_CLIENT_SECRET,
        expand_path(token) if token else DEFAULT_TOKEN_FILE,
    )


def read_client_secret(path):
    """Read a Google OAuth client secret JSON file.

    Accepts {"installed": {...}}, {"web": {...}}, or a flat dict with
    client_id/client_secret. Returns {"client_id", "client_secret", "token_uri"?}.
    """
    p = expand_path(path)
    if not p.exists():
        raise ValueError(f"client secret file not found: {p}")
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"could not read client secret file {p}: {exc}")
    if not isinstance(data, dict):
        raise ValueError(f"client secret file {p} does not contain a JSON object")
    shape = None
    creds = None
    if isinstance(data.get("installed"), dict):
        shape, creds = "installed", data["installed"]
    elif isinstance(data.get("web"), dict):
        shape, creds = "web", data["web"]
    elif "client_id" in data and "client_secret" in data:
        shape, creds = "flat", data
    if creds is None:
        raise ValueError(
            f"{p} is not a Google OAuth client secret (expected 'installed', 'web', "
            "or client_id/client_secret)"
        )
    if not creds.get("client_id") or not creds.get("client_secret"):
        raise ValueError(f"{p} is missing client_id or client_secret")
    if shape == "web":
        print(
            "WARNING: this is a 'web' OAuth client. A Google 'Desktop app' OAuth "
            "client is required (Google Cloud Console -> Credentials -> Create "
            "credentials -> OAuth client ID -> Desktop app).",
            file=sys.stderr,
        )
    return {
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
        "token_uri": creds.get("token_uri") or TOKEN_URL,
        "type": shape,
    }


def build_auth_url(client_id, redirect_uri, state, scope=SCOPE):
    """Build the Google OAuth consent URL for an offline installed-app flow."""
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def exchange_code(client_id, client_secret, code, redirect_uri, token_uri=TOKEN_URL, opener=None):
    """Exchange an authorization code for tokens; returns the decoded JSON dict."""
    body = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request(
        token_uri,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace") if hasattr(exc, "read") else ""
        raise ValueError(f"token exchange failed (HTTP {exc.code}): {detail or exc.reason}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ValueError(f"token exchange failed: {exc}")


def write_token_file(path, token_response, obtained=None):
    """Write refresh_token/scope/obtained as JSON with mode 600. Returns the path."""
    p = expand_path(path)
    refresh = token_response.get("refresh_token")
    if not refresh:
        raise ValueError(
            "Google did not return a refresh_token. Re-run with prompt=consent "
            "(this script does that by default) or revoke the existing grant at "
            "https://myaccount.google.com/permissions and try again."
        )
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "refresh_token": refresh,
        "scope": token_response.get("scope", SCOPE),
        "obtained": obtained or date.today().isoformat(),
    }
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return p


def _make_handler(expected_state, result):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path != "/":
                self.send_response(404)
                self.end_headers()
                return
            if query.get("state", [""])[0] != expected_state:
                result["error"] = "state mismatch in OAuth response"
            elif "error" in query:
                result["error"] = "Google returned error: " + query["error"][0]
            elif "code" not in query:
                result["error"] = "no authorization code in OAuth response"
            else:
                result["code"] = query["code"][0]
            body = (
                b"<html><body><h3>kitchen-board: authorization received.</h3>"
                b"<p>You can close this tab and return to the terminal.</p></body></html>"
                if "code" in result
                else b"<html><body><h3>kitchen-board: authorization failed.</h3>"
                     b"<p>Check the terminal for details.</p></body></html>"
            )
            self.send_response(200 if "code" in result else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    return Handler


def authorize(client_id, client_secret, token_uri, token_file, no_browser=False):
    """Run the local redirect flow and write the token file. Returns the path."""
    state = secrets.token_urlsafe(24)
    result = {}
    server = HTTPServer(("127.0.0.1", 0), _make_handler(state, result))
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/"
    url = build_auth_url(client_id, redirect_uri, state)
    print("Open this URL in your browser to authorize Google Calendar access:\n")
    print(url)
    print()
    if not no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.handle_request()
    finally:
        server.server_close()
    if result.get("error"):
        raise ValueError(result["error"])
    if not result.get("code"):
        raise ValueError("no OAuth callback received")
    token_response = exchange_code(
        client_id, client_secret, result["code"], redirect_uri, token_uri=token_uri
    )
    if not token_response.get("refresh_token"):
        raise ValueError(
            "Google did not return a refresh_token. Re-run the script (it uses "
            "prompt=consent) or revoke the old grant at "
            "https://myaccount.google.com/permissions and try again."
        )
    return write_token_file(token_file, token_response)


def main(argv=None):
    cfg_secret, cfg_token = resolve_config_defaults()
    parser = argparse.ArgumentParser(
        description="Authorize Google Calendar for kitchen-board (Desktop app OAuth client)."
    )
    parser.add_argument("--client-secret", default=str(cfg_secret),
                        help="path to OAuth client secret JSON (default: from config.json google.clientSecretFile)")
    parser.add_argument("--token-file", default=str(cfg_token),
                        help="where to write the token JSON (default: from config.json google.tokenFile)")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open the browser automatically; print the URL only")
    args = parser.parse_args(argv)
    try:
        creds = read_client_secret(args.client_secret)
        path = authorize(creds["client_id"], creds["client_secret"], creds["token_uri"],
                         args.token_file, no_browser=args.no_browser)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 1
    print(f"Saved Google refresh token to {path} (mode 600).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
