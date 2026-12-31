"""Static contract checks for static/index.html.

These guard the page's hard rules (no innerHTML, no external requests,
no personal identifiers in the shipped page) and the shared board-payload
contract (brand token, decoration calendars, feature flags).
"""

import os
import re
import shutil
import subprocess
import tempfile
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

    def test_day_event_time_range_is_start_then_end(self):
        """Day-view times must read start then end (regression: same-half ranges were reversed)."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        funcs = []
        for name in ("pad2", "fmtTime", "fmtRange"):
            m = re.search(r"  function %s\([^)]*\)\{.*?\n?  \}" % name, self.html, re.S)
            self.assertIsNotNone(m, "function %s missing from the page" % name)
            funcs.append(m.group(0))
        script = (
            "\n".join(funcs)
            + "\nvar out = [\n"
            + "  fmtRange({start: '2026-12-31T10:00:00', end: '2026-12-31T11:30:00'}),\n"
            + "  fmtRange({start: '2026-12-31T11:30:00', end: '2026-12-31T13:00:00'}),\n"
            + "  fmtRange({start: '2026-12-31T14:00:00', end: '2026-12-31T15:00:00'}),\n"
            + "  fmtRange({start: '2026-12-31T09:00:00', end: '2026-12-31T09:00:00'}),\n"
            + "  fmtRange({allDay: true})\n"
            + "];\nconsole.log(JSON.stringify(out));\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            js = os.path.join(tmp, "fmt.js")
            with open(js, "w", encoding="utf-8") as f:
                f.write(script)
            res = subprocess.run([node, js], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        got = __import__("json").loads(res.stdout.strip())
        dash = " \u2013 "
        self.assertEqual(got[0], "10:00 am" + dash + "11:30")
        self.assertEqual(got[1], "11:30 am" + dash + "1:00 pm")
        self.assertEqual(got[2], "2:00 pm" + dash + "3:00")
        self.assertEqual(got[3], "9:00 am")
        self.assertEqual(got[4], "All day")


if __name__ == "__main__":
    unittest.main()
