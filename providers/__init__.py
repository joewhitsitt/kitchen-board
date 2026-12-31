"""Pluggable grocery-list providers.

    from providers import get_provider
    p = get_provider("todoist", {"list": "Groceries", "apiToken": "${TODOIST_TOKEN}"})
    p.list_items()      # -> [{"id": ..., "title": ...}, ...]
    p.add_item("milk")  # -> "milk" (cleaned)

Registry: name -> module exposing make(settings) -> provider | None (None when
the settings are incomplete, e.g. no list/project). "none" (or an unknown
name) is disabled: get_provider returns None.
"""

from . import reminders, todoist
from .base import GroceryProvider, clean_item

DISABLED = "none"

# Name -> module with a make(settings) factory. Add new providers here.
REGISTRY = {
    "reminders": reminders,
    "todoist": todoist,
}

# Settings keys that make a provider "configured" when "list" is absent.
_EXTRA_CONFIG_KEYS = {
    "todoist": ("projectId",),
}


def resolve_name(settings):
    """Effective provider name from the groceries settings block.

    Explicit "provider" wins (lowercased). Absent/empty: "reminders" when a
    list is set (backward compatible with the old config), else "none".
    """
    settings = settings or {}
    explicit = str(settings.get("provider") or "").strip().lower()
    if explicit:
        return explicit
    return "reminders" if settings.get("list") else DISABLED


def is_configured(settings, name=None):
    """True when the settings block carries enough to build a provider."""
    settings = settings or {}
    name = (name or resolve_name(settings)).strip().lower()
    if name in ("", DISABLED):
        return False
    if settings.get("list"):
        return True
    return any(settings.get(key) for key in _EXTRA_CONFIG_KEYS.get(name, ()))


def get_provider(name, settings):
    """Build the named provider from its settings block, or None if disabled.

    Raises ValueError for an unknown provider name.
    """
    name = str(name or "").strip().lower()
    if name in ("", DISABLED):
        return None
    module = REGISTRY.get(name)
    if module is None:
        raise ValueError(f"unknown groceries provider: {name}")
    return module.make(settings or {})
