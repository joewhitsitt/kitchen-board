#!/usr/bin/env python3
"""Minimal RFC 5545 iCalendar reader for the kitchen board.

Lets a calendar entry in config.json point at a calendar's secret .ics URL
instead of the Google Calendar API: no Google Cloud project needed. Parses
VEVENTs, expands the common RRULE subset and returns event dicts shaped like
server.parse_event(). Standard library only.
"""

import gzip
import hashlib
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

MAX_PERIODS = 5000  # safety cap on recurrence periods per event

WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_DT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?(Z)?$")
_DUR_RE = re.compile(
    r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$"
)
_BYDAY_RE = re.compile(r"^([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)$")


# ------------------------------------------------------------------ fetching

def fetch_ics(url, timeout=20):
    """GET an .ics feed and return its text (utf-8, errors replaced).

    Raises RuntimeError with the HTTP status on failure. Error text names
    only the host, never the secret path/token in the URL.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("ICS URL must be http(s)")
    label = parts.netloc
    req = urllib.request.Request(url, headers={
        "User-Agent": "kitchen-board/1.0",
        "Accept": "text/calendar",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise RuntimeError(f"ICS feed {label} returned HTTP {status}")
            raw = resp.read()
            headers = getattr(resp, "headers", None)
            encoding = (headers.get("Content-Encoding") or "").lower() if headers else ""
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"ICS feed {label} returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"ICS feed {label} unreachable: {exc.reason}") from exc
    if "gzip" in encoding:
        try:
            raw = gzip.decompress(raw)
        except OSError as exc:
            raise RuntimeError(f"ICS feed {label} bad gzip body: {exc}") from exc
    return raw.decode("utf-8", errors="replace")


# ------------------------------------------------------------------ parsing

def _unfold(text):
    text = (text or "").lstrip("\ufeff")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n[ \t]", "", text)


def _split_unquoted(s, sep):
    out, cur, quoted = [], [], False
    for ch in s:
        if ch == '"':
            quoted = not quoted
            cur.append(ch)
        elif ch == sep and not quoted:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def _parse_content_line(line):
    quoted = False
    colon = -1
    for i, ch in enumerate(line):
        if ch == '"':
            quoted = not quoted
        elif ch == ":" and not quoted:
            colon = i
            break
    if colon < 0:
        return None
    left, value = line[:colon], line[colon + 1:]
    parts = _split_unquoted(left, ";")
    name = parts[0].strip().upper()
    if not name or not re.match(r"^[A-Z0-9-]+$", name):
        return None
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _parse_vevents(text):
    """Return a list of raw VEVENT property maps: name -> [(value, params)]."""
    events = []
    stack = []
    cur = None
    for raw in _unfold(text).split("\n"):
        if not raw.strip():
            continue
        parsed = _parse_content_line(raw)
        if parsed is None:
            continue
        name, params, value = parsed
        if name == "BEGIN":
            comp = value.strip().upper()
            if comp == "VEVENT" and cur is None:
                cur = {}
            stack.append(comp)
            continue
        if name == "END":
            comp = value.strip().upper()
            if stack:
                stack.pop()
            if comp == "VEVENT" and cur is not None:
                events.append(cur)
                cur = None
            continue
        if cur is not None and stack and stack[-1] == "VEVENT":
            cur.setdefault(name, []).append((value, params))
    return events


def _get1(props, name):
    entries = props.get(name) or []
    if not entries:
        return None, {}
    return entries[0]


def _unescape(value):
    def repl(m):
        ch = m.group(1)
        if ch in ("n", "N"):
            return "\n"
        return ch
    return re.sub(r"\\([\\,;nN])", repl, value or "")


def _parse_dt(value, params, tz):
    """Parse an iCalendar DATE or DATE-TIME -> (value, is_date)."""
    value = (value or "").strip()
    params = params or {}
    if not value:
        raise ValueError("empty date")
    m = _DATE_RE.match(value)
    if params.get("VALUE", "").upper() == "DATE" or (m and "T" not in value):
        if not m:
            raise ValueError(f"bad date {value!r}")
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), True
    m = _DT_RE.match(value)
    if not m:
        raise ValueError(f"bad datetime {value!r}")
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    h, mi = int(m.group(4)), int(m.group(5))
    se = int(m.group(6) or 0)
    if m.group(7):
        tzi = timezone.utc
    elif params.get("TZID"):
        try:
            tzi = ZoneInfo(params["TZID"].strip('"'))
        except Exception:
            tzi = timezone.utc
    else:
        tzi = tz
    return datetime(y, mo, d, h, mi, se, tzinfo=tzi), False


def _parse_duration(value):
    m = _DUR_RE.match((value or "").strip().upper())
    if not m:
        raise ValueError(f"bad duration {value!r}")
    sign = -1 if m.group(1) == "-" else 1
    weeks = int(m.group(2) or 0)
    days = int(m.group(3) or 0)
    hours = int(m.group(4) or 0)
    minutes = int(m.group(5) or 0)
    seconds = int(m.group(6) or 0)
    delta = timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)
    return sign * delta


def _parse_rrule(value):
    out = {}
    for part in (value or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().upper()] = v.strip()
    return out


def _parse_int_list(value):
    out = []
    for tok in (value or "").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            out.append(int(tok))
        except ValueError:
            pass
    return out


def _parse_byday(value):
    out = []
    for tok in (value or "").split(","):
        m = _BYDAY_RE.match(tok.strip().upper())
        if not m:
            continue
        ordinal = int(m.group(1)) if m.group(1) else None
        if ordinal == 0:
            ordinal = None
        out.append((ordinal, WEEKDAYS[m.group(2)]))
    return out


def _days_in_month(y, m):
    if m == 12:
        return 31
    return (date(y, m + 1, 1) - date(y, m, 1)).days


def _safe_date(y, m, d):
    if 1 <= m <= 12 and 1 <= d <= _days_in_month(y, m):
        return date(y, m, d)
    return None


def _month_candidates(y, m, byday, bymonthday, default_day):
    last = _days_in_month(y, m)
    days = set()
    if bymonthday:
        for md in bymonthday:
            d = md if md > 0 else last + 1 + md
            if 1 <= d <= last:
                days.add(d)
        if byday:
            allowed = {wd for _, wd in byday}
            days = {d for d in days if date(y, m, d).weekday() in allowed}
        return [date(y, m, d) for d in sorted(days)]
    if byday:
        for ordinal, wd in byday:
            matches = [d for d in range(1, last + 1) if date(y, m, d).weekday() == wd]
            if ordinal is None:
                days.update(matches)
            else:
                idx = ordinal - 1 if ordinal > 0 else len(matches) + ordinal
                if 0 <= idx < len(matches):
                    days.add(matches[idx])
        return [date(y, m, d) for d in sorted(days)]
    if default_day and 1 <= default_day <= last:
        return [date(y, m, default_day)]
    return []


# ------------------------------------------------------------ recurrence

def _recur_starts(dtstart, is_date, rrule_val, tz, window_start_dt, window_end_dt, lookback_days):
    """Yield occurrence starts (date or aware datetime) for an RRULE."""
    rrule = _parse_rrule(rrule_val)
    freq = rrule.get("FREQ", "").upper()
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        yield dtstart
        return
    try:
        interval = max(1, int(rrule.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    count = None
    if "COUNT" in rrule:
        try:
            count = max(1, int(rrule["COUNT"]))
        except ValueError:
            count = None
    until_val, until_is_date = None, False
    if rrule.get("UNTIL"):
        try:
            until_val, until_is_date = _parse_dt(rrule["UNTIL"], {}, tz)
        except ValueError:
            until_val, until_is_date = None, False

    byday = _parse_byday(rrule.get("BYDAY", ""))
    bymonthday = _parse_int_list(rrule.get("BYMONTHDAY", ""))
    bymonth = _parse_int_list(rrule.get("BYMONTH", ""))
    bysetpos = _parse_int_list(rrule.get("BYSETPOS", ""))
    wkst = WEEKDAYS.get(rrule.get("WKST", "MO").upper(), 0)

    anchor = dtstart if is_date else dtstart.date()
    time_part = None if is_date else dtstart.timetz()
    max_date = window_end_dt.date()

    if count is None:
        min_date = window_start_dt.date() - timedelta(days=lookback_days + 1)
        if freq == "DAILY":
            k_start = max(0, (min_date - anchor).days // interval)
        elif freq == "WEEKLY":
            week0 = anchor - timedelta(days=(anchor.weekday() - wkst) % 7)
            k_start = max(0, (min_date - week0).days // (7 * interval))
        elif freq == "MONTHLY":
            months = (min_date.year - anchor.year) * 12 + (min_date.month - anchor.month)
            k_start = max(0, months // interval)
        else:  # YEARLY
            k_start = max(0, (min_date.year - anchor.year) // interval)
    else:
        k_start = 0

    yielded = 0
    for k in range(k_start, k_start + MAX_PERIODS):
        # Period anchor date (used both to generate candidates and to stop).
        if freq == "DAILY":
            period_start = anchor + timedelta(days=k * interval)
            cands = [period_start]
            if bymonth and period_start.month not in bymonth:
                cands = []
            if bymonthday:
                last = _days_in_month(period_start.year, period_start.month)
                allowed = {md if md > 0 else last + 1 + md for md in bymonthday}
                if period_start.day not in allowed:
                    cands = []
            if byday and period_start.weekday() not in {wd for _, wd in byday}:
                cands = []
        elif freq == "WEEKLY":
            week0 = anchor - timedelta(days=(anchor.weekday() - wkst) % 7)
            period_start = week0 + timedelta(days=k * interval * 7)
            target_wd = {wd for _, wd in byday} if byday else {anchor.weekday()}
            cands = []
            for offset in range(7):
                d = period_start + timedelta(days=offset)
                if d.weekday() not in target_wd:
                    continue
                if bymonth and d.month not in bymonth:
                    continue
                if bymonthday:
                    last = _days_in_month(d.year, d.month)
                    allowed = {md if md > 0 else last + 1 + md for md in bymonthday}
                    if d.day not in allowed:
                        continue
                cands.append(d)
        elif freq == "MONTHLY":
            midx = anchor.year * 12 + (anchor.month - 1) + k * interval
            y, m = divmod(midx, 12)
            m += 1
            period_start = date(y, m, 1)
            if bymonth and m not in bymonth:
                cands = []
            else:
                cands = _month_candidates(y, m, byday, bymonthday, anchor.day)
        else:  # YEARLY
            y = anchor.year + k * interval
            period_start = date(y, 1, 1)
            cands = []
            months = bymonth or [anchor.month]
            if byday and not bymonth and not bymonthday and any(o is not None for o, _ in byday):
                year_days = set()
                first = date(y, 1, 1)
                ydays = [first + timedelta(days=i)
                         for i in range((date(y, 12, 31) - first).days + 1)]
                for ordinal, wd in byday:
                    matches = [d for d in ydays if d.weekday() == wd]
                    if ordinal is None:
                        year_days.update(matches)
                    else:
                        idx = ordinal - 1 if ordinal > 0 else len(matches) + ordinal
                        if 0 <= idx < len(matches):
                            year_days.add(matches[idx])
                cands = sorted(year_days)
            else:
                for m in months:
                    if not 1 <= m <= 12:
                        continue
                    cands.extend(_month_candidates(y, m, byday, bymonthday, anchor.day))
                cands.sort()

        if period_start > max_date:
            break

        if bysetpos and cands:
            picked = set()
            for pos in bysetpos:
                idx = pos - 1 if pos > 0 else len(cands) + pos
                if 0 <= idx < len(cands):
                    picked.add(cands[idx])
            cands = sorted(picked)

        for cand_date in cands:
            if cand_date < anchor:
                continue
            if is_date:
                occ = cand_date
                if until_val is not None:
                    if until_is_date and cand_date > until_val:
                        return
                    if not until_is_date:
                        until_local = until_val.astimezone(tz).date() \
                            if until_val.tzinfo is not None else until_val.date()
                        if cand_date > until_local:
                            return
            else:
                assert time_part is not None
                occ = datetime.combine(cand_date, time_part)
                if until_val is not None:
                    if until_is_date:
                        if occ.date() > until_val:
                            return
                    elif occ > until_val:
                        return
            yield occ
            yielded += 1
            if count is not None and yielded >= count:
                return


# ------------------------------------------------------------ event assembly

def _norm_key(value, is_date):
    if is_date:
        return ("d", value.isoformat())
    return ("t", value.astimezone(timezone.utc).isoformat())


def _event_shape(calendar_id, event_id, title, start, end, is_date, tz):
    base = {"id": event_id, "calendarId": calendar_id, "title": title}
    if is_date:
        base.update({
            "start": start.isoformat(),
            "end": end.isoformat(),
            "allDay": True,
            "date": start.isoformat(),
        })
        return base
    s_local = start.astimezone(tz)
    e_local = end.astimezone(tz)
    base.update({
        "start": s_local.isoformat(timespec="seconds"),
        "end": e_local.isoformat(timespec="seconds"),
        "allDay": False,
        "date": s_local.date().isoformat(),
    })
    return base


def _event_timing(props, tz):
    """Return (start, end, is_date, duration) for a VEVENT, or raise."""
    raw_start, sp = _get1(props, "DTSTART")
    if raw_start is None:
        raise ValueError("missing DTSTART")
    start, is_date = _parse_dt(raw_start, sp, tz)
    end = None
    raw_end, ep = _get1(props, "DTEND")
    if raw_end is not None:
        end_val, end_is_date = _parse_dt(raw_end, ep, tz)
        if is_date:
            if end_is_date:
                end = end_val
            else:
                end = end_val.date()
        else:
            if end_is_date:
                end = datetime.combine(end_val, time(0, 0), tzinfo=start.tzinfo)
            else:
                end = end_val
    if end is None:
        raw_dur, dp = _get1(props, "DURATION")
        if raw_dur is not None:
            try:
                delta = _parse_duration(raw_dur)
                end = start + (timedelta(days=delta.days) if is_date else delta)
            except ValueError:
                end = None
    if is_date:
        if end is None or end <= start:
            end = start + timedelta(days=1)
        duration = end - start
    else:
        if end is None or end <= start:
            end = start + timedelta(hours=1)
        duration = end - start
    return start, end, is_date, duration


def _iter_prop_values(props, name, tz):
    out = []
    for value, params in props.get(name) or []:
        for tok in (value or "").split(","):
            tok = tok.strip()
            if not tok:
                continue
            try:
                out.append(_parse_dt(tok, params, tz))
            except ValueError:
                continue
    return out


def expand_ics(text, calendar, start_dt, end_dt, tz):
    """Expand VEVENTs in an ICS document within [start_dt, end_dt).

    calendar is the config entry ({"id", "name", "color", ...}); tz is the
    board's ZoneInfo. Returns event dicts shaped like server.parse_event().
    Malformed events are skipped; bad input yields [].
    """
    cal_id = (calendar or {}).get("id", "")
    window_start_date = start_dt.date()
    window_end_date = end_dt.date()
    raw_events = _parse_vevents(text or "")

    overrides = {}
    for props in raw_events:
        try:
            raw_rid, rid_params = _get1(props, "RECURRENCE-ID")
            uid, _ = _get1(props, "UID")
            uid = (uid or "").strip()
            if raw_rid is not None:
                rv, r_is_date = _parse_dt(raw_rid, rid_params, tz)
                overrides.setdefault(uid, {})[_norm_key(rv, r_is_date)] = props
        except Exception:
            continue

    emitted = []
    used_ids = set()

    def unique_id(base_id):
        eid = base_id
        n = 2
        while eid in used_ids:
            eid = f"{base_id}-{n}"
            n += 1
        used_ids.add(eid)
        return eid

    def make_base_uid(props, timing_start, raw_summary):
        uid, _ = _get1(props, "UID")
        uid = (uid or "").strip()
        if uid:
            return uid
        h = hashlib.sha1(f"{raw_summary}|{timing_start}".encode("utf-8")).hexdigest()[:16]
        return "ics-" + h

    def stamp(start, is_date, tz):
        if is_date:
            return start.strftime("%Y%m%d")
        return start.astimezone(tz).strftime("%Y%m%dT%H%M%S")

    def overlaps(occ_start, occ_end, is_date):
        if is_date:
            return occ_start < window_end_date and occ_end > window_start_date
        return occ_end > start_dt and occ_start < end_dt

    def build_event(props, occ_start, duration, is_date, base_uid, event_id, title):
        occ_end = occ_start + duration
        if not overlaps(occ_start, occ_end, is_date):
            return None
        ev = _event_shape(cal_id, unique_id(event_id), title, occ_start, occ_end, is_date, tz)
        return ev

    # --- masters (and single events)
    for props in raw_events:
        raw_rid, _ = _get1(props, "RECURRENCE-ID")
        if raw_rid is not None:
            continue
        try:
            status, _ = _get1(props, "STATUS")
            if (status or "").strip().upper() == "CANCELLED":
                continue
            start, end, is_date, duration = _event_timing(props, tz)
            raw_summary, _ = _get1(props, "SUMMARY")
            title = _unescape(raw_summary).strip() if raw_summary is not None else ""
            title = title or "(no title)"
            uid_raw, _ = _get1(props, "UID")
            uid_raw = (uid_raw or "").strip()
            base_uid = make_base_uid(props, start, raw_summary or "")

            rrule_val, _ = _get1(props, "RRULE")
            exdates = set()
            for val, _is_date in _iter_prop_values(props, "EXDATE", tz):
                exdates.add(_norm_key(val, _is_date))
            rdates = _iter_prop_values(props, "RDATE", tz)

            if is_date:
                lookback_days = max(0, duration.days) + 1
            else:
                lookback_days = max(0, int(duration.total_seconds() // 86400)) + 1

            if rrule_val:
                starts = list(_recur_starts(start, is_date, rrule_val, tz,
                                           start_dt, end_dt, lookback_days))
                starts.extend(v for v, _ in rdates if is_date == _is_date_of(v))
                starts.sort()
                recurring = True
            else:
                starts = [start]
                starts.extend(v for v, _ in rdates)
                recurring = False

            uid_overrides = overrides.get(uid_raw, {}) if uid_raw else {}
            for occ_start in starts:
                try:
                    key = _norm_key(occ_start, is_date)
                except Exception:
                    key = None
                if key in uid_overrides:
                    continue  # replaced by the override event
                if key in exdates:
                    continue
                if recurring or rdates:
                    event_id = f"{base_uid}#{stamp(occ_start, is_date, tz)}"
                else:
                    event_id = base_uid
                ev = build_event(props, occ_start, duration, is_date, base_uid, event_id, title)
                if ev is not None:
                    emitted.append(ev)
        except Exception:
            continue

    # --- overrides (moved/single modified occurrences)
    for uid, moves in overrides.items():
        for key, props in moves.items():
            try:
                status, _ = _get1(props, "STATUS")
                if (status or "").strip().upper() == "CANCELLED":
                    continue
                start, end, is_date, duration = _event_timing(props, tz)
                raw_summary, _ = _get1(props, "SUMMARY")
                title = _unescape(raw_summary).strip() if raw_summary is not None else ""
                title = title or "(no title)"
                base_uid = uid or make_base_uid(props, start, raw_summary or "")
                event_id = f"{base_uid}#{stamp(start, is_date, tz)}"
                ev = build_event(props, start, duration, is_date, base_uid, event_id, title)
                if ev is not None:
                    emitted.append(ev)
            except Exception:
                continue

    emitted.sort(key=lambda e: (e["date"], not e["allDay"], e["start"], e["title"]))
    return emitted


def _is_date_of(value):
    return not isinstance(value, datetime)
