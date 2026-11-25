"""Shifts and report periods (data_dir/reports/shifts.json).

A shift is a local wall-clock window: "1st" 06:00-14:00, "2nd" 14:00-22:00, "3rd" 22:00-06:00 by default. A shift
whose end is not after its start runs past midnight; it belongs to the date it STARTS on (the 3rd shift of
2026-11-24 runs from 22:00 on the 24th to 06:00 on the 25th). Windows are computed in local time and converted to UTC
once (tz.py), so a shift on a daylight-saving day is as long as the clock says (7 or 9 hours for a 22:00-06:00 shift).

Every aware datetime this module returns is in UTC: Python compares two datetimes that share a tzinfo by their wall
clock only, which is wrong in the repeated autumn hour.

The same file holds the automatic report settings: auto (on/off), keep_days (90), extra_folder (copy every saved
report there as well, e.g. a network share), pdf (also print a PDF when the browser is installed), timezone ("" = the
station's own).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .tz import UTC, get_tz, localize, tz_label, valid_tz_name

SHIFTS_FILE = "shifts.json"
DEFAULT_SHIFTS = [
    {"id": "1st", "name": "1st shift", "start": "06:00", "end": "14:00"},
    {"id": "2nd", "name": "2nd shift", "start": "14:00", "end": "22:00"},
    {"id": "3rd", "name": "3rd shift", "start": "22:00", "end": "06:00"},
]
DEFAULT_SETTINGS = {"auto": True, "keep_days": 90, "extra_folder": "", "pdf": True, "timezone": ""}
PERIODS = ("this_shift", "last_shift", "today", "yesterday", "this_week", "last_7_days", "custom")
PERIOD_LABELS = {"this_shift": "This shift", "last_shift": "Last shift", "today": "Today", "yesterday": "Yesterday",
                 "this_week": "This week", "last_7_days": "Last 7 days", "custom": "Custom"}
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$")
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_lock = threading.RLock()


class ShiftError(ValueError):
    """Invalid shift settings; message and action are shown to the user."""

    def __init__(self, message: str, action: str = "Correct the shift times and save again.") -> None:
        super().__init__(message)
        self.message, self.action = message, action


@dataclass(frozen=True)
class Shift:
    id: str
    name: str
    start: dt.time
    end: dt.time

    @property
    def overnight(self) -> bool:
        return self.end <= self.start

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "start": self.start.strftime("%H:%M"),
                "end": self.end.strftime("%H:%M"), "overnight": self.overnight}


@dataclass(frozen=True)
class Window:
    """One concrete shift (or period): [start, end) in UTC."""
    key: str
    label: str
    start: dt.datetime
    end: dt.datetime
    shift: Shift | None = None
    day: dt.date | None = None          # the date a shift starts on

    def to_dict(self, tz: dt.tzinfo) -> dict[str, Any]:
        ls, le = self.start.astimezone(tz), self.end.astimezone(tz)
        return {"key": self.key, "label": self.label, "start": self.start.isoformat(timespec="seconds"),
                "end": self.end.isoformat(timespec="seconds"), "start_local": ls.isoformat(timespec="minutes"),
                "end_local": le.isoformat(timespec="minutes"),
                "hours": round((self.end - self.start).total_seconds() / 3600.0, 3),
                "shift": self.shift.to_dict() if self.shift else None,
                "day": self.day.isoformat() if self.day else None}


def _hhmm(value: Any, what: str) -> dt.time:
    text = str(value or "").strip()
    m = _HHMM.match(text)
    if not m:
        raise ShiftError(f"{what} '{text}' is not a time.", "Use 24-hour HH:MM, for example 06:00 or 22:00.")
    return dt.time(int(m.group(1)), int(m.group(2)))


class ShiftConfig:
    """Shifts + automatic report settings for one data folder."""

    def __init__(self, shifts: list[Shift], settings: dict[str, Any]) -> None:
        self.shifts = shifts
        self.settings = {**DEFAULT_SETTINGS, **settings}

    # ---------------------------------------------------------------- load / save
    @classmethod
    def default(cls) -> "ShiftConfig":
        return cls.from_dict({"shifts": DEFAULT_SHIFTS, **DEFAULT_SETTINGS})

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ShiftConfig":
        """Validate (raises ShiftError with a plain message)."""
        raw = data.get("shifts")
        if not isinstance(raw, list) or not raw:
            raise ShiftError("At least one shift is needed.", "Add a shift with a name, a start and an end time.")
        if len(raw) > 6:
            raise ShiftError("At most 6 shifts are allowed.", "Remove a shift.")
        shifts: list[Shift] = []
        for i, s in enumerate(raw, 1):
            if not isinstance(s, dict):
                raise ShiftError(f"Shift {i} is not valid.")
            name = str(s.get("name") or "").strip()
            sid = str(s.get("id") or "").strip() or re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")[:16]
            if not name or len(name) > 40 or any(ord(c) < 32 for c in name):
                raise ShiftError(f"Shift {i} needs a name (up to 40 characters).")
            if not _ID.match(sid):
                raise ShiftError(f"Shift id '{sid}' is not valid.", "Use letters, digits, '-' or '_' (up to 16).")
            start, end = _hhmm(s.get("start"), f"Start of {name}"), _hhmm(s.get("end"), f"End of {name}")
            shifts.append(Shift(sid, name, start, end))
        ids = [s.id.lower() for s in shifts]
        if len(set(ids)) != len(ids):
            raise ShiftError("Two shifts have the same id.", "Give every shift its own short id (1st, 2nd, 3rd).")
        # overlap check on a two-day minute axis (a shift past midnight continues into the next day)
        spans = []
        for s in shifts:
            a = s.start.hour * 60 + s.start.minute
            b = s.end.hour * 60 + s.end.minute
            b = b + 1440 if b <= a else b
            spans += [(a + k * 1440, b + k * 1440, s) for k in (-1, 0, 1)]
        spans.sort(key=lambda x: (x[0], x[1]))
        for i, (a1, b1, s1) in enumerate(spans):
            for a2, b2, s2 in spans[i + 1:]:
                if a2 >= b1:
                    break
                if s1 is not s2 or b1 - a1 > 1440:
                    raise ShiftError(f"{s1.name} and {s2.name} overlap.", "Shifts may touch (one ends when the "
                                     "next starts) but not overlap.")
        settings = {k: data.get(k, v) for k, v in DEFAULT_SETTINGS.items()}
        try:
            settings["keep_days"] = int(settings["keep_days"])
        except (TypeError, ValueError) as exc:
            raise ShiftError("Keep reports for: not a number of days.", "Enter a number from 7 to 3650.") from exc
        if not 7 <= settings["keep_days"] <= 3650:
            raise ShiftError("Keep reports for 7 to 3650 days.", "Enter a number from 7 to 3650.")
        settings["auto"] = bool(settings["auto"])
        settings["pdf"] = bool(settings["pdf"])
        folder = str(settings["extra_folder"] or "").strip()
        if len(folder) > 260 or any(ord(c) < 32 for c in folder):
            raise ShiftError("The extra folder path is not valid.", "Enter a folder such as \\\\server\\share\\vision.")
        if folder and not (os.path.isabs(folder) or folder.startswith("\\\\")):
            raise ShiftError("The extra folder must be a full path.", "For example D:\\Reports or "
                             "\\\\server\\share\\vision (a network share).")
        settings["extra_folder"] = folder
        tzname = str(settings["timezone"] or "").strip()
        if tzname and not valid_tz_name(tzname):
            raise ShiftError(f"Unknown time zone '{tzname}'.", "Leave it empty (the station's own time zone) or use a "
                             "name such as America/Indianapolis.")
        settings["timezone"] = tzname
        return cls(shifts, settings)

    def to_dict(self) -> dict[str, Any]:
        return {"shifts": [{k: v for k, v in s.to_dict().items() if k != "overnight"} for s in self.shifts],
                **self.settings}

    @classmethod
    def load(cls, folder: Path) -> "ShiftConfig":
        path = Path(folder) / SHIFTS_FILE
        with _lock:
            if not path.exists():
                return cls.default()
            try:
                return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                return cls.default()        # a broken file must not stop reports; the page shows the defaults

    def save(self, folder: Path) -> None:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / SHIFTS_FILE
        tmp = path.with_suffix(".tmp")
        with _lock:
            tmp.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
            os.replace(tmp, path)

    # ---------------------------------------------------------------- time
    @property
    def tz(self) -> dt.tzinfo:
        return get_tz(self.settings.get("timezone") or None)

    @property
    def tz_name(self) -> str:
        return tz_label(self.tz)

    def shift(self, sid: str) -> Shift | None:
        return next((s for s in self.shifts if s.id == sid), None)

    def window(self, shift: Shift, day: dt.date) -> Window:
        tz = self.tz
        start = localize(day, shift.start, tz).astimezone(UTC)
        end_day = day + dt.timedelta(days=1) if shift.overnight else day
        end = localize(end_day, shift.end, tz).astimezone(UTC)
        label = f"{shift.name} {day.isoformat()} {shift.start.strftime('%H:%M')}-{shift.end.strftime('%H:%M')}"
        return Window(f"shift:{day.isoformat()}:{shift.id}", label, start, end, shift, day)

    def windows_between(self, t0: dt.datetime, t1: dt.datetime) -> list[Window]:
        """Every shift window that overlaps [t0, t1), oldest first."""
        tz = self.tz
        d0 = t0.astimezone(tz).date() - dt.timedelta(days=1)
        d1 = t1.astimezone(tz).date()
        out = []
        day = d0
        while day <= d1:
            for s in self.shifts:
                w = self.window(s, day)
                if w.end > t0 and w.start < t1:
                    out.append(w)
            day += dt.timedelta(days=1)
        return sorted(out, key=lambda w: w.start)

    def current_shift(self, now: dt.datetime) -> Window | None:
        now = now.astimezone(UTC)
        return next((w for w in self.windows_between(now - dt.timedelta(days=1), now + dt.timedelta(seconds=1))
                     if w.start <= now < w.end), None)

    def last_shift(self, now: dt.datetime) -> Window | None:
        """The newest shift that has ended at 'now'."""
        now = now.astimezone(UTC)
        ended = [w for w in self.windows_between(now - dt.timedelta(days=3), now) if w.end <= now]
        return ended[-1] if ended else None

    def ended_between(self, t0: dt.datetime, t1: dt.datetime) -> list[Window]:
        """Shifts whose end lies in (t0, t1]: what the automatic report writer still owes."""
        return [w for w in self.windows_between(t0 - dt.timedelta(days=2), t1) if t0 < w.end <= t1]

    def period(self, key: str, now: dt.datetime, since: str | None = None, until: str | None = None) -> Window:
        """Resolve a period name to a UTC window (ShiftError for an unknown name or a bad custom range)."""
        now = now.astimezone(UTC)
        tz = self.tz
        today = now.astimezone(tz).date()
        midnight = lambda d: localize(d, dt.time(), tz).astimezone(UTC)  # noqa: E731
        if key == "this_shift":
            w = self.current_shift(now)
            if w is None:                       # between shifts: show the shift that ended last
                last = self.last_shift(now)
                if last is None:
                    raise ShiftError("No shift is defined around this time.", "Check the shift times.")
                return Window("this_shift", "Between shifts - last shift: " + last.label, last.start, last.end,
                              last.shift, last.day)
            return Window("this_shift", "This shift: " + w.label, w.start, w.end, w.shift, w.day)
        if key == "last_shift":
            cur = self.current_shift(now)
            w = self.last_shift(cur.start if cur else now)
            if w is None:
                raise ShiftError("No previous shift found.", "Check the shift times.")
            return Window("last_shift", "Last shift: " + w.label, w.start, w.end, w.shift, w.day)
        if key == "today":
            return Window("today", "Today " + today.isoformat(), midnight(today), midnight(today + dt.timedelta(days=1)))
        if key == "yesterday":
            y = today - dt.timedelta(days=1)
            return Window("yesterday", "Yesterday " + y.isoformat(), midnight(y), midnight(today))
        if key == "this_week":
            monday = today - dt.timedelta(days=today.weekday())
            return Window("this_week", "This week from Monday " + monday.isoformat(), midnight(monday),
                          midnight(monday + dt.timedelta(days=7)))
        if key == "last_7_days":
            return Window("last_7_days", "Last 7 days", now - dt.timedelta(days=7), now)
        if key == "custom":
            a, b = _local_input(since, tz, "From"), _local_input(until, tz, "To")
            if a is None or b is None:
                raise ShiftError("A custom period needs a start and an end.", "Pick both From and To.")
            if b <= a:
                raise ShiftError("The end of the period is before its start.", "Pick a To time after the From time.")
            if b - a > dt.timedelta(days=400):
                raise ShiftError("The period is longer than 400 days.", "Pick a shorter period.")
            la, lb = a.astimezone(tz), b.astimezone(tz)
            return Window("custom", f"{la:%Y-%m-%d %H:%M} to {lb:%Y-%m-%d %H:%M}", a, b)
        raise ShiftError(f"Unknown period '{key}'.", "Use one of: " + ", ".join(PERIODS) + ".")


def _local_input(value: str | None, tz: dt.tzinfo, what: str) -> dt.datetime | None:
    """'2026-11-25T14:00' (local wall time, what a datetime-local input sends) or a date -> UTC."""
    text = (value or "").strip()
    if not text:
        return None
    try:
        t = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ShiftError(f"{what} '{text}' is not a date and time.", "Use YYYY-MM-DD or YYYY-MM-DDTHH:MM.") from exc
    if t.tzinfo is None:
        t = t.replace(tzinfo=tz)
    return t.astimezone(UTC)
