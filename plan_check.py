#!/usr/bin/env python3
"""Check that every planned experiment of a session has a data collection.

For beamline staff after the experiment. The plan comes from the Diamond
GraphQL API: every experiment plan (experimentDefinition) of the session and
the samples planned with it (one Experiment per sample and plan). The data
collections come from tiled (alignment runs such as sample centring are
left out): each run's start document records the GraphQL
IDs of its sample (sample_info.id) and plan (experiment_definition.id).

Each planned experiment (sample + plan) is marked:

  ✅ collected  at least one data collection run that ended with success
  ⚠️  attempted  runs exist, but none ended with success (failed or aborted)
  ❌ missing    no runs at all

Runs are also listed when they match nothing in the plan:

  * unplanned: they have GraphQL IDs, but that sample + plan pair is not a
    planned experiment (e.g. a sample measured with another plan, or an
    experiment deleted after the run)
  * auxiliary: no GraphQL IDs; added automatically (backgrounds, empty
    capillaries, standards...). Shown for information only.

Usage:
    python plan_check.py cy12345-1

Authentication for GraphQL uses the Cookie header from a logged-in browser
session: set GRAPH_COOKIE, or paste it when asked (the input is hidden).
Exit status: 0 if every planned experiment was collected, 1 if any was
not, 2 if the session could not be checked (e.g. it has no runs in tiled).

Output is coloured when written to a terminal; use --no-colour (or set
NO_COLOR) to turn it off.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from getpass import getpass

from puck_report import (container_label, fetch_all, parse_session, position_key,
                         set_colour, style, table)
from tiled_runs import SessionNotInTiled, load_scans

PLANS_QUERY = """
query ($sessions: [InstrumentSessionInput!]!, $first: Int, $after: String) {
  page: experimentDefinitions(instrumentSessions: $sessions, first: $first, after: $after) {
    edges {
      node {
        id
        name
        experiments {
          id
          deleted
          sample {
            id
            name
            container { id barcode name }
            positionInContainer { position }
          }
        }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""

# Alignment runs (sample centring) are a means to an end, not data
# collections: they are dropped when the runs are read.
ALIGNMENT_PLANS = {"centre_sample"}
ALIGNMENT_SCAN_TYPES = {"Centring"}
MAX_SCANS_SHOWN = 8

STATUS = {   # status -> (emoji, label, colour)
    "collected": ("✅", "collected", "green"),
    "attempted": ("⚠️ ", "attempted", "yellow"),
    "missing": ("❌", "missing", "red"),
}


@dataclass
class Run:
    scan_id: int
    sample_id: str | None
    sample_name: str
    plan_id: str | None
    plan_name: str
    bluesky_plan: str
    scan_type: str
    exit_status: str

    @property
    def good(self) -> bool:
        return self.exit_status == "success"


@dataclass
class Planned:
    plan_name: str
    sample: dict
    copies: int = 1              # same sample planned more than once with this plan
    runs: list[Run] = field(default_factory=list)

    @property
    def status(self) -> str:
        if any(r.good for r in self.runs):
            return "collected"
        return "attempted" if self.runs else "missing"


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------

def read_runs(beamline: str, session: str) -> list[Run]:
    frame = load_scans(beamline, session).reset_index()
    frame = frame.astype(object).where(frame.notna(), None)
    return [Run(scan_id=int(r["scan_id"]),
                sample_id=r["sample_id"] or None,
                sample_name=str(r["sample_name"] or ""),
                plan_id=r["experiment_plan_id"] or None,
                plan_name=str(r["experiment_plan"] or ""),
                bluesky_plan=str(r["plan_name"] or ""),
                scan_type=str(r["scan_type"] or ""),
                exit_status=str(r["exit_status"] or ""))
            for r in frame.to_dict("records")
            if r["plan_name"] not in ALIGNMENT_PLANS
            and r["scan_type"] not in ALIGNMENT_SCAN_TYPES]


def planned_experiments(plans: list[dict]) -> dict[tuple[str, str], Planned]:
    """{(sample id, plan id): Planned} for every non-deleted experiment."""
    planned: dict[tuple[str, str], Planned] = {}
    for plan in plans:
        for exp in plan.get("experiments") or []:
            if exp.get("deleted") or not exp.get("sample"):
                continue
            key = (exp["sample"]["id"], plan["id"])
            if key in planned:
                planned[key].copies += 1
            else:
                planned[key] = Planned(plan_name=plan["name"], sample=exp["sample"])
    return planned


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

def puck_position(sample: dict) -> str:
    container = sample.get("container")
    position = (sample.get("positionInContainer") or {}).get("position")
    if not container:
        return style("not in a puck", "yellow")
    return container_label(container) + (f" pos {position}" if position is not None else "")


def sample_sort_key(p: Planned):
    container = p.sample.get("container")
    position = (p.sample.get("positionInContainer") or {}).get("position")
    return (container is None, container_label(container) if container else "",
            position_key(position), p.sample.get("name") or "")


def describe_runs(runs: list[Run]) -> str:
    """'100991 100995 (abort)' with failures in red."""
    collections = sorted(runs, key=lambda r: r.scan_id)
    parts = [str(r.scan_id) if r.good
             else style(f"{r.scan_id} ({r.exit_status or 'no stop'})", "red")
             for r in collections[:MAX_SCANS_SHOWN]]
    if len(collections) > MAX_SCANS_SHOWN:
        parts.append(style(f"+{len(collections) - MAX_SCANS_SHOWN} more", "dim"))
    return " ".join(parts) or style("no data collection", "dim")


def status_cell(status: str) -> str:
    _, label, colour = STATUS[status]
    return style(label, colour, "bold")


def print_report(code: str, plans: list[dict], runs: list[Run]) -> int:
    planned = planned_experiments(plans)
    auxiliary = [r for r in runs if not r.sample_id and not r.plan_id]
    unplanned = []
    for run in runs:
        if not run.sample_id and not run.plan_id:
            continue
        match = planned.get((run.sample_id, run.plan_id))
        if match:
            match.runs.append(run)
        else:
            unplanned.append(run)

    counts = {s: sum(p.status == s for p in planned.values()) for s in STATUS}

    print(style(f"🔬 {code}", "bold") + style(" · planned experiments vs data collections", "dim"))
    print(f"   {len(plans)} experiment plan(s), {len(planned)} planned experiment(s) in GraphQL; "
          f"{len(runs)} data collection run(s) in tiled")
    print("   " + "   ".join(style(f"{STATUS[s][0]} {counts[s]} {STATUS[s][1]}", STATUS[s][2], "bold")
                            for s in STATUS))

    # One table per experiment plan
    by_plan: dict[str, list[Planned]] = defaultdict(list)
    for (_, plan_id), p in planned.items():
        by_plan[plan_id].append(p)
    for plan in sorted(plans, key=lambda p: p["name"]):
        members = sorted(by_plan.get(plan["id"], []), key=sample_sort_key)
        done = sum(p.status == "collected" for p in members)
        if not members:
            print(f"\n📋 {style(plan['name'], 'bold', 'cyan')}: "
                  + style("no samples planned with this plan", "dim"))
            continue
        badge = "✅" if done == len(members) else "⚠️ " if done else "❌"
        print(f"\n📋 {style(plan['name'], 'bold', 'cyan')}: {badge} {done} of {len(members)} collected")
        print(table(["Status", "Sample", "Puck", "Scans"],
                    [[status_cell(p.status),
                      (p.sample.get("name") or "") + (style(f" ×{p.copies} planned", "dim")
                                                       if p.copies > 1 else ""),
                      puck_position(p.sample),
                      describe_runs(p.runs)] for p in members]))

    # Quick list of what needs a look
    todo = sorted((p for p in planned.values() if p.status != "collected"),
                  key=lambda p: (p.status != "missing", p.plan_name, sample_sort_key(p)))
    print()
    if todo:
        print(style(f"🚩 Needs attention: {len(todo)}", "bold", "red"))
        print(table(["Status", "Plan", "Sample", "Puck", "Scans"],
                    [[status_cell(p.status), p.plan_name, p.sample.get("name") or "",
                      puck_position(p.sample), describe_runs(p.runs)] for p in todo]))
    else:
        print(style("🎉 Every planned experiment has a successful data collection.", "bold", "green"))

    # Runs with GraphQL IDs that match no planned experiment
    if unplanned:
        groups: dict[tuple, list[Run]] = defaultdict(list)
        for r in unplanned:
            groups[(r.sample_name, r.plan_name, r.sample_id, r.plan_id)].append(r)
        print("\n" + style(f"❓ Unplanned runs: {len(unplanned)}", "bold", "yellow")
              + style("  (sample + plan not a planned experiment in GraphQL)", "dim"))
        print(table(["Sample", "Plan", "Why", "Scans"],
                    [[sample or style("—", "dim"), plan or style("—", "dim"),
                      why_unplanned(sid, pid, planned), describe_runs(rs)]
                     for (sample, plan, sid, pid), rs in sorted(groups.items(),
                                                                key=lambda kv: kv[1][0].scan_id)]))

    # Auxiliary runs, for information
    if auxiliary:
        groups = defaultdict(list)
        for r in auxiliary:
            groups[(r.sample_name, r.plan_name)].append(r)
        print("\n" + style(f"🧪 Auxiliary runs: {len(auxiliary)}", "bold")
              + style("  (no GraphQL IDs: backgrounds, standards...)", "dim"))
        print(table(["Sample", "Plan", "Scans"],
                    [[sample or style("(no sample info)", "dim"), plan or style("—", "dim"),
                      describe_runs(rs)]
                     for (sample, plan), rs in sorted(groups.items(),
                                                      key=lambda kv: kv[1][0].scan_id)]))

    return 1 if todo else 0


def why_unplanned(sample_id, plan_id, planned) -> str:
    samples = {s for s, _ in planned}
    plans = {p for _, p in planned}
    if not sample_id or not plan_id:
        return f"no {'sample' if not sample_id else 'plan'} ID"
    if sample_id in samples and plan_id in plans:
        return "sample not planned with this plan"
    if sample_id not in samples and plan_id not in plans:
        return "neither sample nor plan is in this session's plans"
    return ("sample has no planned experiments" if sample_id not in samples
            else "plan not in this session")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", help="instrument session, e.g. cy12345-1")
    ap.add_argument("--beamline", default="i15-1", help="beamline (default: i15-1)")
    ap.add_argument("--no-colour", "--no-color", action="store_true",
                    help="plain output (default: colour when writing to a terminal)")
    args = ap.parse_args(argv)
    set_colour(sys.stdout.isatty() and not args.no_colour and not os.environ.get("NO_COLOR"))

    code = args.session.strip()
    try:
        session = parse_session(code)
    except ValueError as exc:
        ap.error(str(exc))
    # Tiled first, so nobody pastes a cookie for a session with no runs
    try:
        runs = read_runs(args.beamline, code)
    except SessionNotInTiled as exc:
        print(style(f"❌ {exc}", "red"), file=sys.stderr)
        return 2
    cookie = os.environ.get("GRAPH_COOKIE") or getpass("Paste the Cookie header: ")

    plans = fetch_all(PLANS_QUERY, session, cookie)
    return print_report(code, plans, runs)


if __name__ == "__main__":
    sys.exit(main())
