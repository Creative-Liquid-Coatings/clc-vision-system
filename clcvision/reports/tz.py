"""Local time for shift reports, including daylight-saving changes, without extra packages.

Why this module exists: Python's zoneinfo needs the tzdata package on Windows, and the station venv does not have it
(no new packages). Shifts are local wall-clock times ("2nd shift 14:00-22:00"), so the report must know exactly when a
wall-clock time happened in UTC, also on the two days a year when the clocks change (a 22:00-06:00 night shift is
7 hours long in March and 9 hours long in November in America/Indianapolis).

get_tz(name):
* name given (e.g. "America/Indianapolis"): zoneinfo when it works, otherwise the built-in POSIX rule of that zone
  (table ZONES below; the current US / EU rules), otherwise a POSIX TZ string such as "EST5EDT,M3.2.0,M11.1.0".
* no name: the station's own Windows time zone, matched by its name (time.tzname) to a POSIX rule; when the name is
  unknown, the operating system's own conversion (LocalTZ, via time.mktime / time.localtime).
"""
from __future__ import annotations

import datetime as dt
import re
import time
from functools import lru_cache

ZERO = dt.timedelta(0)
HOUR = dt.timedelta(hours=1)
UTC = dt.timezone.utc

_US_E = "EST5EDT,M3.2.0,M11.1.0"
_US_C = "CST6CDT,M3.2.0,M11.1.0"
_US_M = "MST7MDT,M3.2.0,M11.1.0"
_US_P = "PST8PDT,M3.2.0,M11.1.0"
ZONES = {
    "America/Indianapolis": _US_E, "America/Indiana/Indianapolis": _US_E, "America/New_York": _US_E,
    "America/Detroit": _US_E, "America/Toronto": _US_E, "America/Kentucky/Louisville": _US_E,
    "America/Chicago": _US_C, "America/Winnipeg": _US_C, "America/Denver": _US_M, "America/Phoenix": "MST7",
    "America/Los_Angeles": _US_P, "America/Mexico_City": "CST6", "UTC": "UTC0", "Etc/UTC": "UTC0",
    "Europe/London": "GMT0BST,M3.5.0/1,M10.5.0", "Europe/Berlin": "CET-1CEST,M3.5.0,M10.5.0/3",
    "Europe/Paris": "CET-1CEST,M3.5.0,M10.5.0/3", "Asia/Shanghai": "CST-8", "Asia/Kolkata": "IST-5:30",
}
# Windows time zone names (time.tzname[0]) -> POSIX rule
WINDOWS_ZONES = {
    "Eastern Standard Time": _US_E, "US Eastern Standard Time": _US_E, "Central Standard Time": _US_C,
    "Mountain Standard Time": _US_M, "US Mountain Standard Time": "MST7", "Pacific Standard Time": _US_P,
    "GMT Standard Time": "GMT0BST,M3.5.0/1,M10.5.0", "W. Europe Standard Time": "CET-1CEST,M3.5.0,M10.5.0/3",
    "Romance Standard Time": "CET-1CEST,M3.5.0,M10.5.0/3", "UTC": "UTC0", "Coordinated Universal Time": "UTC0",
}

_POSIX = re.compile(r"^(?P<std>[A-Za-z]{3,}|<[^>]+>)(?P<so>[+-]?\d{1,2}(?::\d{2})?)"
                    r"(?:(?P<dst>[A-Za-z]{3,}|<[^>]+>)(?P<do>[+-]?\d{1,2}(?::\d{2})?)?"
                    r",M(?P<sm>\d{1,2})\.(?P<sw>[1-5])\.(?P<sd>[0-6])(?:/(?P<st>\d{1,2}(?::\d{2})?))?"
                    r",M(?P<em>\d{1,2})\.(?P<ew>[1-5])\.(?P<ed>[0-6])(?:/(?P<et>\d{1,2}(?::\d{2})?))?)?$")


def _hours(text: str | None, default: float) -> dt.timedelta:
    if not text:
        return dt.timedelta(hours=default)
    sign = -1 if text.startswith("-") else 1
    h, _, m = text.lstrip("+-").partition(":")
    return sign * dt.timedelta(hours=int(h), minutes=int(m or 0))


def _nth_weekday(year: int, month: int, week: int, weekday_sun0: int) -> dt.date:
    """POSIX Mm.w.d: day d (0 = Sunday) of week w (5 = last) of month m."""
    first = dt.date(year, month, 1)
    want = (weekday_sun0 - 1) % 7                     # Python: Monday = 0
    day = first + dt.timedelta(days=(want - first.weekday()) % 7 + 7 * (week - 1))
    if week == 5:
        while day.month != month:
            day -= dt.timedelta(days=7)
    return day


