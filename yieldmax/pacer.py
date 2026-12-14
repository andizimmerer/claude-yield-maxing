"""Pacing math. Pure functions: no I/O, no clock, so they are easy to test.

Idea: at the start of every 5-hour window we remember the weekly utilization
(the baseline u0). The window may spend a fair share of what is left of the
week:

    share = (100 - u0) / N

where N is the number of 5-hour windows left until the weekly reset, counting
the current one (and, if configured, only windows that fall in active hours).
Once the window has spent its share, or the 5-hour limit is nearly reached,
we pause until the 5-hour window resets. Near the end of the week N drops to 1
and the share becomes everything that is left.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

FIVE_HOURS = 5 * 3600


@dataclass(frozen=True)
class Bucket:
    utilization: float  # percent, 0..100
    resets_at: float | None  # epoch seconds


@dataclass(frozen=True)
class Usage:
    five_hour: Bucket | None
    weekly: dict[str, Bucket] = field(default_factory=dict)


@dataclass
class BucketPlan:
    name: str
    utilization: float
    baseline: float
    windows_left: int
    share: float

    @property
    def spent(self) -> float:
        return self.utilization - self.baseline


@dataclass
class Decision:
    pause: bool
    until: float | None = None
    reason: str = ""
    plans: list[BucketPlan] = field(default_factory=list)


def _active_intervals(day: date, active_hours: list[int]) -> list[tuple[float, float]]:
    """Active spans of one local calendar day, as epoch seconds (DST-aware)."""
    start_h, end_h = active_hours
    midnight = datetime.combine(day, datetime.min.time())

    def at(h: int) -> float:
        return (midnight + timedelta(hours=h)).timestamp()

    if start_h == end_h:
        return [(at(0), at(24))]
    if start_h < end_h:
        return [(at(start_h), at(end_h))]
    return [(at(0), at(end_h)), (at(start_h), at(24))]


def active_seconds(start: float, end: float, active_hours: list[int] | None) -> float:
    """Seconds in [start, end) that fall in active hours."""
    if end <= start:
        return 0.0
    if not active_hours:
        return end - start
    total = 0.0
    day = datetime.fromtimestamp(start).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end).date()
    while day <= last:
        for a, b in _active_intervals(day, active_hours):
            total += max(0.0, min(b, end) - max(a, start))
        day += timedelta(days=1)
    return total


def windows_left(window_end: float, week_reset: float, active_hours: list[int] | None) -> int:
    """5-hour windows left before the weekly reset, including the current one."""
    rest = active_seconds(window_end, week_reset, active_hours)
    return 1 + math.ceil(rest / FIVE_HOURS - 1e-9)


def update_baselines(usage: Usage, stored_window: float | None, stored: dict[str, float]) -> tuple[float | None, dict[str, float]]:
    """Return (window_id, baselines) for the current 5-hour window.

    A new window is detected by a changed 5-hour reset time. A baseline is also
    reset if the weekly utilization dropped below it (the week itself reset).
    """
    fh = usage.five_hour
    window = fh.resets_at if fh else None
    # Reset times jitter by fractions of a second between readings.
    same = window is not None and stored_window is not None and abs(window - stored_window) < 120
    base = dict(stored) if same else {}
    for name, b in usage.weekly.items():
        if name not in base or b.utilization < base[name] - 0.5:
            base[name] = b.utilization
    return (stored_window if same else window), base


def decide(usage: Usage, baselines: dict[str, float], now: float, *,
           five_hour_cap: float = 97.0,
           active_hours: list[int] | None = None,
           exclude: list[str] | tuple[str, ...] = ()) -> Decision:
    fh = usage.five_hour
    if fh is None or fh.resets_at is None or fh.resets_at <= now:
        return Decision(False, reason="no active 5-hour window")

    plans: list[BucketPlan] = []
    pause_until: float | None = None
    reasons: list[str] = []

    if fh.utilization >= five_hour_cap:
        pause_until = fh.resets_at
        reasons.append(f"5-hour window at {fh.utilization:.1f}% (cap {five_hour_cap:g}%)")

    for name, b in sorted(usage.weekly.items()):
        if name in exclude or b.resets_at is None:
            continue
        if b.utilization >= 100.0:
            pause_until = max(pause_until or 0.0, b.resets_at)
            reasons.append(f"{name} exhausted")
            continue
        u0 = baselines.get(name, b.utilization)
        if b.resets_at <= fh.resets_at:
            n = 1  # the week ends inside this window: spend everything
        else:
            n = windows_left(fh.resets_at, b.resets_at, active_hours)
        plan = BucketPlan(name, b.utilization, u0, n, (100.0 - u0) / n)
        plans.append(plan)
        if plan.spent >= plan.share:
            pause_until = max(pause_until or 0.0, fh.resets_at)
            reasons.append(f"{name}: window share used ({plan.spent:.1f}/{plan.share:.1f}%)")

    if pause_until is None:
        return Decision(False, reason="within budget", plans=plans)
    return Decision(True, until=pause_until, reason="; ".join(reasons), plans=plans)
