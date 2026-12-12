"""Minimal 5-field cron: minute hour day-of-month month day-of-week.

Supports `*`, numbers, ranges `a-b`, lists `a,b`, and steps `*/n`, `a-b/n`.
Day-of-week: 0-6 with 0 = Sunday (7 is also accepted as Sunday).
When both day-of-month and day-of-week are restricted, either may match (classic cron).
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_NAMES = ("minute", "hour", "day", "month", "weekday")


def _parse_field(text, lo, hi, name):
    values = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"cron {name}: empty item")
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) < 1:
                raise ValueError(f"cron {name}: bad step {step_text!r}")
            step = int(step_text)
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            if not (a.isdigit() and b.isdigit()):
                raise ValueError(f"cron {name}: bad range {part!r}")
            start, end = int(a), int(b)
        elif part.isdigit():
            start = end = int(part)
            if step != 1:
                end = hi
        else:
            raise ValueError(f"cron {name}: bad value {part!r}")
        if start < lo or end > hi or start > end:
            raise ValueError(f"cron {name}: {part!r} outside {lo}-{hi}")
        values.update(range(start, end + 1, step))
    return frozenset(values)


@dataclass(frozen=True)
class Cron:
    text: str
    minutes: frozenset
    hours: frozenset
    days: frozenset
    months: frozenset
    weekdays: frozenset
    day_any: bool
    weekday_any: bool

    @classmethod
    def parse(cls, text):
        fields = text.split()
        if len(fields) != 5:
            raise ValueError(f"cron needs 5 fields, got {len(fields)}: {text!r}")
        parsed = [_parse_field(f, lo, hi, n) for f, (lo, hi), n in zip(fields, _RANGES, _NAMES)]
        weekdays = frozenset(0 if d == 7 else d for d in parsed[4])
        return cls(text, parsed[0], parsed[1], parsed[2], parsed[3], weekdays,
                   fields[2] == "*", fields[4] == "*")

    def matches(self, when):
        if when.minute not in self.minutes or when.hour not in self.hours:
            return False
        if when.month not in self.months:
            return False
        dom = when.day in self.days
        dow = (when.isoweekday() % 7) in self.weekdays
        if self.day_any and self.weekday_any:
            return True
        if self.day_any:
            return dow
        if self.weekday_any:
            return dom
        return dom or dow

    def next_after(self, when):
        """First matching minute strictly after `when` (aware datetime, its own tz)."""
        t = when.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = t + timedelta(days=366 * 4)
        while t < limit:
            if t.month not in self.months:
                t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
                continue
            if not self._day_ok(t):
                t = t.replace(hour=0, minute=0) + timedelta(days=1)
                continue
            if t.hour not in self.hours:
                t = t.replace(minute=0) + timedelta(hours=1)
                continue
            if t.minute not in self.minutes:
                t += timedelta(minutes=1)
                continue
            return t
        raise ValueError(f"cron {self.text!r} never fires")

    def prev_at_or_before(self, when):
        """Last matching minute at or before `when`, searching back up to 8 days."""
        t = when.replace(second=0, microsecond=0)
        limit = t - timedelta(days=8)
        while t > limit:
            if self.matches(t):
                return t
            t -= timedelta(minutes=1)
        return None

    def _day_ok(self, t):
        dom = t.day in self.days
        dow = (t.isoweekday() % 7) in self.weekdays
        if self.day_any and self.weekday_any:
            return True
        if self.day_any:
            return dow
        if self.weekday_any:
            return dom
        return dom or dow


def describe(cron_text):
    """Short Chinese description for the dashboard; falls back to the raw text."""
    f = cron_text.split()
    if len(f) == 5 and f[2:] == ["*", "*", "*"]:
        if f[1] == "*" and f[0].isdigit():
            return f"每小时第 {int(f[0])} 分"
        if f[0].isdigit() and f[1].isdigit():
            return f"每天 {int(f[1]):02d}:{int(f[0]):02d}"
    if len(f) == 5 and f[2:4] == ["*", "*"] and f[0].isdigit() and f[1].isdigit() and f[4].isdigit():
        names = "日一二三四五六日"
        return f"每周{names[int(f[4])]} {int(f[1]):02d}:{int(f[0]):02d}"
    return cron_text