class PosixTZ(dt.tzinfo):
    """A POSIX TZ rule (std offset, optional DST with Mm.w.d start/end rules) as a PEP 495 tzinfo.

    utcoffset() of a wall-clock time follows PEP 495: in the repeated hour of the autumn change fold=0 is the first
    (daylight) pass and fold=1 the second (standard) pass; in the skipped hour of the spring change fold=0 uses the
    offset before the change, so 02:30 on that day means 03:30 daylight time.
    """

    def __init__(self, rule: str, key: str = "") -> None:
        m = _POSIX.match(rule.strip())
        if not m:
            raise ValueError(f"not a POSIX TZ rule: {rule!r}")
        self.rule, self.key = rule.strip(), key or rule.strip()
        self.std_name, self.dst_name = m["std"].strip("<>"), (m["dst"] or "").strip("<>")
        self.std = -_hours(m["so"], 0)                       # POSIX offsets are west-positive
        self.has_dst = bool(m["dst"])
        self.dst_off = -_hours(m["do"], 0) if m["do"] else self.std + HOUR
        self._cache: dict[int, tuple[dt.datetime, dt.datetime]] = {}
        if self.has_dst:
            self._start = (int(m["sm"]), int(m["sw"]), int(m["sd"]), _hours(m["st"], 2))
            self._end = (int(m["em"]), int(m["ew"]), int(m["ed"]), _hours(m["et"], 2))

    def __repr__(self) -> str:
        return f"PosixTZ({self.rule!r}, key={self.key!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, PosixTZ) and other.rule == self.rule

    def __hash__(self) -> int:
        return hash(self.rule)

    def transitions(self, year: int) -> tuple[dt.datetime, dt.datetime]:
        """(start, end) of daylight time in 'year' as naive LOCAL wall times (start in std time, end in dst time)."""
        got = self._cache.get(year)
        if got is None:
            sm, sw, sd, st = self._start
            em, ew, ed, et = self._end
            got = (dt.datetime.combine(_nth_weekday(year, sm, sw, sd), dt.time()) + st,
                   dt.datetime.combine(_nth_weekday(year, em, ew, ed), dt.time()) + et)
            self._cache[year] = got
        return got

    def _is_dst_wall(self, wall: dt.datetime, fold: int) -> bool:
        if not self.has_dst:
            return False
        start, end = self.transitions(wall.year)
        gap = self.dst_off - self.std                        # usually one hour
        if start <= wall < start + gap:                      # skipped hour: fold=0 -> offset before the change
            return fold == 1
        if end - gap <= wall < end:                          # repeated hour: fold=0 -> first (daylight) pass
            return fold == 0
        if start < end:
            return start <= wall < end
        return not (end <= wall < start)                     # southern hemisphere rules

    def utcoffset(self, d: dt.datetime | None) -> dt.timedelta:
        if d is None:
            return self.std
        return self.dst_off if self._is_dst_wall(d.replace(tzinfo=None), d.fold) else self.std

    def dst(self, d: dt.datetime | None) -> dt.timedelta:
        return (self.dst_off - self.std) if d is not None and self.utcoffset(d) != self.std else ZERO

    def tzname(self, d: dt.datetime | None) -> str:
        return self.dst_name if d is not None and self.utcoffset(d) != self.std else self.std_name

    def fromutc(self, d: dt.datetime) -> dt.datetime:
        naive = d.replace(tzinfo=None)
        if not self.has_dst:
            return (naive + self.std).replace(tzinfo=self)
        start, end = self.transitions((naive + self.std).year)
        start_utc, end_utc = start - self.std, end - self.dst_off
        in_dst = (start_utc <= naive < end_utc) if start_utc < end_utc else not (end_utc <= naive < start_utc)
        wall = naive + (self.dst_off if in_dst else self.std)
        gap = self.dst_off - self.std
        fold = 1 if (not in_dst and end - gap <= wall < end) else 0     # second pass of the repeated hour
        return wall.replace(tzinfo=self, fold=fold)


class LocalTZ(dt.tzinfo):
    """The operating system's own local time (fallback when its zone name is not in WINDOWS_ZONES)."""

    key = "system"

    def __repr__(self) -> str:
        return "LocalTZ()"

    def utcoffset(self, d: dt.datetime | None) -> dt.timedelta:
        if d is None:
            return dt.timedelta(seconds=-time.timezone)
        tt = (d.year, d.month, d.day, d.hour, d.minute, d.second, d.weekday(), 0, -1)
        try:
            stamp = time.mktime(tt)
        except (OverflowError, ValueError):
            return dt.timedelta(seconds=-time.timezone)
        return dt.timedelta(seconds=time.localtime(stamp).tm_gmtoff)

    def dst(self, d: dt.datetime | None) -> dt.timedelta:
        return self.utcoffset(d) - dt.timedelta(seconds=-time.timezone)

    def tzname(self, d: dt.datetime | None) -> str:
        return time.tzname[1 if self.dst(d) else 0]

    def fromutc(self, d: dt.datetime) -> dt.datetime:
        stamp = (d.replace(tzinfo=UTC) - dt.datetime(1970, 1, 1, tzinfo=UTC)).total_seconds()
        lt = time.localtime(stamp)
        return dt.datetime(*lt[:6], d.microsecond, tzinfo=self)


@lru_cache(maxsize=16)
def get_tz(name: str | None = None) -> dt.tzinfo:
    """Time zone by IANA name / POSIX rule, or the station's local zone (see the module docstring)."""
    name = (name or "").strip()
    if name:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001 - no tzdata on Windows: use the built-in rule
            pass
        if name in ZONES:
            return PosixTZ(ZONES[name], key=name)
        return PosixTZ(name)                                 # raises ValueError for an unknown name
    rule = WINDOWS_ZONES.get(time.tzname[0])
    if rule:
        return PosixTZ(rule, key=time.tzname[0])
    return LocalTZ()


def tz_label(tz: dt.tzinfo) -> str:
    return str(getattr(tz, "key", "") or tz)


def valid_tz_name(name: str) -> bool:
    try:
        get_tz(name)
        return True
    except (ValueError, KeyError):
        return False


def localize(day: dt.date, wall: dt.time, tz: dt.tzinfo) -> dt.datetime:
    """Aware datetime of a local wall-clock time on a day (fold=0: in a repeated hour the first pass)."""
    return dt.datetime.combine(day, wall).replace(tzinfo=tz)


def to_local(t: dt.datetime, tz: dt.tzinfo) -> dt.datetime:
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return t.astimezone(tz)
