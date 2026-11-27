#!/usr/bin/env python3
"""Report the pucks, samples and experiment plans of an instrument session.

Queries https://graph.diamond.ac.uk/graphql for:

  * every container (puck) of the session, with one row per sample giving
    its position, name and the parent experiment plans
    (experimentDefinition) of its planned experiments
  * samples with issues: those not in any puck, with no experiment
    plans, or both

Usage:
    python puck_report.py cy12345-1

Output is coloured when written to a terminal; use --no-colour (or set
NO_COLOR) to turn it off.

Authentication uses the Cookie header from a logged-in browser session. Set
it in the GRAPH_COOKIE environment variable, or paste it when asked (the
input is hidden).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from getpass import getpass

import requests

GRAPH_URL = "https://graph.diamond.ac.uk/graphql"
PAGE_SIZE = 50

SAMPLE_FIELDS = """
fragment SampleFields on Sample {
  id
  name
  experiments {
    id
    name
    experimentDefinition { id name }
  }
}
"""

CONTAINERS_QUERY = SAMPLE_FIELDS + """
query ($sessions: [InstrumentSessionInput!], $first: Int, $after: String) {
  page: containers(instrumentSessions: $sessions, first: $first, after: $after) {
    edges {
      node {
        id
        barcode
        name
        samplePositions {
          position
          sample { ...SampleFields }
        }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""

SAMPLES_QUERY = SAMPLE_FIELDS + """
query ($sessions: [InstrumentSessionInput!], $first: Int, $after: String) {
  page: samples(instrumentSessions: $sessions, first: $first, after: $after) {
    edges { node { ...SampleFields } }
    pageInfo { hasNextPage endCursor }
  }
}
"""


# --------------------------------------------------------------------------
# GraphQL access
# --------------------------------------------------------------------------

def parse_session(code: str) -> dict:
    """'cy12345-1' -> {'proposalNumber': 12345, 'instrumentSessionNumber': 1}."""
    m = re.fullmatch(r"[a-z]{2}(\d+)-(\d+)", code.strip(), flags=re.IGNORECASE)
    if not m:
        raise ValueError(f"not an instrument session code like cy12345-1: {code!r}")
    return {"proposalNumber": int(m.group(1)), "instrumentSessionNumber": int(m.group(2))}


def graphql(query: str, variables: dict, cookie: str) -> dict:
    response = requests.post(
        GRAPH_URL,
        headers={"Cookie": cookie},
        json={"query": query, "variables": variables},
        timeout=30,
        allow_redirects=False,
    )
    if response.is_redirect:
        raise RuntimeError("Redirected to log in; the cookie may have expired.")
    response.raise_for_status()
    result = response.json()
    if result.get("errors"):
        raise RuntimeError(result["errors"])
    return result["data"]


def fetch_all(query: str, session: dict, cookie: str) -> list[dict]:
    """Follow the connection's cursor until every node has been fetched."""
    nodes, after = [], None
    while True:
        page = graphql(query, {"sessions": [session], "first": PAGE_SIZE, "after": after},
                       cookie)["page"]
        nodes += [edge["node"] for edge in page["edges"]]
        if not page["pageInfo"]["hasNextPage"]:
            return nodes
        after = page["pageInfo"]["endCursor"]


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

# ANSI styles; set_colour() turns them on or off
STYLES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "cyan": "36"}
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_colour = False


def set_colour(enabled: bool) -> None:
    global _colour
    _colour = enabled


def style(text: str, *names: str) -> str:
    if not _colour or not text:
        return text
    return f"\x1b[{';'.join(STYLES[n] for n in names)}m{text}\x1b[0m"


def visible_len(text: str) -> int:
    return len(ANSI_RE.sub("", text))


def plan_names(sample: dict) -> list[str]:
    """Parent experiment plan of each planned experiment, in order."""
    return [exp["experimentDefinition"]["name"]
            for exp in sample.get("experiments") or []
            if exp.get("experimentDefinition")]


def describe_plans(sample: dict) -> str:
    """'PDF RT ×2, XRD' — each plan once, with a count if it is used more than once."""
    counts = Counter(plan_names(sample))
    return ", ".join(name if n == 1 else f"{name} ×{n}" for name, n in counts.items())


def position_key(position):
    try:
        return (0, int(position), "")
    except (TypeError, ValueError):
        return (1, 0, str(position))


def table(headers: list[str], rows: list[list[str]], indent: str = "  ") -> str:
    """Box-drawn table; cells may contain colour codes (ignored for widths)."""
    widths = [max(visible_len(str(c)) for c in col) for col in zip(headers, *rows)]
    bar = style("│", "dim")

    def rule(left, mid, right):
        return indent + style(left + mid.join("─" * (w + 2) for w in widths) + right, "dim")

    def line(cells):
        padded = (str(c) + " " * (w - visible_len(str(c))) for c, w in zip(cells, widths))
        return indent + bar + bar.join(f" {c} " for c in padded) + bar

    return "\n".join([rule("┌", "┬", "┐"),
                      line([style(h, "bold") for h in headers]),
                      rule("├", "┼", "┤"),
                      *map(line, rows),
                      rule("└", "┴", "┘")])


def container_label(container: dict) -> str:
    barcode, name = container.get("barcode") or "", container.get("name") or ""
    if barcode and name and name != barcode:
        return f"{barcode} ({name})"
    return barcode or name or container["id"]


def print_report(code: str, containers: list[dict], samples: list[dict]) -> None:
    pucks = [c for c in containers if c.get("samplePositions")]
    pucks.sort(key=container_label)
    others = len(containers) - len(pucks)

    in_puck: dict[str, dict] = {}
    location: dict[str, str] = {}   # sample id -> "<puck> pos <n>"
    for puck in pucks:
        for pos in puck["samplePositions"]:
            if pos.get("sample"):
                in_puck[pos["sample"]["id"]] = pos["sample"]
                location[pos["sample"]["id"]] = f"{container_label(puck)} pos {pos['position']}"

    print(style(f"Instrument session {code}", "bold")
          + f": {len(pucks)} puck(s), {len(samples)} sample(s)"
          + style(f"; {others} container(s) with no sample positions not shown" if others else "",
                  "dim"))

    for puck in pucks:
        positions = sorted(puck["samplePositions"], key=lambda p: position_key(p["position"]))
        filled = [p for p in positions if p.get("sample")]
        print(f"\n{style(container_label(puck), 'bold', 'cyan')}: "
              f"{len(filled)} of {len(positions)} positions filled")
        rows = [[str(p["position"]), p["sample"]["name"] or "",
                 describe_plans(p["sample"]) or style("(no experiment plans)", "yellow")]
                if p.get("sample") else [style(str(p["position"]), "dim"), style("(empty)", "dim"), ""]
                for p in positions]
        print(table(["Pos", "Sample", "Experiment plans"], rows))

    # Every sample seen, from the session or from its pucks. A sample has an
    # issue if it is not in a puck, has no experiment plans, or both.
    everything = {s["id"]: s for s in samples} | in_puck
    issues = []
    for s in everything.values():
        problems = []
        if s["id"] not in in_puck:
            problems.append("not in a puck")
        if not plan_names(s):
            problems.append("no experiment plans")
        if problems:
            issues.append((s, problems))
    # samples with both problems first, then by name
    issues.sort(key=lambda item: (-len(item[1]), item[0]["name"] or ""))
    heading = f"Samples with issues: {len(issues)}"
    print("\n" + style(heading, "bold", "red" if issues else "green"))
    if issues:
        issue_colour = {"not in a puck": "red", "no experiment plans": "yellow"}
        print(table(["Sample", "Issue", "Puck", "Experiment plans"],
                    [[s["name"] or "",
                      ", ".join(style(p, issue_colour[p]) for p in problems),
                      location.get(s["id"]) or style("—", "dim"),
                      describe_plans(s)] for s, problems in issues]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", help="instrument session, e.g. cy12345-1")
    ap.add_argument("--no-colour", "--no-color", action="store_true",
                    help="plain output (default: colour when writing to a terminal)")
    args = ap.parse_args(argv)
    set_colour(sys.stdout.isatty() and not args.no_colour and not os.environ.get("NO_COLOR"))

    try:
        session = parse_session(args.session)
    except ValueError as exc:
        ap.error(str(exc))
    cookie = os.environ.get("GRAPH_COOKIE") or getpass("Paste the Cookie header: ")

    containers = fetch_all(CONTAINERS_QUERY, session, cookie)
    samples = fetch_all(SAMPLES_QUERY, session, cookie)
    print_report(args.session.strip(), containers, samples)
    return 0


if __name__ == "__main__":
    sys.exit(main())
