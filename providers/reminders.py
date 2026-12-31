"""Apple Reminders provider (drives the `remindctl` CLI)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

from .base import GroceryProvider


def resolve_remindctl(value):
    """Path from config (with ~ expansion) or auto-detect via PATH, then /usr/local/bin."""
    if value:
        return str(Path(str(value)).expanduser())
    return shutil.which("remindctl") or "/usr/local/bin/remindctl"


class RemindersProvider(GroceryProvider):
    name = "reminders"

    def __init__(self, lst, tag="#via-kitchen", remindctl=""):
        if not lst:
            raise ValueError("reminders provider needs a list name")
        self.list = str(lst)
        self.tag = str(tag) if tag is not None else "#via-kitchen"
        self.remindctl = resolve_remindctl(remindctl or "")

    def _run(self, argv):
        out = subprocess.run(argv, capture_output=True, text=True, timeout=15)
        if out.returncode != 0:
            msg = (out.stderr or out.stdout or "").strip()[:200]
            raise RuntimeError(msg or f"remindctl exited with status {out.returncode}")
        return out.stdout or ""

    def list_items(self):
        rows = json.loads(self._run([self.remindctl, "list", self.list, "--json"]) or "[]")
        return [{"id": r.get("id", ""), "title": r.get("title", "")}
                for r in rows if not r.get("isCompleted")]

    def _add(self, item):
        self._run([self.remindctl, "add", "--title", item, "--list", self.list,
                   "--notes", self.tag])


def make(settings):
    lst = settings.get("list")
    if not lst:
        return None
    return RemindersProvider(lst, settings.get("tag", "#via-kitchen"),
                             settings.get("remindctl") or "")


# Kept so the provider reads like the server's old `_resolve_remindctl` helper.
_resolve_remindctl = resolve_remindctl
