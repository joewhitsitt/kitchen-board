#!/usr/bin/env python3
"""Offline tests for ics.py (run: python3 -m unittest discover -s tests -v)."""

import gzip
import sys
import threading
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))
import ics  # noqa: E402

TZ = ZoneInfo("America/Chicago")
CAL = {"id": "family", "name": "Family", "color": "#5FCB9E"}


def _window(start_ymd, days=42):
    y, m, d = (int(x) for x in start_ymd.split("-"))
    start = datetime(y, m, d, tzinfo=TZ)
    return start, start + timedelta(days=days)


def _cal(*vevents, crlf=False):
    sep = "\r\n" if crlf else "\n"
    body = sep.join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//test//EN",
        *vevents,
        "END:VCALENDAR",
    ])
    return body + sep


def _vevent(*lines):
    return "\n".join(["BEGIN:VEVENT", *lines, "END:VEVENT"])


DEC_START, DEC_END = _window("2026-11-29")


class TestBasicEvents(unittest.TestCase):
    def test_single_all_day_event(self):
        text = _cal(_vevent(
            "UID:allday1", "SUMMARY:Christmas Day",
            "DTSTART;VALUE=DATE:20261225", "DTEND;VALUE=DATE:20261226",
        ))
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual(ev, {
            "id": "allday1", "calendarId": "family", "title": "Christmas Day",
            "start": "2026-12-25", "end": "2026-12-26",
            "allDay": True, "date": "2026-12-25",
        })

    def test_multi_day_all_day_event(self):
        text = _cal(_vevent(
            "UID:trip", "SUMMARY:Winter trip",
            "DTSTART;VALUE=DATE:20261230", "DTEND;VALUE=DATE:20270102",
        ))
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["start"], events[0]["end"]), ("2026-12-30", "2027-01-02"))
        self.assertTrue(events[0]["allDay"])

    def test_timed_event_with_tzid_and_z(self):
        text = _cal(
            _vevent("UID:t1", "SUMMARY:Church",
                    "DTSTART;TZID=America/Chicago:20261227T093000",
                    "DTEND;TZID=America/Chicago:20261227T103000"),
            _vevent("UID:t2", "SUMMARY:UTC thing",
                    "DTSTART:20261227T153000Z", "DTEND:20261227T163000Z"),
        )
        events = {e["id"]: e for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)}
        for eid in ("t1", "t2"):
            ev = events[eid]
            self.assertFalse(ev["allDay"])
            self.assertEqual(ev["start"], "2026-12-27T09:30:00-06:00")
            self.assertEqual(ev["end"], "2026-12-27T10:30:00-06:00")
            self.assertEqual(ev["date"], "2026-12-27")

    def test_duration_is_dtend_fallback(self):
        text = _cal(_vevent(
            "UID:dur", "SUMMARY:Call",
            "DTSTART;TZID=America/Chicago:20261215T140000", "DURATION:PT45M",
        ))
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual(events[0]["end"], "2026-12-15T14:45:00-06:00")

    def test_event_outside_window_excluded(self):
        text = _cal(
            _vevent("UID:in", "SUMMARY:In", "DTSTART;VALUE=DATE:20261215"),
            _vevent("UID:out", "SUMMARY:Out", "DTSTART;VALUE=DATE:20270301"),
            _vevent("UID:past", "SUMMARY:Past", "DTSTART;VALUE=DATE:20260101"),
        )
        ids = [e["id"] for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)]
        self.assertEqual(ids, ["in"])

    def test_window_boundaries_inclusive_start_exclusive_end(self):
        text = _cal(
            _vevent("UID:start", "SUMMARY:Start",
                    "DTSTART:20261129T000000", "DTEND:20261129T010000"),
            _vevent("UID:end", "SUMMARY:End",
                    "DTSTART:20270110T000000", "DTEND:20270110T010000"),
            _vevent("UID:allday-end", "SUMMARY:Allday End",
                    "DTSTART;VALUE=DATE:20270110", "DTEND;VALUE=DATE:20270111"),
        )
        ids = [e["id"] for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)]
        self.assertEqual(ids, ["start"])

    def test_unknown_tzid_falls_back_to_utc(self):
        text = _cal(_vevent(
            "UID:unk", "SUMMARY:Unknown tz",
            "DTSTART;TZID=Mars/Olympus:20261215T120000",
            "DTEND;TZID=Mars/Olympus:20261215T130000",
        ))
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual(events[0]["start"], "2026-12-15T06:00:00-06:00")

    def test_duration_defaults(self):
        text = _cal(
            _vevent("UID:noend-t", "SUMMARY:Default hour",
                    "DTSTART;TZID=America/Chicago:20261210T100000"),
            _vevent("UID:noend-d", "SUMMARY:Default day",
                    "DTSTART;VALUE=DATE:20261211"),
        )
        events = {e["id"]: e for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)}
        self.assertEqual(events["noend-t"]["end"], "2026-12-10T11:00:00-06:00")
        self.assertEqual(events["noend-d"]["end"], "2026-12-12")

    def test_title_fallback_and_escaping_and_folding(self):
        text = (
            "BEGIN:VCALENDAR\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:fold\r\n"
            "SUMMARY:Standup\\, team\\; \r\n"
            "\tplanning\\nnotes\\\\done\r\n"
            "DTSTART;VALUE=DATE:20261205\r\n"
            "END:VEVENT\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:notitle\r\n"
            "DTSTART;VALUE=DATE:20261206\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        events = {e["id"]: e for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)}
        self.assertEqual(events["fold"]["title"], "Standup, team; planning\nnotes\\done")
        self.assertEqual(events["notitle"]["title"], "(no title)")

    def test_multiple_vcalendars_and_ignored_components(self):
        text = "\n".join([
            "BEGIN:VCALENDAR",
            "BEGIN:VTIMEZONE",
            "TZID:America/Chicago",
            "BEGIN:STANDARD",
            "DTSTART:19701101T020000",
            "END:STANDARD",
            "END:VTIMEZONE",
            "X-WR-CALNAME:Family",
            "BEGIN:VEVENT",
            "UID:m1",
            "SUMMARY:One",
            "DTSTART;VALUE=DATE:20261201",
            "BEGIN:VALARM",
            "TRIGGER:-PT15M",
            "ACTION:DISPLAY",
            "SUMMARY:Reminder",
            "END:VALARM",
            "END:VEVENT",
            "END:VCALENDAR",
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "UID:m2",
            "SUMMARY:Two",
            "DTSTART;VALUE=DATE:20261202",
            "END:VEVENT",
            "END:VCALENDAR",
        ])
        ids = [e["id"] for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)]
        self.assertEqual(ids, ["m1", "m2"])

    def test_cancelled_event_skipped(self):
        text = _cal(
            _vevent("UID:no", "SUMMARY:Cancelled", "STATUS:CANCELLED",
                    "DTSTART;VALUE=DATE:20261210"),
            _vevent("UID:yes", "SUMMARY:Active", "DTSTART;VALUE=DATE:20261211"),
        )
        ids = [e["id"] for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)]
        self.assertEqual(ids, ["yes"])

    def test_malformed_input_never_raises(self):
        self.assertEqual(ics.expand_ics("", CAL, DEC_START, DEC_END, TZ), [])
        self.assertEqual(ics.expand_ics("not an ics at all [[]]", CAL, DEC_START, DEC_END, TZ), [])
        broken = _cal(
            _vevent("UID:bad", "DTSTART:not-a-date", "SUMMARY:Broken"),
            _vevent("UID:good", "SUMMARY:Fine", "DTSTART;VALUE=DATE:20261203"),
        )
        events = ics.expand_ics(broken, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual([e["id"] for e in events], ["good"])


class TestRecurrence(unittest.TestCase):
    def _ids(self, text, start=DEC_START, end=DEC_END):
        return [e["id"] for e in ics.expand_ics(text, CAL, start, end, TZ)]

    def test_weekly_rrule_byday_and_count(self):
        text = _cal(_vevent(
            "UID:wk", "SUMMARY:Standup",
            "DTSTART;TZID=America/Chicago:20261202T090000",
            "DTEND;TZID=America/Chicago:20261202T093000",
            "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR;COUNT=6",
        ))
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual([e["date"] for e in events],
                         ["2026-12-02", "2026-12-04", "2026-12-07",
                          "2026-12-09", "2026-12-11", "2026-12-14"])
        self.assertEqual(len({e["id"] for e in events}), 6)

    def test_yearly_birthday(self):
        text = _cal(_vevent(
            "UID:bd", "SUMMARY:Maya's birthday",
            "DTSTART;VALUE=DATE:19900505", "DTEND;VALUE=DATE:19900506",
            "RRULE:FREQ=YEARLY;BYMONTH=5;BYMONTHDAY=5",
        ))
        start, end = _window("2026-05-01")
        events = ics.expand_ics(text, CAL, start, end, TZ)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["date"], "2026-05-05")
        self.assertTrue(events[0]["allDay"])

    def test_yearly_last_monday_of_may(self):
        text = _cal(_vevent(
            "UID:mem", "SUMMARY:Memorial Day",
            "DTSTART;VALUE=DATE:20200525",
            "RRULE:FREQ=YEARLY;BYMONTH=5;BYDAY=-1MO",
        ))
        start, end = _window("2026-05-01")
        events = ics.expand_ics(text, CAL, start, end, TZ)
        self.assertEqual([e["date"] for e in events], ["2026-05-25"])

    def test_monthly_bysetpos_last_weekday(self):
        text = _cal(_vevent(
            "UID:pos", "SUMMARY:Last weekday",
            "DTSTART;VALUE=DATE:20261201",
            "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
        ))
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual([e["date"] for e in events], ["2026-12-31"])

    def test_monthly_negative_bymonthday(self):
        text = _cal(_vevent(
            "UID:neg", "SUMMARY:Last day",
            "DTSTART;VALUE=DATE:20261031",
            "RRULE:FREQ=MONTHLY;BYMONTHDAY=-1",
        ))
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        # The December grid starts on Sunday 2026-11-29, so Nov 30 is in view.
        self.assertEqual([e["date"] for e in events], ["2026-11-30", "2026-12-31"])

    def test_exdate_excludes_occurrence(self):
        text = _cal(_vevent(
            "UID:trash", "SUMMARY:Trash",
            "DTSTART;TZID=America/Chicago:20261201T070000",
            "DTEND;TZID=America/Chicago:20261201T071500",
            "RRULE:FREQ=DAILY;COUNT=4",
            "EXDATE;TZID=America/Chicago:20261202T070000,20261203T070000",
        ))
        dates = [e["date"] for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)]
        self.assertEqual(dates, ["2026-12-01", "2026-12-04"])

    def test_recurrence_id_override_moves_occurrence(self):
        text = _cal(
            _vevent("UID:trash", "SUMMARY:Trash",
                    "DTSTART;TZID=America/Chicago:20261201T070000",
                    "DTEND;TZID=America/Chicago:20261201T071500",
                    "RRULE:FREQ=DAILY;COUNT=3"),
            _vevent("UID:trash", "RECURRENCE-ID;TZID=America/Chicago:20261202T070000",
                    "SUMMARY:Trash moved",
                    "DTSTART;TZID=America/Chicago:20261202T110000",
                    "DTEND;TZID=America/Chicago:20261202T111500"),
        )
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        titles = [(e["date"], e["title"], e["start"][11:16]) for e in events]
        self.assertEqual(titles, [
            ("2026-12-01", "Trash", "07:00"),
            ("2026-12-02", "Trash moved", "11:00"),
            ("2026-12-03", "Trash", "07:00"),
        ])

    def test_recurrence_id_cancelled_override_skips_occurrence(self):
        text = _cal(
            _vevent("UID:mtg", "SUMMARY:Meeting",
                    "DTSTART;VALUE=DATE:20261201",
                    "RRULE:FREQ=DAILY;COUNT=3"),
            _vevent("UID:mtg", "RECURRENCE-ID;VALUE=DATE:20261202",
                    "STATUS:CANCELLED",
                    "DTSTART;VALUE=DATE:20261202"),
        )
        dates = [e["date"] for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)]
        self.assertEqual(dates, ["2026-12-01", "2026-12-03"])

    def test_rdate_additions(self):
        text = _cal(_vevent(
            "UID:extra", "SUMMARY:Extra",
            "DTSTART;VALUE=DATE:20261201",
            "RDATE;VALUE=DATE:20261220,20261221",
        ))
        dates = [e["date"] for e in ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)]
        self.assertEqual(dates, ["2026-12-01", "2026-12-20", "2026-12-21"])

    def test_until_date_and_until_utc_datetime(self):
        text = _cal(
            _vevent("UID:ud", "SUMMARY:Until date",
                    "DTSTART;VALUE=DATE:20261201",
                    "RRULE:FREQ=DAILY;UNTIL=20261203"),
            _vevent("UID:ut", "SUMMARY:Until datetime",
                    "DTSTART;TZID=America/Chicago:20261201T090000",
                    "RRULE:FREQ=DAILY;UNTIL=20261203T150000Z"),
        )
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual([e["date"] for e in events if e["id"].startswith("ud#")],
                         ["2026-12-01", "2026-12-02", "2026-12-03"])
        self.assertEqual([e["date"] for e in events if e["id"].startswith("ut#")],
                         ["2026-12-01", "2026-12-02", "2026-12-03"])

    def test_open_ended_recurrence_is_bounded_and_fast(self):
        # Daily since 1970 with no COUNT must still land inside the window
        # quickly (fast-forward) and never loop forever.
        text = _cal(
            _vevent("UID:old", "SUMMARY:Daily",
                    "DTSTART;VALUE=DATE:19700101",
                    "RRULE:FREQ=DAILY"),
            _vevent("UID:forever", "SUMMARY:Weekly",
                    "DTSTART;VALUE=DATE:20000103",
                    "RRULE:FREQ=WEEKLY;BYDAY=MO"),
        )
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        old_dates = [e["date"] for e in events if e["id"].startswith("old#")]
        self.assertEqual(len(old_dates), 42)
        self.assertEqual(old_dates[0], "2026-11-29")
        self.assertEqual(old_dates[-1], "2027-01-09")
        self.assertTrue(any(e["id"].startswith("forever#") for e in events))

    def test_recurrence_event_overlapping_window_start_is_kept(self):
        text = _cal(_vevent(
            "UID:camp", "SUMMARY:Camp",
            "DTSTART;VALUE=DATE:20261127", "DTEND;VALUE=DATE:20261202",
            "RRULE:FREQ=YEARLY;BYMONTH=11;BYMONTHDAY=27",
        ))
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual([e["date"] for e in events], ["2026-11-27"])


