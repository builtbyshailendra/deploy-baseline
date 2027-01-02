#!/usr/bin/env python3
"""A release gate that decides per region, and says unknown when a region is silent.

    python3 regional/gate.py            the decision for every workload, minute by minute
    python3 regional/gate.py --check    exit 1 unless every workload gets what workloads.json expects
    python3 regional/gate.py --demo     write regional/demo-data.js for regional/demo.html

A global success rate can meet the objective while a small region loses most of its requests. This
gate looks at every region and at the fleet, each minute, over two windows, and gives one of:

    pause     enough failures, and both windows are confidently above the limit
    watching  requests are coming in, but there are too few to call it either way
    healthy   both windows are confidently below the limit
    unknown   no requests in the long window: silence is not health

"Confidently" is a one-sided 95% Clopper-Pearson bound on the error rate, so a handful of requests
can't look healthy and one failure in three can't look broken. Standard library only.
"""
from __future__ import annotations

import json
import math
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = json.loads((HERE / "workloads.json").read_text())

SHORT, LONG = 1, 12          # minutes: the same 12:1 ratio as the 5-minute and 1-hour windows in the SRE workbook
BURN = 2.0                   # pause when errors run at twice the error budget; a pause is cheap, a page is not
MIN_FAILURES = 3             # in the long window: one or two failures can't pause a region by themselves
CONFIDENCE = 0.95


def log_pmf(k: int, n: int, p: float) -> float:
    if p <= 0:
        return 0.0 if k == 0 else -math.inf
    if p >= 1:
        return 0.0 if k == n else -math.inf
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1) + k * math.log(p) + (n - k) * math.log1p(-p)


def tail_at_least(k: int, n: int, p: float) -> float:
    """P(X >= k), summed over whichever side of k is shorter."""
    if k <= 0:
        return 1.0
    if k <= n - k:
        return max(0.0, 1.0 - sum(math.exp(log_pmf(i, n, p)) for i in range(k)))
    return sum(math.exp(log_pmf(i, n, p)) for i in range(k, n + 1))


@lru_cache(maxsize=None)
def lower_bound(failed: int, n: int) -> float:
    """The error rate we're 95% sure is exceeded."""
    if failed == 0:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if tail_at_least(failed, n, mid) < 1 - CONFIDENCE else (lo, mid)
    return lo


@lru_cache(maxsize=None)
def upper_bound(failed: int, n: int) -> float:
    """The error rate we're 95% sure is not exceeded."""
    if failed == n:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if 1 - tail_at_least(failed + 1, n, mid) > 1 - CONFIDENCE else (lo, mid)
    return hi


def log_for(region: dict, minutes: int) -> list[tuple[int, int]]:
    """(requests, failures) for each minute, made the same way every time."""
    out = []
    if "at_minutes" in region:
        for m in range(minutes):
            n = region["at_minutes"].count(m)
            out.append((n, n if m in region.get("fail_at", []) else 0))
        return out
    errors = region.get("errors", {"rate": 0.0})
    sent = failed = 0
    for m in range(minutes):
        n = region.get("per_minute", 0) if "per_minute" in region else int(m % region["every_minutes"] == 0)
        rate = errors["rate"] if errors.get("from", 0) <= m < errors.get("until", minutes) else 0.0
        sent += n if rate else 0
        # Cumulative rounding spreads a small rate over the minutes instead of rounding it away each minute.
        due = math.floor(sent * rate + 1e-9) if rate < 1 else sent
        f = min(n, max(0, due - failed)) if rate else 0
        failed += f
        out.append((n, f))
    return out


def window(log: list[tuple[int, int]], minute: int, width: int) -> tuple[int, int]:
    part = log[max(0, minute - width + 1): minute + 1]
    return sum(n for n, _ in part), sum(f for _, f in part)


def decide(log: list[tuple[int, int]], minute: int, budget: float) -> dict:
    limit = BURN * budget
    (n_long, f_long), (n_short, f_short) = window(log, minute, LONG), window(log, minute, SHORT)
    if n_long == 0:
        return {"state": "unknown", "requests": 0, "failed": 0}
    state = "watching"
    if (f_long >= MIN_FAILURES and n_short and lower_bound(f_long, n_long) > limit
            and lower_bound(f_short, n_short) > limit):
        state = "pause"
    elif upper_bound(f_long, n_long) < limit and (not n_short or upper_bound(f_short, n_short) < limit or f_short == 0):
        state = "healthy"
    return {"state": state, "requests": n_long, "failed": f_long}


def plain(log: list[tuple[int, int]], minute: int, budget: float) -> str:
    """The control: a per-region error rate over the long window, with no volume rule. Silence reads as healthy."""
    n, f = window(log, minute, LONG)
    return "pause" if n and f / n > BURN * budget else "healthy"


