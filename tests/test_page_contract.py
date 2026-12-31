"""Static contract checks for static/index.html.

These guard the page's hard rules (no innerHTML, no external requests,
no personal identifiers in the shipped page) and the shared board-payload
contract (brand token, decoration calendars, feature flags).
"""

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_PATH = os.path.normpath(os.path.join(HERE, "..", "static", "index.html"))

BRAND_TOKEN = chr(123) * 2 + "BOARD_NAME" + chr(125) * 2
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
CALENDAR_ID_RE = re.compile(r"[a-z0-9._%+-]+@group\.calendar\.google\.com", re.I)


class PageContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(PAGE_PATH, "r", encoding="utf-8") as f:
            cls.html = f.read()

    def test_no_innerhtml(self):
        self.assertNotIn("innerHTML", self.html)

    def test_no_external_urls_except_svg_namespace(self):
        urls = re.findall(r"https?://[^\s'\"]+", self.html)
        unexpected = sorted(set(u for u in urls if u != SVG_NAMESPACE))
        self.assertEqual(unexpected, [], "unexpected external URLs: %r" % unexpected)

    def test_brand_token_present_at_least_three_times(self):
        self.assertGreaterEqual(self.html.count(BRAND_TOKEN), 3)

    def test_decoration_calendars_and_features_from_payload(self):
        self.assertIn("birthdayCalendars", self.html)
        self.assertIn("holidayCalendars", self.html)
        self.assertIn("features", self.html)

    def test_no_hardcoded_calendar_ids(self):
        found = CALENDAR_ID_RE.findall(self.html)
        self.assertEqual(found, [], "hardcoded calendar id found: %r" % found)

    def test_no_hardcoded_calendar_constants(self):
        self.assertNotIn("FAMILY_CAL", self.html)
        self.assertNotIn("HOLIDAYS_CAL", self.html)


if __name__ == "__main__":
    unittest.main()
