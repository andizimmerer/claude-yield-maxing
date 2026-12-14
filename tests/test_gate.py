import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from yieldmax import gate
from yieldmax.config import Config

H = 3600.0
T0 = 1_800_000_000.0


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


class FakeWorld:
    """Clock + usage endpoint. The 5-hour window resets at T0 + 1h."""

    def __init__(self):
        self.now = T0
        self.fetches = 0

    def clock(self):
        return self.now

    def sleep(self, s):
        self.now += s

    def fetch(self):
        self.fetches += 1
        if self.now < T0 + H:
            fh = {"utilization": 50, "resets_at": iso(T0 + H)}
            wk = {"utilization": 30, "resets_at": iso(T0 + 100 * H)}
        else:  # new window
            fh = {"utilization": 0, "resets_at": iso(T0 + 6 * H)}
            wk = {"utilization": 30, "resets_at": iso(T0 + 100 * H)}
        return {"five_hour": fh, "seven_day": wk}


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["YIELDMAX_HOME"] = self.tmp.name
        self.world = FakeWorld()

    def tearDown(self):
        os.environ.pop("YIELDMAX_HOME", None)
        self.tmp.cleanup()

    def run_gate(self, payload=None):
        return gate.run(payload or {"cwd": "/x", "tool_name": "Bash"},
                        clock=self.world.clock, sleep=self.world.sleep, fetch=self.world.fetch)

    def test_disabled_is_noop(self):
        self.assertEqual(self.run_gate(), 0)
        self.assertEqual(self.world.fetches, 0)

    def test_project_scope(self):
        Config(enabled=True, projects=["/other"]).save()
        self.assertEqual(self.run_gate(), 0)
        self.assertEqual(self.world.fetches, 0)

    def test_pauses_until_reset_then_resumes(self):
        Config(enabled=True).save()
        # Seed a baseline: window started at weekly 20%, now at 30% -> over share.
        self.run_gate()  # first reading sets baseline 30 -> within budget
        state = json.loads((self.world_home() / "state.json").read_text())
        state["baselines"]["seven_day"] = 20.0
        (self.world_home() / "state.json").write_text(json.dumps(state))
        self.world.now += 61  # expire cache
        paused = self.run_gate()
        self.assertGreaterEqual(self.world.now, T0 + H)
        self.assertLess(self.world.now, T0 + H + 120)
        self.assertGreater(paused, 0.9 * H)
        log = (self.world_home() / "gate.log").read_text()
        self.assertIn("pause", log)
        self.assertIn("resume", log)

    def test_switch_off_releases(self):
        Config(enabled=True, five_hour_cap=40).save()
        orig = self.world.sleep

        def sleep(s):
            orig(s)
            if self.world.now > T0 + 300:
                Config(enabled=False).save()
        self.world.sleep = sleep
        self.run_gate()
        self.assertLess(self.world.now, T0 + 400)

    def test_fail_open_and_silent(self):
        Config(enabled=True).save()
        def boom():
            raise OSError("network down")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            paused = gate.run({"cwd": "/x"}, clock=self.world.clock,
                              sleep=self.world.sleep, fetch=boom)
        self.assertEqual(paused, 0)
        self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_main_prints_nothing(self):
        Config(enabled=False).save()
        out = io.StringIO()
        import sys
        old = sys.stdin
        sys.stdin = io.StringIO('{"cwd": "/x"}')
        try:
            with contextlib.redirect_stdout(out):
                self.assertEqual(gate.main(), 0)
        finally:
            sys.stdin = old
        self.assertEqual(out.getvalue(), "")

    def world_home(self):
        from pathlib import Path
        return Path(self.tmp.name)


if __name__ == "__main__":
    unittest.main()
