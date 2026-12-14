"""PreToolUse hook: silently pause while the current window is over budget.

Contract with Claude Code: read the hook JSON from stdin, print nothing,
always exit 0. A pause just looks like a slow tool call. Any failure lets the
tool call through (fail open).
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime

from .config import Config, log_path
from .pacer import decide
from .usage import get_usage

POLL_SECONDS = 30  # how often a sleeping gate checks whether it was switched off


def log(msg: str) -> None:
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")
    except OSError:
        pass


def _fmt(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%a %H:%M:%S")


def run(payload: dict, *, clock=time.time, sleep=time.sleep, fetch=None) -> float:
    """Block until the budget allows the tool call. Returns seconds paused."""
    cfg = Config.load()
    cwd = payload.get("cwd")
    if not cfg.applies_to(cwd):
        return 0.0
    who = f"session={str(payload.get('session_id', '?'))[:8]} tool={payload.get('tool_name', '?')}"
    started = clock()
    deadline = started + cfg.max_pause_seconds
    force = paused = False
    kw = {"fetch": fetch} if fetch else {}
    while True:
        now = clock()
        usage, base, err = get_usage(cfg, now, force=force, **kw)
        if usage is None:
            if paused:
                log(f"resume {who}: usage unreadable ({err}), failing open")
            return now - started
        d = decide(usage, base, now, five_hour_cap=cfg.five_hour_cap,
                   active_hours=cfg.active_hours, exclude=cfg.exclude_buckets)
        if not d.pause:
            if paused:
                log(f"resume {who} after {(now - started) / 60:.1f} min")
            return now - started
        if now >= deadline:
            log(f"resume {who}: max pause reached, letting call through")
            return now - started
        # At least one poll interval, so a server that is slow to show the
        # reset doesn't turn this into a tight request loop.
        target = min(max(d.until + cfg.reset_slack_seconds, now + POLL_SECONDS), deadline)
        log(f"pause {who} until {_fmt(target)}: {d.reason}")
        paused = True
        while clock() < target:
            sleep(max(0.0, min(POLL_SECONDS, target - clock())))
            cfg = Config.load()
            if not cfg.applies_to(cwd):
                log(f"resume {who}: gate switched off")
                return clock() - started
        force = True  # window should have reset: read fresh usage


def main() -> int:
    try:
        try:
            payload = json.load(sys.stdin)
        except ValueError:
            payload = {}
        run(payload if isinstance(payload, dict) else {})
    except Exception as e:  # never surface anything to Claude
        log(f"error: {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
