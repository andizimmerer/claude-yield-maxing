"""Configuration and file locations."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def home_dir() -> Path:
    """Where yield-max keeps its config, state and log."""
    return Path(os.environ.get("YIELDMAX_HOME") or claude_dir() / "yield-max")


def config_path() -> Path:
    return home_dir() / "config.json"


def state_path() -> Path:
    return home_dir() / "state.json"


def log_path() -> Path:
    return home_dir() / "gate.log"


@dataclass
class Config:
    # Master switch. The gate is a no-op unless this is true.
    enabled: bool = False
    # Project directories the gate applies to. Empty list = every project.
    projects: list[str] = field(default_factory=list)
    # Pause when the 5-hour window reaches this utilization (%), so the hard
    # limit is never hit (a hit would surface as an API error Claude notices).
    five_hour_cap: float = 97.0
    # Local hours [start, end) during which 5-hour windows are expected to be
    # used, e.g. [8, 24]. None = around the clock. Wrap-around like [22, 6] works.
    active_hours: list[int] | None = None
    # Weekly buckets from the usage endpoint to ignore (e.g. "seven_day_oauth_apps").
    exclude_buckets: list[str] = field(default_factory=list)
    # How long a usage reading is reused before the endpoint is asked again.
    cache_ttl_seconds: int = 60
    # Longest single pause. Must stay below the hook timeout.
    max_pause_seconds: int = 19800  # 5.5 h
    # Slack after a reset before re-reading usage, so the server shows the new window.
    reset_slack_seconds: int = 20

    @classmethod
    def load(cls) -> "Config":
        try:
            raw = json.loads(config_path().read_text())
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in known})

    def save(self) -> None:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2) + "\n")
        tmp.replace(path)

    def applies_to(self, cwd: str | None) -> bool:
        if not self.enabled:
            return False
        if not self.projects:
            return True
        if not cwd:
            return False
        here = Path(cwd).resolve()
        for p in self.projects:
            root = Path(p).expanduser().resolve()
            if here == root or root in here.parents:
                return True
        return False
