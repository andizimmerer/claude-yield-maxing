"""Reading plan usage from the (undocumented) endpoint Claude Code's /usage uses.

Readings are cached in the state file and guarded by a file lock, so many
parallel gates (main session + subagents) share one request per TTL.
"""

from __future__ import annotations

import fcntl
import json
import os
import urllib.request
from contextlib import contextmanager
from datetime import datetime

from .config import Config, claude_dir, state_path
from .pacer import Bucket, Usage, update_baselines

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
STALE_OK_SECONDS = 600  # use an old reading this long if the endpoint fails


def _token() -> str | None:
    env = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
    if env:
        return env
    try:
        creds = json.loads((claude_dir() / ".credentials.json").read_text())
        return creds["claudeAiOauth"]["accessToken"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def fetch_raw(timeout: float = 10.0) -> dict:
    token = _token()
    if not token:
        raise RuntimeError("no Claude OAuth token found")
    req = urllib.request.Request(USAGE_URL, headers={
        "Authorization": f"Bearer {token}",
        "anthropic-beta": "oauth-2025-04-20",
        "Content-Type": "application/json",
        "User-Agent": "yield-max",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    if not isinstance(data, dict) or "five_hour" not in data:
        raise RuntimeError("unexpected usage response")
    return data


def _ts(value) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _bucket(obj) -> Bucket | None:
    if not isinstance(obj, dict):
        return None
    u = obj.get("utilization_precise", obj.get("utilization"))
    if u is None:
        return None
    return Bucket(float(u), _ts(obj.get("resets_at")))


def parse(raw: dict) -> Usage:
    weekly = {}
    for key, val in raw.items():
        if key.startswith("seven_day"):
            b = _bucket(val)
            if b is not None:
                weekly[key] = b
    return Usage(_bucket(raw.get("five_hour")), weekly)


def _usage_to_json(u: Usage) -> dict:
    def b(x: Bucket | None):
        return None if x is None else [x.utilization, x.resets_at]
    return {"five_hour": b(u.five_hour), "weekly": {k: b(v) for k, v in u.weekly.items()}}


def _usage_from_json(d: dict) -> Usage:
    def b(x):
        return None if x is None else Bucket(x[0], x[1])
    return Usage(b(d.get("five_hour")), {k: b(v) for k, v in d.get("weekly", {}).items()})


@contextmanager
def _locked_state():
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            state = {}
        box = {"state": state}
        yield box
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(box["state"]))
        tmp.replace(path)


def get_usage(cfg: Config, now: float, force: bool = False,
              fetch=fetch_raw) -> tuple[Usage | None, dict[str, float], str | None]:
    """Return (usage, window baselines, error). usage is None if unknown."""
    with _locked_state() as box:
        st = box["state"]
        cached = st.get("usage")
        age = now - st.get("fetched_at", 0)
        error = None
        if force or cached is None or age >= cfg.cache_ttl_seconds:
            try:
                usage = parse(fetch())
                st["usage"] = _usage_to_json(usage)
                st["fetched_at"] = now
                st.pop("last_error", None)
            except Exception as e:  # network, auth, format: fail open upstream
                error = f"{type(e).__name__}: {e}"
                st["last_error"] = error
                if cached is None or age >= STALE_OK_SECONDS:
                    return None, {}, error
                usage = _usage_from_json(cached)
        else:
            usage = _usage_from_json(cached)
        window, base = update_baselines(usage, st.get("window"), st.get("baselines", {}))
        st["window"], st["baselines"] = window, base
        return usage, base, error
