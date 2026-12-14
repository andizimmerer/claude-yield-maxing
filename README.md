# yield-max

An invisible pacing gate for Claude Code. It spreads your subscription's weekly
budget evenly over the 5-hour windows of the week so that long, heavy runs don't
burn through a window early and leave nothing for later. The week still ends
with nothing left unused.

Claude doesn't know it exists. It's a `PreToolUse` hook that prints nothing and
always exits 0. When the current window has used its share, the next tool call
(in the main session or any subagent) simply blocks until the 5-hour window
resets. To Claude, that looks like a slow tool call.

Keeping Claude supplied with work is up to you. yield-max only decides *when*
work may run.

## A simulated week

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/week-dark.png">
  <img alt="Simulated week: without yield-max weekly usage reaches 100% on Friday morning; with yield-max it follows the even pace and reaches 100% at the weekly reset." src="docs/week-light.png">
</picture>

<sub>Simulation, not measured data. A long-running task starts Monday 09:00 and
always has work. On its own it would fill a 5-hour window in 1.5 h and the whole
week in about 30 h of running time. Your own interactive sessions (green bands)
come and go on top and are not gated. Without yield-max the task runs into every
5-hour limit and has used up the week by Friday morning, so your sessions from
then on are blocked for about 10 hours in total. With yield-max the task pauses
once each window has used its share, your sessions count against the same share,
and the week ends at 100%.</sub>

## How the pacing works

At the start of each 5-hour window the gate records the weekly utilization `u0`.
The window may then spend

    share = (100 - u0) / N

where `N` is the number of 5-hour windows left until the weekly reset, counting
the current one. It pauses until the 5-hour reset when either:

- the window has spent its share of the weekly budget, or
- the 5-hour utilization reaches `five_hour_cap` (default 97%), so the hard limit
  is never hit (a hit would show up as an error Claude notices).

As the weekly reset approaches, `N` shrinks and the share grows. In the last
window it's everything that's left. Unused share isn't lost: the next window
recalculates from what remains. Every weekly bucket the usage endpoint reports
(`seven_day`, `seven_day_opus`, ...) is paced, and the tightest one wins.

Usage comes from the endpoint Claude Code's `/usage` uses
(`api.anthropic.com/api/oauth/usage`, with your local Claude login token). It's
cached for 60 s and shared across parallel gates. If it can't be read, the gate
fails open and lets the call through.

## Setup

Requires Python 3.10+ and no third-party packages. Setup has two parts: the
hook that Claude Code runs, and the `yield-max` command you use to switch it on.

### 1. Install the hook (as a Claude Code plugin)

This repo is its own plugin marketplace. In Claude Code:

```
/plugin install yield-max --marketplace andizimmerer/claude-yield-maxing
```

Or from a shell (this also works with a local clone: pass its path instead of
`andizimmerer/claude-yield-maxing`):

```sh
claude plugin marketplace add andizimmerer/claude-yield-maxing
claude plugin install yield-max@yield-max
```

Restart running Claude Code sessions afterwards. Remove it with
`claude plugin uninstall yield-max@yield-max`.

Installing the plugin does nothing yet: the gate is off until you enable it.

### 2. Install the CLI and enable the gate

```sh
pipx install git+https://github.com/andizimmerer/claude-yield-maxing
# or: uv tool install git+https://github.com/andizimmerer/claude-yield-maxing
# or, from a clone: bin/yield-max ...

yield-max on                                  # enable for all projects
yield-max on --project ~/code/big-refactor    # or only for some projects
yield-max status                              # usage, window share and decision
```

The plugin and the CLI share their config through `~/.claude/yield-max/`, so you
can install them independently.

### Alternative: hook in settings.json, no plugin

From a clone, `bin/yield-max install` writes the hook into
`~/.claude/settings.json` (after a backup) and points it at the clone.
`bin/yield-max uninstall` removes it. Use the plugin or this, not both.

## Commands

| command | |
|---|---|
| `status` | usage, this window's share, and whether the gate would pause now |
| `on [--project DIR] [--all]` | enable (globally or for given project dirs) |
| `off` | disable; gates that are pausing right now resume within 30 s |
| `config --active-hours 8-24` | only count windows in these local hours when splitting the week (`all` = around the clock, the default) |
| `config --five-hour-cap 95` | pause at this 5-hour utilization |
| `config --exclude seven_day_oauth_apps` | ignore a weekly bucket |
| `log` | recent pauses and resumes (`~/.claude/yield-max/gate.log`) |
| `install` / `uninstall` | add or remove the hook in settings.json (only without the plugin) |

Files: `~/.claude/yield-max/{config.json,state.json,gate.log}` (override with
`YIELDMAX_HOME`).

## Caveats

- Only tool calls can be paused. A turn without tool calls, or a session that has
  ended, isn't held. For long agentic work that hardly matters.
- The hook timeout is 6 h and a single pause is capped at 5.5 h.
- After a long pause the prompt cache has expired, so the first request after it
  costs a little more.
- The usage endpoint is undocumented and may change. If it does, the gate fails
  open (no pausing) and `yield-max status` shows the error.
- A window the gate first sees partway through uses the weekly utilization at
  that moment as its baseline.
- If you set active hours but run around the clock anyway, the per-window share is
  larger and the budget is used up earlier in the week.

## Tests

```sh
python3 -m unittest discover -s tests -t .
```

These include a simulated week with a greedy worker: about 50% of the budget is
used by mid-week, 100% by the reset, and the 5-hour cap is never crossed.