def replay(case: dict, objective: float) -> dict:
    budget, minutes = 1 - objective, CASES["minutes"]
    logs = {name: log_for(r, minutes) for name, r in case["regions"].items()}
    fleet = [(sum(logs[r][m][0] for r in logs), sum(logs[r][m][1] for r in logs)) for m in range(minutes)]
    timeline, paused_at = [], {}
    for m in range(minutes):
        row = {"minute": m, "global": decide(fleet, m, budget), "regions": {}}
        cum_n, cum_f = sum(n for n, _ in fleet[: m + 1]), sum(f for _, f in fleet[: m + 1])
        row["global_success"] = round(1 - cum_f / cum_n, 4) if cum_n else None
        for name, log in logs.items():
            d = decide(log, m, budget) if name not in paused_at else {"state": "paused", "requests": 0, "failed": 0}
            if d["state"] == "pause":
                paused_at[name] = m
            row["regions"][name] = d | {"this_minute": log[m]}
        timeline.append(row)
    plain_paused = {}
    for name, log in logs.items():
        for m in range(minutes):
            if plain(log, m, budget) == "pause":
                plain_paused[name] = m
                break
    first_failure = {r: next((m for m, (_, f) in enumerate(log) if f), None) for r, log in logs.items()}
    failures_before = {r: sum(f for _, f in logs[r][: paused_at[r] + 1]) for r in paused_at}
    global_paused = any(row["global"]["state"] == "pause" for row in timeline)
    global_state = "unknown" if timeline[-1]["global"]["state"] == "unknown" else "continue"
    return {"id": case["id"], "why": case["why"], "timeline": timeline, "paused_at": paused_at,
            "first_failure": first_failure, "failures_before_pause": failures_before,
            "global": "pause" if global_paused else global_state, "plain_paused_at": plain_paused,
            "plain_final": {r: plain(log, minutes - 1, budget) for r, log in logs.items()},
            "global_success": timeline[-1]["global_success"],
            "final": {r: timeline[-1]["regions"][r]["state"] for r in logs}}


def check(result: dict, expect: dict) -> list[str]:
    problems = []
    if result["global"] != expect["global"]:
        problems.append(f"fleet: {result['global']}, expected {expect['global']}")
    for r in expect.get("pause", []):
        if r not in result["paused_at"]:
            problems.append(f"{r} was never paused")
    for r in expect.get("never_pause", []):
        if r in result["paused_at"]:
            problems.append(f"{r} was paused at minute {result['paused_at'][r]} (a false alarm)")
    for r, most in expect.get("max_failures_before_pause", {}).items():
        if result["failures_before_pause"].get(r, math.inf) > most:
            problems.append(f"{r}: {result['failures_before_pause'].get(r)} failures before the pause, expected at most {most}")
    for r, most in expect.get("max_minutes_to_pause", {}).items():
        if r in result["paused_at"] and result["paused_at"][r] - result["first_failure"][r] > most:
            problems.append(f"{r}: paused {result['paused_at'][r] - result['first_failure'][r]} minutes after the first failure")
    for r, state in expect.get("final_state", {}).items():
        if result["final"][r] != state:
            problems.append(f"{r} ended {result['final'][r]}, expected {state}")
    return problems


def smallest_healthy(budget: float) -> int:
    """How many requests without a failure it takes before a region can be called healthy."""
    n = 1
    while upper_bound(0, n) >= BURN * budget:
        n += 1
    return n


def main() -> int:
    objective = CASES["objective"]
    results = [replay(c, objective) for c in CASES["workloads"]]
    bad = 0
    print("| Workload | Fleet success | Global gate | Regional gate | Failures before the pause | False alarms | Plain per-region rate | As expected |")
    print("|---|--:|---|---|---|--:|---|---|")
    for case, r in zip(CASES["workloads"], results):
        problems = check(r, case["expect"])
        bad += bool(problems)
        regional = ", ".join(f"{k} paused at minute {v}" for k, v in r["paused_at"].items()) or "no pause"
        regional += "".join(f"; {k} {s}" for k, s in r["final"].items() if s in ("unknown", "watching"))
        false = sum(k in case["expect"].get("never_pause", []) for k in r["paused_at"])
        before = ", ".join(f"{k}: {v}" for k, v in r["failures_before_pause"].items()) or "—"
        naive = ", ".join(f"{k} paused at minute {v}" for k, v in r["plain_paused_at"].items()) or "no pause"
        naive += "".join(f"; {k} healthy" for k, n in ((k, case["regions"][k]) for k in r["final"]) if r["final"][k] == "unknown")
        success = "n/a" if r["global_success"] is None else f"{r['global_success']:.2%}"
        print(f"| {r['id']} | {success} | {r['global']} | {regional} | {before} | {false} | {naive} | "
              f"{'yes' if not problems else 'no: ' + '; '.join(problems)} |")
    print(f"\nSmallest volume that can pause a region: {MIN_FAILURES} failed requests in {LONG} minutes.")
    print(f"Smallest volume that can be called healthy: {smallest_healthy(1 - objective)} requests in {LONG} minutes with none failed.")
    if "--demo" in sys.argv:
        data = {"objective": objective, "short": SHORT, "long": LONG, "burn": BURN, "min_failures": MIN_FAILURES,
                "smallest_healthy": smallest_healthy(1 - objective), "workloads": results}
        (HERE / "demo-data.js").write_text("window.REGIONAL = " + json.dumps(data, separators=(",", ":")) + ";\n")
    return int(bad > 0) if "--check" in sys.argv else 0


if __name__ == "__main__":
    sys.exit(main())
