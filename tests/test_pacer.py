import os
import time
import unittest

from yieldmax.pacer import (FIVE_HOURS, Bucket, Usage, active_seconds, decide,
                            update_baselines, windows_left)

H = 3600.0
T0 = 1_800_000_000.0  # arbitrary epoch


def usage(fh_util, fh_reset, wk_util, wk_reset, name="seven_day"):
    return Usage(Bucket(fh_util, fh_reset), {name: Bucket(wk_util, wk_reset)})


class WindowsLeft(unittest.TestCase):
    def test_counts_current_window(self):
        self.assertEqual(windows_left(T0, T0, None), 1)
        self.assertEqual(windows_left(T0, T0 + 1, None), 2)
        self.assertEqual(windows_left(T0, T0 + 5 * H, None), 2)
        self.assertEqual(windows_left(T0, T0 + 5 * H + 1, None), 3)

    def test_full_week(self):
        self.assertEqual(windows_left(T0 + 5 * H, T0 + 168 * H, None), 1 + 33)


class ActiveHours(unittest.TestCase):
    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

    def tearDown(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def test_day_span(self):
        midnight = 1_799_971_200.0  # a UTC midnight
        self.assertEqual(active_seconds(midnight, midnight + 24 * H, [8, 24]), 16 * H)
        self.assertEqual(active_seconds(midnight, midnight + 48 * H, [8, 24]), 32 * H)

    def test_wraparound(self):
        midnight = 1_799_971_200.0
        self.assertEqual(active_seconds(midnight, midnight + 24 * H, [22, 6]), 8 * H)

    def test_partial(self):
        midnight = 1_799_971_200.0
        self.assertEqual(active_seconds(midnight + 7 * H, midnight + 9 * H, [8, 24]), 1 * H)

    def test_fewer_windows_with_active_hours(self):
        midnight = 1_799_971_200.0
        self.assertLess(windows_left(midnight, midnight + 7 * 24 * H, [8, 24]),
                        windows_left(midnight, midnight + 7 * 24 * H, None))


class Decide(unittest.TestCase):
    def test_runs_within_share(self):
        u = usage(10, T0 + 2 * H, 21, T0 + 100 * H)
        d = decide(u, {"seven_day": 20}, T0)
        self.assertFalse(d.pause)

    def test_pauses_when_share_spent(self):
        # 100h left -> 1 + ceil(98/5) = 21 windows; share = 80/21 = 3.8
        u = usage(10, T0 + 2 * H, 24, T0 + 100 * H)
        d = decide(u, {"seven_day": 20}, T0)
        self.assertTrue(d.pause)
        self.assertEqual(d.until, T0 + 2 * H)

    def test_end_game_spends_everything(self):
        u = usage(50, T0 + 2 * H, 90, T0 + 1 * H)
        d = decide(u, {"seven_day": 20}, T0)
        self.assertFalse(d.pause)
        self.assertEqual(d.plans[0].share, 80)

    def test_five_hour_cap(self):
        u = usage(97.5, T0 + 2 * H, 20, T0 + 100 * H)
        d = decide(u, {"seven_day": 20}, T0)
        self.assertTrue(d.pause)
        self.assertEqual(d.until, T0 + 2 * H)

    def test_weekly_exhausted_waits_for_week(self):
        u = usage(10, T0 + 2 * H, 100, T0 + 30 * H)
        d = decide(u, {"seven_day": 100}, T0)
        self.assertTrue(d.pause)
        self.assertEqual(d.until, T0 + 30 * H)

    def test_no_window_runs(self):
        self.assertFalse(decide(Usage(None, {}), {}, T0).pause)
        self.assertFalse(decide(usage(50, T0 - 1, 20, T0 + H), {}, T0).pause)

    def test_tightest_bucket_wins(self):
        u = Usage(Bucket(10, T0 + 2 * H), {
            "seven_day": Bucket(21, T0 + 100 * H),
            "seven_day_opus": Bucket(30, T0 + 100 * H),
        })
        d = decide(u, {"seven_day": 20, "seven_day_opus": 20}, T0)
        self.assertTrue(d.pause)
        self.assertFalse(decide(u, {"seven_day": 20, "seven_day_opus": 20}, T0,
                                exclude=["seven_day_opus"]).pause)


class Baselines(unittest.TestCase):
    def test_new_window_resets(self):
        u = usage(1, T0 + 5 * H, 40, T0 + 100 * H)
        w, b = update_baselines(u, T0, {"seven_day": 10})
        self.assertEqual(w, T0 + 5 * H)
        self.assertEqual(b, {"seven_day": 40})

    def test_same_window_keeps_with_jitter(self):
        u = usage(1, T0 + 0.4, 40, T0 + 100 * H)
        w, b = update_baselines(u, T0, {"seven_day": 10})
        self.assertEqual(w, T0)
        self.assertEqual(b, {"seven_day": 10})

    def test_week_reset_inside_window(self):
        u = usage(1, T0, 2, T0 + 168 * H)
        _, b = update_baselines(u, T0, {"seven_day": 90})
        self.assertEqual(b, {"seven_day": 2})


def simulate(week_hours_to_exhaust, five_hours_to_exhaust, active_hours=None, step=60.0):
    """A greedy worker that always runs unless the pacer pauses it.

    Returns (final weekly %, max 5-hour %, hours before weekly reset at which
    the weekly limit was hit or None).
    """
    week_reset = T0 + 168 * H
    w_rate = 100 / (week_hours_to_exhaust * H)
    f_rate = 100 / (five_hours_to_exhaust * H)
    weekly, fh, fh_reset = 0.0, 0.0, None
    window, base = None, {}
    max_fh, exhausted_at, at_half = 0.0, None, None
    t = T0
    while t < week_reset:
        if at_half is None and t >= T0 + 84 * H:
            at_half = weekly
        if fh_reset is not None and t >= fh_reset:
            fh, fh_reset = 0.0, None
        u = Usage(Bucket(fh, fh_reset) if fh_reset else None,
                  {"seven_day": Bucket(weekly, week_reset)})
        window, base = update_baselines(u, window, base)
        if not decide(u, base, t, active_hours=active_hours).pause:
            if fh_reset is None:
                fh_reset = t + FIVE_HOURS  # window opens with first use
            weekly = min(100.0, weekly + w_rate * step)
            fh = min(100.0, fh + f_rate * step)
            max_fh = max(max_fh, fh)
            if weekly >= 100 and exhausted_at is None:
                exhausted_at = (week_reset - t) / H
        t += step
    return weekly, max_fh, exhausted_at, at_half


class SimulatedWeek(unittest.TestCase):
    def test_weekly_binding_ends_near_full(self):
        # Unpaced, the week would be gone after 30 h of work.
        final, max_fh, exhausted, _ = simulate(30, 1.5)
        self.assertGreater(final, 97)
        self.assertLessEqual(max_fh, 97 + 2)
        # Not burnt early: any exhaustion happens in the final window.
        self.assertTrue(exhausted is None or exhausted < 5)

    def test_five_hour_binding_never_hits_cap(self):
        # Weekly limit is so large that the 5-hour cap is the only constraint.
        final, max_fh, _, _ = simulate(400, 1.5)
        self.assertLess(final, 100)
        self.assertLessEqual(max_fh, 97 + 2)

    def test_spread_is_even(self):
        # After half the week, roughly half the budget should be used.
        _, _, _, at_half = simulate(30, 1.5)
        self.assertGreater(at_half, 40)
        self.assertLess(at_half, 60)

    def test_active_hours_still_ends_near_full(self):
        final, _, exhausted, _ = simulate(30, 1.5, active_hours=[8, 24])
        self.assertGreater(final, 97)


if __name__ == "__main__":
    unittest.main()
