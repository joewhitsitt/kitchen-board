"""Shared grocery-provider contract.

A provider is a small object with two methods:

  list_items() -> [{"id": str, "title": str}, ...]   open/incomplete items only
  add_item(item: str) -> str                         returns the cleaned item

Both raise RuntimeError for service problems (the server turns that into a
500 with a short message); add_item raises ValueError for an invalid item.
"""

import re


class GroceryProvider:
    """Base class: subclasses implement list_items() and add_item()."""

    # Short name used in config (groceries.provider) and the registry.
    name = ""

    def list_items(self):
        raise NotImplementedError

    def add_item(self, item):
        cleaned = clean_item(item)
        self._add(cleaned)
        return cleaned

    def _add(self, item):
        raise NotImplementedError


def clean_item(item):
    """Strip control characters, collapse to one line, enforce 1-120 chars."""
    item = re.sub(r"[\x00-\x1f]+", " ", str(item)).strip()
    if not item or len(item) > 120:
        raise ValueError("item must be 1-120 characters")
    return item