class _Handler(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        type(self).requests.append((self.path, self.headers.get("User-Agent"),
                                    self.headers.get("Accept")))
        if self.path == "/cal.ics":
            body = _cal(_vevent("UID:web", "SUMMARY:From web",
                                "DTSTART;VALUE=DATE:20261225")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/calendar; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/cal.ics")
            self.end_headers()
        elif self.path == "/gzip.ics":
            body = gzip.compress(_cal(_vevent("UID:gz", "SUMMARY:Gzipped",
                                              "DTSTART;VALUE=DATE:20261226")).encode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Type", "text/calendar")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()


class TestFetch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_fetch_and_expand_end_to_end(self):
        _Handler.requests.clear()
        text = ics.fetch_ics(self.base + "/cal.ics")
        self.assertIn("BEGIN:VCALENDAR", text)
        events = ics.expand_ics(text, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual([e["title"] for e in events], ["From web"])
        self.assertEqual(events[0]["calendarId"], "family")
        self.assertTrue(_Handler.requests[-1][1].startswith("kitchen-board/"))
        self.assertIn("text/calendar", _Handler.requests[-1][2])

    def test_fetch_follows_redirects_and_gzip(self):
        text = ics.fetch_ics(self.base + "/redirect")
        self.assertIn("From web", text)
        gz = ics.fetch_ics(self.base + "/gzip.ics")
        events = ics.expand_ics(gz, CAL, DEC_START, DEC_END, TZ)
        self.assertEqual([e["title"] for e in events], ["Gzipped"])

    def test_fetch_non_200_raises_with_status(self):
        with self.assertRaises(RuntimeError) as cm:
            ics.fetch_ics(self.base + "/missing.ics")
        self.assertIn("404", str(cm.exception))

    def test_fetch_rejects_non_http_url(self):
        with self.assertRaises(ValueError):
            ics.fetch_ics("file:///etc/passwd")


if __name__ == "__main__":
    unittest.main()
