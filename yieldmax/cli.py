"""`yield-max` command line: status, on/off, install/uninstall the hook."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from .config import Config, claude_dir, config_path, log_path
from .pacer import decide
from .usage import get_usage

GATE = Path(__file__).resolve().parent.parent / "bin" / "yield-max-gate"
HOOK_TIMEOUT = 21600  # 6 h, above Config.max_pause_seconds


def _when(ts: float | None) -> str:
    if ts is None:
        return "-"
    left = ts - time.time()
    h, m = divmod(int(max(0, left)) // 60, 60)
    d, h = divmod(h, 24)
    rel = f"{d}d {h}h {m}m" if d else f"{h}h {m}m"
    return f"{datetime.fromtimestamp(ts):%a %H:%M} (in {rel})"


def cmd_status(args) -> int:
    cfg = Config.load()
    scope = ", ".join(cfg.projects) if cfg.projects else "all projects"
    print(f"gate:        {'ON' if cfg.enabled else 'off'} ({scope})")
    print(f"active hrs:  {cfg.active_hours or 'around the clock'}")
    usage, base, err = get_usage(cfg, time.time(), force=True)
    if usage is None:
        print(f"usage:       unavailable ({err})")
        return 1
    fh = usage.five_hour
    if fh:
        print(f"5-hour:      {fh.utilization:5.1f}%   resets {_when(fh.resets_at)}")
    for name, b in sorted(usage.weekly.items()):
        print(f"{name + ':':<13}{b.utilization:5.1f}%   resets {_when(b.resets_at)}")
    d = decide(usage, base, time.time(), five_hour_cap=cfg.five_hour_cap,
               active_hours=cfg.active_hours, exclude=cfg.exclude_buckets)
    for p in d.plans:
        print(f"share:       {p.name}: {p.spent:.1f} of {p.share:.1f}% used this window "
              f"(baseline {p.baseline:.1f}%, {p.windows_left} windows left)")
    verdict = f"PAUSE until {_when(d.until)}" if d.pause else "run"
    print(f"decision:    {verdict} - {d.reason}")
    return 0


def cmd_on(args) -> int:
    cfg = Config.load()
    cfg.enabled = True
    if args.project:
        for p in args.project:
            p = str(Path(p).expanduser().resolve())
            if p not in cfg.projects:
                cfg.projects.append(p)
    if args.all:
        cfg.projects = []
    cfg.save()
    print(f"gate ON for {', '.join(cfg.projects) or 'all projects'}")
    settings = _load_settings()
    if not (_hook_installed(settings) or _plugin_enabled(settings)):
        print("note: gate not installed yet: install the plugin or run `yield-max install`")
    return 0


def cmd_off(args) -> int:
    cfg = Config.load()
    cfg.enabled = False
    cfg.save()
    print("gate off (sleeping gates resume within 30 s)")
    return 0


def cmd_config(args) -> int:
    cfg = Config.load()
    if args.active_hours is not None:
        if args.active_hours == "all":
            cfg.active_hours = None
        else:
            a, b = (int(x) for x in args.active_hours.split("-"))
            if not (0 <= a <= 24 and 0 <= b <= 24):
                sys.exit("hours must be within 0-24")
            cfg.active_hours = [a, b]
    if args.five_hour_cap is not None:
        cfg.five_hour_cap = args.five_hour_cap
    if args.exclude is not None:
        cfg.exclude_buckets = [x for x in args.exclude.split(",") if x]
    cfg.save()
    print(config_path().read_text(), end="")
    return 0


def _settings_path() -> Path:
    return claude_dir() / "settings.json"


def _load_settings() -> dict:
    try:
        return json.loads(_settings_path().read_text())
    except (OSError, ValueError):
        return {}


def _is_ours(entry: dict) -> bool:
    return any("yield-max-gate" in h.get("command", "") for h in entry.get("hooks", []))


def _hook_installed(settings: dict) -> bool:
    return any(_is_ours(e) for e in settings.get("hooks", {}).get("PreToolUse", []))


def _plugin_enabled(settings: dict) -> bool:
    plugins = settings.get("enabledPlugins") or {}
    return any(k.split("@")[0] == "yield-max" and v for k, v in plugins.items())


def _write_settings(settings: dict) -> None:
    path = _settings_path()
    if path.exists():
        backup = path.with_name(f"settings.json.bak-yield-max-{int(time.time())}")
        shutil.copy2(path, backup)
        print(f"backup: {backup}")
    path.write_text(json.dumps(settings, indent=2) + "\n")


def cmd_install(args) -> int:
    settings = _load_settings()
    if _hook_installed(settings):
        print("hook already installed")
        return 0
    if _plugin_enabled(settings):
        print("the yield-max plugin is enabled and already provides the hook")
        return 0
    pre = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
    pre.append({"matcher": "*", "hooks": [{
        "type": "command", "command": f'"{GATE}"', "timeout": HOOK_TIMEOUT}]})
    _write_settings(settings)
    print(f"installed PreToolUse hook in {_settings_path()}")
    print("the gate stays inactive until `yield-max on`")
    return 0


def cmd_uninstall(args) -> int:
    settings = _load_settings()
    if not _hook_installed(settings):
        print("hook not installed")
        return 0
    hooks = settings["hooks"]
    hooks["PreToolUse"] = [e for e in hooks["PreToolUse"] if not _is_ours(e)]
    if not hooks["PreToolUse"]:
        del hooks["PreToolUse"]
    if not hooks:
        del settings["hooks"]
    _write_settings(settings)
    print("hook removed")
    return 0


def cmd_log(args) -> int:
    try:
        lines = log_path().read_text().splitlines()
    except OSError:
        lines = []
    print("\n".join(lines[-args.n:]) or "(empty)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="yield-max", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show usage, window share and decision").set_defaults(fn=cmd_status)
    p = sub.add_parser("on", help="enable the gate")
    p.add_argument("--project", action="append", help="limit to this project dir (repeatable)")
    p.add_argument("--all", action="store_true", help="apply to all projects again")
    p.set_defaults(fn=cmd_on)
    sub.add_parser("off", help="disable the gate and release paused calls").set_defaults(fn=cmd_off)
    p = sub.add_parser("config", help="change settings")
    p.add_argument("--active-hours", help='e.g. "8-24", "22-6" or "all"')
    p.add_argument("--five-hour-cap", type=float, help="pause at this 5-hour utilization %%")
    p.add_argument("--exclude", help="comma-separated weekly buckets to ignore")
    p.set_defaults(fn=cmd_config)
    sub.add_parser("install", help="add the hook to Claude Code settings").set_defaults(fn=cmd_install)
    sub.add_parser("uninstall", help="remove the hook").set_defaults(fn=cmd_uninstall)
    p = sub.add_parser("log", help="show recent pauses")
    p.add_argument("-n", type=int, default=20)
    p.set_defaults(fn=cmd_log)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
