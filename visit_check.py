#!/usr/bin/env python3
"""End-of-session report for an i15-1 instrument session.

The runs of the session are read from tiled (the same query as the Streamlit
app, see tiled_runs.py). For every scan that is either in tiled or has a
processing workflow under <visit>/processed, this collects:

  * the tiled metadata (sample, scan type, exit_status, Qmax, energy, times)
  * the report.json status, failed stages, error and warnings
  * the number of bad pixels in detector_corrections.h5
    (sum of corrections/bad_pixel_mask), checked against the report's
    detector_fit.bad_pixels

and flags any disagreement. Report lookup order per scan:
  1. <visit>/processed/i15-1-<scan>/report.json   (symlink to the latest run)
  2. newest <visit>/processed/workflows/i15-1-<scan>/*/report.json
     (failed runs only appear here)

Outputs, all under <visit>/processing (or the --output directory):
  outputs/q/i15-1-<scan>_q.xy, outputs/tth/i15-1-<scan>_tth.xy
                                     pattern files of completed scans
  outputs/<session>_report.html      self-contained HTML report
                                     (email text for users: docs/visit_check_email.md)
  outputs/<session>_summary.csv      per-scan table
  <session>_outputs.zip              zip of the outputs directory

Usage:
    python visit_check.py cy41669-3
    python visit_check.py cy41669-3 --visit /dls/i15-1/data/2026/cy41669-3
    python visit_check.py cy41669-3 --output ~/reports/cy41669-3

The visit directory defaults to /dls/<beamline>/data/<year>/<session>.
Requires h5py (only for the bad-pixel count; use --no-h5 to skip).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from html import escape
from dataclasses import dataclass, field, fields
from pathlib import Path

from tiled_runs import load_scans

SCAN_RE = re.compile(r"^i15-1-(\d+)$")
OK_STAGE = {"passed", "skipped", "not_requested"}
# report.json statuses whose pattern files are usable
DONE_STATUSES = {"completed", "completed_with_warnings"}


@dataclass
class ScanResult:
    scan_id: int
    in_tiled: bool = False
    sample_name: str = ""
    scan_type: str = ""
    exit_status: str = ""                    # stop document exit_status
    qmax_planned: float | None = None        # experiment_definition q_max (Å^-1)
    time_planned_s: float | None = None      # experiment_definition time_per_pdf
    energy_kev: float | None = None          # from geometry_calibration wavelength
    time_actual_s: float | None = None       # stop time - start time
    report_source: str = ""          # processed / workflows / none
    report_path: str = ""
    n_workflow_runs: int = 0
    report_status: str = ""
    current_stage: str = ""
    failed_stages: str = ""
    error: str = ""
    warnings: str = ""
    integrity_status: str = ""
    bad_pixels_report: int | None = None
    bad_pixels_h5: int | None = None        # multi-point scans: highest over the points
    bad_pixels_points: str = ""             # multi-point scans: e.g. "310–318 over 5 points"
    flags: list[str] = field(default_factory=list)

    def as_row(self) -> dict:
        row = {f.name: getattr(self, f.name) for f in fields(self)}
        row["flags"] = "; ".join(self.flags)
        return row


# --------------------------------------------------------------------------
# Readers
# --------------------------------------------------------------------------

# Scans matching any of these (run field, value) pairs are centring scans:
# they are expected to produce little output, so they are left out of the
# checks and the report entirely (only a count is shown).
CENTRING = {("plan_name", "centre_sample"), ("scan_type", "Centring")}


def is_centring(row: dict | None) -> bool:
    return bool(row) and any(str(row.get(col) or "").strip() == val for col, val in CENTRING)


def read_runs_tiled(beamline: str, session: str) -> dict[int, dict]:
    """Return {scan_id: run fields} for every run of the session in tiled.

    Missing values (NaN/NaT from pandas) are turned into None.
    """
    frame = load_scans(beamline, session).reset_index()
    frame = frame.astype(object).where(frame.notna(), None)
    return {int(r["scan_id"]): r for r in frame.to_dict("records")}


def to_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def find_visit(beamline: str, session: str) -> Path | None:
    """Default visit directory: /dls/<beamline>/data/<year>/<session> (newest year)."""
    hits = sorted(Path(f"/dls/{beamline}/data").glob(f"*/{session}"))
    hits = [p for p in hits if p.is_dir()]
    return hits[-1] if hits else None


def find_report(processed: Path, scan_id: int) -> tuple[Path | None, str, int]:
    """Locate the report.json for a scan. Returns (path, source, n_workflow_runs)."""
    wf_dir = processed / "workflows" / f"i15-1-{scan_id}"
    wf_reports = sorted(wf_dir.glob("*/report.json"), key=lambda p: p.stat().st_mtime)
    main = processed / f"i15-1-{scan_id}" / "report.json"
    if main.exists():
        return main, "processed", len(wf_reports)
    if wf_reports:
        return wf_reports[-1], "workflows", len(wf_reports)
    return None, "none", 0


def summarise_warnings(items) -> list[str]:
    out = []
    for w in items or []:
        out.append(w if isinstance(w, str) else json.dumps(w, sort_keys=True))
    return out


def read_report(path: Path) -> dict:
    """Pull the fields we care about out of an eiger_extraction_report_v1 file."""
    r = json.loads(path.read_text())
    failed = [f"{name}={s.get('status')}" for name, s in r.get("stages", {}).items()
              if s.get("status") not in OK_STAGE]
    err = r.get("error") or {}
    error = f"{err.get('type', '')}: {err.get('message', '')}".strip(": ") if err else ""
    warnings = summarise_warnings(r.get("warnings"))
    diag = r.get("diagnostics") or {}
    warnings += [f"diagnostics: {w}" for w in summarise_warnings(diag.get("warnings"))]
    warnings += [f"diagnostics skip: {w}" for w in summarise_warnings(diag.get("skips"))]
    return {
        "report_status": r.get("status", ""),
        "current_stage": r.get("current_stage", ""),
        "failed_stages": ", ".join(failed),
        "error": error,
        "warnings": warnings,
        "integrity_status": (r.get("integrity_checks") or {}).get("status", ""),
        "bad_pixels_report": (r.get("detector_fit") or {}).get("bad_pixels"),
    }


def count_bad_pixels(h5_path: Path, dataset: str = "corrections/bad_pixel_mask") -> int:
    import h5py  # imported lazily so the rest works without h5py
    import numpy as np
    with h5py.File(h5_path, "r") as h:
        return int(np.count_nonzero(h[dataset][()]))


# --------------------------------------------------------------------------
# Main check
# --------------------------------------------------------------------------

def check_visit(visit: Path, runs: dict[int, dict], read_h5: bool = True,
                include_centring: bool = False) -> tuple[list[ScanResult], list[int]]:
    """Check every scan. Returns (results, centring_scan_ids_skipped).

    runs is {scan_id: run fields} as returned by read_runs_tiled().
    """
    processed = visit / "processed"
    centring = [] if include_centring else sorted(s for s, row in runs.items() if is_centring(row))

    # Scans with a processing workflow (directories with only png previews are ignored)
    processed_scans = set()
    for p in list(processed.glob("i15-1-*")) + list((processed / "workflows").glob("i15-1-*")):
        m = SCAN_RE.match(p.name)
        if m and p.is_dir():
            sid = int(m.group(1))
            if find_report(processed, sid)[0] is not None:
                processed_scans.add(sid)

    results = []
    for sid in sorted((set(runs) | processed_scans) - set(centring)):
        res = ScanResult(scan_id=sid)
        row = runs.get(sid)
        if row:
            res.in_tiled = True
            res.sample_name = str(row.get("sample_name") or "")
            res.scan_type = str(row.get("scan_type") or "")
            res.exit_status = str(row.get("exit_status") or "")
            res.qmax_planned = to_float(row.get("qmax"))
            res.time_planned_s = to_float(row.get("time_per_pdf"))
            res.energy_kev = to_float(row.get("energy_kev"))
            res.time_actual_s = to_float(row.get("elapsed time (s)"))

        path, source, nruns = find_report(processed, sid)
        res.report_source, res.n_workflow_runs = source, nruns
        if path is not None:
            res.report_path = str(path)
            info = read_report(path)
            for k, v in info.items():
                setattr(res, k, "; ".join(v) if k == "warnings" else v)
            if read_h5:
                h5 = path.parent / "detector_corrections.h5"
                # Multi-point scans have one per point, in point_<n>_<label>/
                point_h5 = sorted(path.parent.glob("point_*/detector_corrections.h5"))
                if h5.exists():
                    try:
                        res.bad_pixels_h5 = count_bad_pixels(h5)
                    except Exception as exc:  # noqa: BLE001
                        res.flags.append(f"h5 read error: {exc}")
                elif point_h5:
                    counts = []
                    for p in point_h5:
                        try:
                            counts.append(count_bad_pixels(p))
                        except Exception as exc:  # noqa: BLE001
                            res.flags.append(f"h5 read error ({p.parent.name}): {exc}")
                    if counts:
                        res.bad_pixels_h5 = max(counts)
                        res.bad_pixels_points = (f"{min(counts)}–{max(counts)} over "
                                                 f"{len(counts)} points")
                elif is_done(res):
                    res.flags.append("detector_corrections.h5 missing")

        flag(res)
        results.append(res)
    return results, centring


def flag(res: ScanResult) -> None:
    """Record disagreements between tiled and the processing outputs."""
    ok_run = res.exit_status.lower() == "success"
    run_status = res.exit_status or "no exit_status"
    completed = is_done(res)
    if not res.in_tiled:
        res.flags.append("processed but not in tiled")
    if res.report_source == "none":
        res.flags.append("in tiled but no processing report")
        return
    if res.in_tiled and ok_run and not completed:
        res.flags.append(f"run success but report {res.report_status or 'unknown'}")
    if res.in_tiled and not ok_run and completed:
        res.flags.append(f"run {run_status} but report completed")
    if res.in_tiled and not ok_run and not completed:
        res.flags.append(f"failed in both (run {run_status}, report {res.report_status})")
    if res.error:
        res.flags.append("report error")
    if res.failed_stages:
        res.flags.append("non-passing stages")
    if res.warnings:
        res.flags.append("report warnings")
    if completed and res.integrity_status and res.integrity_status != "passed":
        res.flags.append(f"integrity {res.integrity_status}")
    if (res.bad_pixels_h5 is not None and res.bad_pixels_report is not None
            and res.bad_pixels_h5 != res.bad_pixels_report):
        res.flags.append("bad pixel count mismatch (h5 vs report)")


# Output files to collect: {subdirectory: filename in the processing directory}
PATTERN_FILES = {"q": "pattern_q.xy", "tth": "pattern_tth.xy"}

# Multi-point scans (e.g. temperature series) write point_<n>_<label>_<key>.xy
# instead of pattern_<key>.xy, e.g. point_01_267C_q.xy
POINT_RE = re.compile(r"point_(\d+)_(.+)_(q|tth)\.xy$")


def point_files(scan_dir: Path, key: str) -> list[tuple[int, str, Path]]:
    """[(n, label, path)] for a scan's per-point pattern files, sorted by point number."""
    found = []
    for path in scan_dir.glob(f"point_*_{key}.xy"):
        m = POINT_RE.match(path.name)
        if m and m.group(3) == key:
            found.append((int(m.group(1)), m.group(2), path))
    return sorted(found)


def label_temperature(label: str) -> float | None:
    """Temperature from a point label such as 267C or -12.5C (None if there isn't one)."""
    m = re.search(r"-?\d+(?:\.\d+)?", label)
    return float(m.group()) if m else None


def collect_outputs(results: list[ScanResult], dest: Path,
                    files: dict[str, str] = PATTERN_FILES) -> dict[str, int]:
    """Copy each completed scan's pattern files into dest/<key>/i15-1-<scan>_<key>.xy.

    e.g. processed/i15-1-101033/pattern_q.xy -> dest/q/i15-1-101033_q.xy
    Multi-point scans have no pattern file; their point files are copied instead,
    e.g. processed/i15-1-102474/point_01_267C_q.xy -> dest/q/i15-1-102474/point_01_267C_q.xy
    Symlinks are followed, so the real file contents are copied. Existing
    copies are overwritten. Missing files are added to the scan's flags.
    """
    counts = {key: 0 for key in files}
    for key in files:
        (dest / key).mkdir(parents=True, exist_ok=True)
    for res in results:
        if not is_done(res):
            continue
        src_dir = Path(res.report_path).parent
        for key, name in files.items():
            src = src_dir / name
            if not src.exists():
                points = point_files(src_dir, key)
                if not points:
                    res.flags.append(f"{name} missing")
                    continue
                (dest / key / f"i15-1-{res.scan_id}").mkdir(exist_ok=True)
                for _, _, path in points:
                    shutil.copyfile(path, dest / key / f"i15-1-{res.scan_id}" / path.name)
                counts[key] += 1
                continue
            suffix = Path(name).suffix
            shutil.copyfile(src, dest / key / f"i15-1-{res.scan_id}_{key}{suffix}")
            counts[key] += 1
    return counts


SHIFT_HOURS = 8

# Text to send to users with the zip; printed at the end of a run
EMAIL_TEMPLATE_URL = ("https://github.com/keeble/bluesky-session-summariser/"
                      "blob/main/docs/visit_check_email.md")


@dataclass
class Beamtime:
    used_s: float          # sum of the busy blocks + setup allowance
    runs_s: float          # sum of the busy blocks
    setup_s: float         # fixed allowance for setup and overheads
    span_s: float          # last end - first start
    gaps: list             # [(end of block, start of next block)] longer than the threshold
    gap_threshold_s: float
    n_runs: int


def estimate_beamtime(runs: dict[int, dict], gap_hours: float = 1.0,
                      setup_hours: float = 1.0) -> Beamtime | None:
    """Estimate the beamtime used from the run start/stop times in tiled.

    Starts from (last end - first start) and removes every idle gap between
    runs that is longer than gap_hours, on the assumption that the beamline
    was being used for something else then. Shorter gaps (sample changes,
    setup, centring...) are counted as used. setup_hours is then added once
    for setup and overheads that tiled does not record. All runs count, centring
    included. A run with no stop time (e.g. still running) counts as ending
    at its start.
    """
    from datetime import timedelta
    spans = []
    for row in runs.values():
        start = row.get("start_time")
        if start is None:
            continue
        elapsed = to_float(row.get("elapsed time (s)")) or 0.0
        spans.append((start, start + timedelta(seconds=elapsed)))
    if not spans:
        return None
    spans.sort()
    threshold = gap_hours * 3600
    used, gaps = 0.0, []
    block_start, block_end = spans[0]
    for start, end in spans[1:]:
        if (start - block_end).total_seconds() > threshold:
            used += (block_end - block_start).total_seconds()
            gaps.append((block_end, start))
            block_start = start
        block_end = max(block_end, end)
    used += (block_end - block_start).total_seconds()
    span = (block_end - spans[0][0]).total_seconds()
    setup = setup_hours * 3600
    return Beamtime(used + setup, used, setup, span, gaps, threshold, len(spans))


def fmt_hours(seconds: float) -> str:
    return f"{seconds / 3600:.1f} h"


def fmt_shifts(seconds: float) -> str:
    return f"{seconds / 3600 / SHIFT_HOURS:.1f} shifts"


def describe_beamtime(bt: Beamtime) -> list[str]:
    """Lines explaining the beamtime estimate (for the console and HTML tooltip)."""
    lines = [f"{fmt_hours(bt.used_s)} = {fmt_hours(bt.runs_s)} of runs "
             f"+ {fmt_hours(bt.setup_s)} setup/overheads; "
             f"1 shift = {SHIFT_HOURS} h",
             f"first start to last end: {fmt_hours(bt.span_s)} over {bt.n_runs} runs"]
    if bt.gaps:
        lines.append(f"excluded {len(bt.gaps)} gap(s) longer than {fmt_hours(bt.gap_threshold_s)}: "
                     f"{fmt_hours(bt.span_s - bt.runs_s)}")
        for a, b in bt.gaps:
            lines.append(f"  {a:%Y-%m-%d %H:%M} to {b:%Y-%m-%d %H:%M} UTC "
                         f"({fmt_hours((b - a).total_seconds())})")
    return lines


def zip_outputs(outputs: Path, zip_path: Path) -> Path:
    """Zip the outputs directory; entries are stored as outputs/... ."""
    base = zip_path.with_suffix("")
    return Path(shutil.make_archive(str(base), "zip", root_dir=outputs.parent,
                                    base_dir=outputs.name))


def write_csv(results: list[ScanResult], out: Path) -> None:
    rows = [r.as_row() for r in results]
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def print_summary(results: list[ScanResult], centring: list[int] = (),
                  beamtime: Beamtime | None = None) -> None:
    n_tiled = sum(r.in_tiled for r in results)
    n_rep = sum(r.report_source != "none" for r in results)
    n_done = sum(is_done(r) for r in results)
    print(f"{len(results)} scans: {n_tiled} in tiled, {n_rep} with reports, {n_done} completed")
    if centring:
        print(f"{len(centring)} centring scans skipped")
    if beamtime:
        print(f"beamtime used (estimate): {fmt_hours(beamtime.used_s)} "
              f"({fmt_shifts(beamtime.used_s)})")
        for line in describe_beamtime(beamtime):
            print(f"  {line}")
    bp = [r.bad_pixels_h5 for r in results if r.bad_pixels_h5 is not None]
    if bp:
        print(f"bad pixels: min {min(bp)}, max {max(bp)}, mean {sum(bp)/len(bp):.1f} over {len(bp)} scans")
    groups = group_flagged(results)
    print(f"\n{sum(len(g['ids']) for g in groups)} flagged scan(s), grouped by identical problem:")
    for g in groups:
        print(f"\n  {g['label']}" + (f"  [{', '.join(g['names'])}]" if g["names"] else ""))
        print(f"      flags: {g['flags']}")
        if g["error"]:
            print(f"      error: {g['error']}")
        if g["warnings"]:
            print(f"      warnings: {g['warnings']}")


def group_flagged(results: list[ScanResult]) -> list[dict]:
    """Group flagged scans that share exactly the same flags/error/warnings."""
    groups: dict[tuple, list[ScanResult]] = {}
    for r in results:
        if r.flags:
            groups.setdefault(("; ".join(r.flags), r.error[:300], r.warnings[:300]), []).append(r)
    out = []
    for (flags, error, warnings), members in groups.items():
        ids = [r.scan_id for r in members]
        label = ", ".join(map(str, ids)) if len(ids) <= 6 else f"{len(ids)} scans ({ids[0]}..{ids[-1]})"
        names = sorted({r.sample_name or r.scan_type for r in members} - {""})
        out.append(dict(ids=ids, label=label, names=names, flags=flags, error=error,
                        warnings=warnings, in_tiled=any(r.in_tiled for r in members),
                        processed=all(is_done(r) for r in members)))
    # scans without a pattern first, then other catalogued scans, then the bigger groups
    out.sort(key=lambda g: (g["processed"], not g["in_tiled"], -len(g["ids"])))
    return out


# --------------------------------------------------------------------------
# HTML report (single self-contained file: no internet, no extra packages)
# --------------------------------------------------------------------------

TYPE_COLOURS = ["#2a78d6", "#e0752d", "#1a9e77", "#b4469c", "#8a6d1f", "#5c6bc0"]


def read_xy(path: Path, max_points: int = 240) -> list[tuple[float, float]]:
    """Read a 2-column .xy file (skipping # comments), reduced to ~max_points.

    Uses min/max binning rather than plain decimation, so narrow Bragg peaks
    keep their true height instead of being aliased away.
    """
    pts = []
    with open(path) as fh:
        for line in fh:
            parts = line.split()
            if len(parts) >= 2 and not line.lstrip().startswith("#"):
                try:
                    pts.append((float(parts[0]), float(parts[1])))
                except ValueError:
                    pass
    if len(pts) <= max_points:
        return pts
    n_bins = max(1, max_points // 2)
    out = []
    for b in range(n_bins):
        chunk = pts[b * len(pts) // n_bins:(b + 1) * len(pts) // n_bins]
        if not chunk:
            continue
        lo = min(chunk, key=lambda p: p[1])
        hi = max(chunk, key=lambda p: p[1])
        out.extend(sorted({lo, hi}))  # keep x order within the bin
    return out


def svg_sparkline(pts, width=180, height=40, extra=(), title="") -> str:
    """Small line plot of pts; extra is [(pts, css class)] drawn on the same axes."""
    curves = [(p, c) for p, c in [(pts, "")] + list(extra) if len(p) >= 2]
    if not curves:
        return ""
    xs = [x for p, _ in curves for x, _ in p]
    ys = [y for p, _ in curves for _, y in p]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    sx = (width - 2) / ((x1 - x0) or 1)
    sy = (height - 4) / ((y1 - y0) or 1)
    lines = "".join(
        f'<polyline{f" class={chr(34)}{c}{chr(34)}" if c else ""} points="'
        + " ".join(f"{1 + (x - x0) * sx:.1f},{height - 2 - (y - y0) * sy:.1f}" for x, y in p) + '"/>'
        for p, c in curves)
    tip = f"<title>{title}</title>" if title else ""
    return (f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}">'
            f'{tip}{lines}</svg>')


def svg_points_sparkline(points: list[tuple[int, str, Path]]) -> str:
    """First and last point of a multi-point scan, the colder one blue and the hotter one red."""
    (_, l0, p0), (_, l1, p1) = points[0], points[-1]
    t0, t1 = label_temperature(l0), label_temperature(l1)
    first_hot = t0 is not None and t1 is not None and t0 > t1
    c0, c1 = ("hot", "cold") if first_hot else ("cold", "hot")
    if len(points) == 1:
        return svg_sparkline([], extra=[(read_xy(p0), c0)], title=escape(l0))
    title = escape(f"{len(points)} points: {l0} (first, {'red' if first_hot else 'blue'}) to "
                   f"{l1} (last, {'blue' if first_hot else 'red'})")
    return svg_sparkline([], extra=[(read_xy(p0), c0), (read_xy(p1), c1)], title=title)


def svg_bad_pixels(results: list[ScanResult], colours: dict[str, str]) -> str:
    """Scatter + line of bad-pixel count per scan, coloured by scan type."""
    from html import escape
    pts = [r for r in results if r.bad_pixels_h5 is not None]
    if not pts:
        return "<p class='muted'>No detector_corrections.h5 files read.</p>"
    W, H, L, R, T, B = 900, 260, 50, 15, 15, 40
    ymax = max(r.bad_pixels_h5 for r in pts)
    ymax = (int(ymax * 1.1) // 10 + 1) * 10
    n = len(pts)
    def X(i): return L + (W - L - R) * (i / max(n - 1, 1))
    def Y(v): return T + (H - T - B) * (1 - v / ymax)
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid meet" role="img" '
           f'aria-label="Bad pixels per scan">']
    for k in range(0, 5):
        v = ymax * k / 4
        out.append(f'<line class="grid" x1="{L}" x2="{W - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}"/>'
                   f'<text class="axis" x="{L - 6}" y="{Y(v) + 4:.1f}" text-anchor="end">{v:.0f}</text>')
    out.append('<polyline class="trend" points="' +
               " ".join(f"{X(i):.1f},{Y(r.bad_pixels_h5):.1f}" for i, r in enumerate(pts)) + '"/>')
    label_every = max(1, n // 10)
    for i, r in enumerate(pts):
        c = colours.get(r.scan_type, "#888")
        tip = escape(f"{r.scan_id} · {r.sample_name or r.scan_type} · {r.bad_pixels_h5} bad pixels"
                     + (f" (highest; {r.bad_pixels_points})" if r.bad_pixels_points else ""))
        out.append(f'<circle cx="{X(i):.1f}" cy="{Y(r.bad_pixels_h5):.1f}" r="4.5" fill="{c}">'
                   f'<title>{tip}</title></circle>')
        if i % label_every == 0 or i == n - 1:
            out.append(f'<text class="axis" x="{X(i):.1f}" y="{H - B + 18}" text-anchor="middle">{r.scan_id}</text>')
    out.append(f'<text class="axis" x="{(L + W - R) / 2}" y="{H - 4}" text-anchor="middle">scan</text>')
    out.append("</svg>")
    return "".join(out)


def is_done(res) -> bool:
    """True if processing produced usable outputs (possibly with warnings)."""
    return res.report_status in DONE_STATUSES


def status_pill(text: str, good: bool, warn: bool = False) -> str:
    from html import escape
    cls = "warn" if good and warn else "ok" if good else "bad"
    return f'<span class="pill {cls}">{escape(text or "—")}</span>'


def write_html(results: list[ScanResult], out: Path, visit: Path, session: str,
               beamline: str, centring: list[int] = (), beamtime: Beamtime | None = None) -> None:
    from datetime import datetime
    from html import escape

    catalogued = [r for r in results if r.in_tiled]
    extra = [r for r in results if not r.in_tiled]
    bp = [r.bad_pixels_h5 for r in results if r.bad_pixels_h5 is not None]
    groups = group_flagged(results)

    types = []
    for r in catalogued:
        if r.scan_type and r.scan_type not in types:
            types.append(r.scan_type)
    colours = {t: TYPE_COLOURS[i % len(TYPE_COLOURS)] for i, t in enumerate(types)}

    def tile(value, label, cls="", title=""):
        tip = f' title="{escape(title)}"' if title else ""
        return (f'<div class="tile {cls}"{tip}><div class="v">{value}</div>'
                f'<div class="l">{escape(label)}</div></div>')

    if beamtime:
        bt_tile = tile(f'{fmt_hours(beamtime.used_s)} <span class="unit">· '
                       f'{fmt_shifts(beamtime.used_s)}</span>',
                       f"beamtime used (est., incl. {fmt_hours(beamtime.setup_s)} setup; "
                       f"gaps > {fmt_hours(beamtime.gap_threshold_s)} excluded)",
                       "muted", "\n".join(describe_beamtime(beamtime)))
    else:
        bt_tile = tile("—", "beamtime used (est.)", "muted")

    n_done = sum(is_done(r) for r in catalogued)
    not_processed = [r for r in catalogued if not is_done(r)]
    pct = 100 * n_done / len(catalogued) if catalogued else 0

    # Energy is only shown (and only splits samples) when the session used more than one
    energies = sorted({r.energy_kev for r in catalogued if r.energy_kev is not None})
    multi_energy = len(energies) > 1

    # Samples (one row per sample and energy), in the order they were first measured
    samples: dict[tuple, list[ScanResult]] = {}
    for r in sorted(catalogued, key=lambda r: r.scan_id):
        key = (r.sample_name or r.scan_type or "unnamed", r.energy_kev if multi_energy else None)
        samples.setdefault(key, []).append(r)
    n_samples = len({name for name, _ in samples})

    hero = (f'<div class="hero"><div class="big">{n_done} of {len(catalogued)} data collections '
            f'processed</div><div class="bar"><span style="width:{pct:.1f}%"></span></div>'
            f'<div class="sub">Reduced patterns for every processed scan are in the '
            f'<span class="mono">q/</span> and <span class="mono">tth/</span> folders.</div></div>')
    tiles = "".join([
        tile(n_samples, "samples measured"),
        tile(n_done, "patterns delivered", "good"),
        bt_tile,
    ] + ([tile(len(not_processed), "scans without a pattern", "muted",
               "see Processing diagnostics at the end of the report")] if not_processed else []))
    centring_note = (f" · {len(centring)} centring scans not shown" if centring else "")

    issues = []
    for g in groups:
        detail = ""
        if g["error"]:
            detail += f'<div class="err"><b>Error</b> {escape(g["error"])}</div>'
        if g["warnings"]:
            detail += f'<div class="err"><b>Warnings</b> {escape(g["warnings"])}</div>'
        names = f' <span class="muted">· {escape(", ".join(g["names"]))}</span>' if g["names"] else ""
        ids = ", ".join(map(str, g["ids"])) if len(g["ids"]) > 6 else ""
        issues.append(
            f'<div class="issue {"minor" if g["processed"] or not g["in_tiled"] else ""}"><div class="ih">'
            f'<b>{escape(g["label"])}</b>{names}</div>'
            f'<div class="flags">{escape(g["flags"])}</div>{detail}'
            + (f'<details><summary>scan list</summary><p class="mono">{ids}</p></details>' if ids else "")
            + "</div>")
    issues_html = "".join(issues) or '<p class="good-text">No problems found.</p>'
    n_notes = sum(len(g["ids"]) for g in groups)
    diag_summary = (f"{len(not_processed)} scan(s) without a pattern · " if not_processed else "") + \
        f"{n_notes} scan(s) with processing notes" + \
        (f" · {len(extra)} processing run(s) not in tiled" if extra else "") + \
        (f" · bad pixels {min(bp)}–{max(bp)}" if bp else "")

    def fmt_time(s):
        if s is None:
            return ""
        s = int(round(s))
        return f"{s // 60}:{s % 60:02d}"

    def fmt_num(v, nd=0):
        return "" if v is None else f"{v:.{nd}f}"

    def fmt_energy(v):
        return "" if v is None else f"{v:g}"

    def scan_state(r):
        """Worst of the Collection and Processing pills in the scans table: ok, warn or bad."""
        if r.exit_status.lower() != "success" or not is_done(r):
            return "bad"
        return "warn" if r.report_status != "completed" else "ok"

    def scan_id_chip(r):
        state = scan_state(r)
        if state == "ok":
            return str(r.scan_id)
        mark = "!" if state == "warn" else "✗"
        tip = f"collection: {r.exit_status or '—'}; processing: {r.report_status or 'no report'}"
        return f'<span class="sid {state}" title="{escape(tip)}">{r.scan_id}{mark}</span>'

    def spark_cell(r):
        if is_done(r):
            scan_dir = Path(r.report_path).parent
            q = scan_dir / "pattern_q.xy"
            if q.exists():
                return svg_sparkline(read_xy(q))
            points = point_files(scan_dir, "q")
            if points:
                lbl = f"{points[0][1]}–{points[-1][1]}" if len(points) > 1 else points[0][1]
                return (svg_points_sparkline(points)
                        + f'<div class="sub small">{len(points)} pts · {escape(lbl)}</div>')
        return ""

    def notes_cell(r):
        out = escape("; ".join(r.flags))
        if r.error:
            out += f'<div class="err small">{escape(r.error[:160])}</div>'
        return out

    def badpx_cell(r):
        if not r.bad_pixels_points:
            return fmt_num(r.bad_pixels_h5)
        return f'<span title="{escape(r.bad_pixels_points)}">{fmt_num(r.bad_pixels_h5)}*</span>'

    def type_cell(r):
        return (f'<span class="dot" style="background:{colours.get(r.scan_type, "#888")}"></span>'
                f'{escape(r.scan_type)}')

    # (key, header, td class, cell function, title). Add or reorder columns here;
    # every column appears in the report's column selector.
    columns = [
        ("scan", "Scan", "mono", lambda r: str(r.scan_id), ""),
        ("sample", "Sample", "", lambda r: escape(r.sample_name) or '<span class="muted">—</span>', ""),
        ("type", "Type", "nowrap", type_cell, ""),
        ("collection", "Collection", "", lambda r: status_pill(r.exit_status, r.exit_status.lower() == "success"), "exit_status from tiled"),
        ("processing", "Processing", "", lambda r: status_pill(r.report_status or "no report", is_done(r),
                                                                         r.report_status != "completed"), "status in report.json"),
        ("qmax", "Q<sub>max</sub> (Å⁻¹)", "num", lambda r: fmt_num(r.qmax_planned, 1), "planned Qmax from tiled"),
        ("energy", "Energy (keV)", "num", lambda r: fmt_energy(r.energy_kev),
         "from the geometry_calibration wavelength in tiled"),
        ("tplan", "Planned time", "num", lambda r: fmt_time(r.time_planned_s), "time_per_pdf from tiled (min:s)"),
        ("tact", "Actual time", "num", lambda r: fmt_time(r.time_actual_s), "elapsed time from tiled (min:s)"),
        ("badpx", "Bad px", "num", badpx_cell,
         "pixels in corrections/bad_pixel_mask (multi-point scans: highest over the points)"),
        ("iq", "I(Q)", "", spark_cell, "pattern_q.xy preview"),
        ("notes", "Notes", "notes", notes_cell, ""),
    ]
    if not multi_energy:
        columns = [c for c in columns if c[0] != "energy"]

    header = "".join(f'<th data-col="{k}" class="{c}" title="{escape(t)}">{h}</th>'
                     for k, h, c, _, t in columns)
    rows = []
    for r in catalogued:
        cells = "".join(f'<td data-col="{k}" class="{c}">{fn(r)}</td>' for k, _, c, fn, _ in columns)
        rows.append(f'<tr class="{"" if is_done(r) else "nopattern"}">{cells}</tr>')

    sample_rows = []
    for (name, energy), scans in samples.items():
        done = [r for r in scans if is_done(r)]
        stypes = "".join(f'<div class="nowrap">{type_cell(r)}</div>'
                         for r in {r.scan_type: r for r in scans if r.scan_type}.values())
        qmax = sorted({r.qmax_planned for r in scans if r.qmax_planned is not None})
        t = sum(r.time_actual_s or 0 for r in scans)
        ids = [r.scan_id for r in scans]
        if len(ids) <= 4:
            idtxt = ", ".join(scan_id_chip(r) for r in scans)
        else:
            # Range, then any scans that need attention
            idtxt = f"{ids[0]}–{ids[-1]}" + "".join(
                " " + scan_id_chip(r) for r in scans if scan_state(r) != "ok")
        sample_rows.append(
            f'<tr><td>{escape(name)}</td>'
            + (f'<td class="num">{fmt_energy(energy)}</td>' if multi_energy else "")
            + f'<td>{stypes}</td>'
            f'<td class="num">{len(done)} / {len(scans)}</td>'
            f'<td class="mono small" title="{", ".join(map(str, ids))}">{idtxt}</td>'
            f'<td class="num">{", ".join(f"{q:.1f}" for q in qmax)}</td>'
            f'<td class="num">{fmt_time(t) if t else ""}</td>'
            f'<td>{spark_cell(done[-1]) if done else ""}</td></tr>')
    col_picker = "".join(
        f'<label><input type="checkbox" data-toggle="{k}" checked> {h}</label>' for k, h, *_ in columns)
    col_css = "\n".join(f'#scans.hide-{k} [data-col="{k}"] {{ display:none }}' for k, *_ in columns)

    energy_th = '<th class="num">Energy (keV)</th>' if multi_energy else ""
    legend = "".join(f'<span class="lg"><span class="dot" style="background:{c}"></span>{escape(t)}</span>'
                     for t, c in colours.items())

    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(session)} session report</title>
<style>
:root {{ --bg:#f6f7f9; --card:#fff; --fg:#1d2330; --muted:#6b7385; --line:#e3e6ec;
  --ok:#1a7f4b; --okbg:#e3f4ea; --bad:#b42318; --badbg:#fde8e6; --warn:#8a5a00; --warnbg:#fff6e0; --accent:#2a78d6; --cold:#2a78d6; --hot:#d1451a; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#14171c; --card:#1d2128; --fg:#e6e8ec; --muted:#9aa2b1;
  --line:#2e343e; --ok:#5cc98d; --okbg:#173326; --bad:#ff8a80; --badbg:#3a1d1b; --warn:#f0c062; --warnbg:#332a14; --accent:#6aa8ff; --cold:#6aa8ff; --hot:#ff7a4d; }} }}
* {{ box-sizing:border-box }}
body {{ margin:0; background:var(--bg); color:var(--fg);
  font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif; }}
main {{ max-width:1400px; margin:0 auto; padding:28px 20px 60px }}
h1 {{ font-size:24px; margin:0 0 4px }} h2 {{ font-size:17px; margin:0 0 12px }}
.sub {{ color:var(--muted); font-size:13px }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:18px 20px; margin-top:18px }}
.tiles {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin-top:18px }}
.tile {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px 16px; border-left:4px solid var(--accent) }}
.tile.good {{ border-left-color:var(--ok) }} .tile.warn {{ border-left-color:var(--bad) }} .tile.muted {{ border-left-color:var(--muted) }}
.tile .v {{ font-size:26px; font-weight:650; font-variant-numeric:tabular-nums }} .tile .v .unit {{ font-size:15px; font-weight:500; color:var(--muted) }} .tile .l {{ color:var(--muted); font-size:12.5px }}
.issue {{ border:1px solid var(--line); border-left:4px solid var(--bad); border-radius:8px; padding:10px 14px; margin-bottom:10px; background:var(--badbg) }}
.issue.minor {{ border-left-color:var(--muted); background:transparent }}
.flags {{ margin-top:3px }} .err {{ margin-top:6px; font-family:ui-monospace,Menlo,Consolas,monospace; font-size:12px; word-break:break-word }}
.err.small {{ font-size:11px; color:var(--bad) }}
details summary {{ cursor:pointer; color:var(--muted); font-size:12.5px; margin-top:6px }}
.chart {{ width:100%; height:auto; display:block }}
.chart .grid {{ stroke:var(--line) }} .chart .axis {{ fill:var(--muted); font-size:11px }}
.chart .trend {{ fill:none; stroke:var(--muted); stroke-width:1; opacity:.5 }}
.legend {{ display:flex; flex-wrap:wrap; gap:14px; font-size:12.5px; color:var(--muted); margin-top:6px }}
.dot {{ display:inline-block; width:9px; height:9px; border-radius:50%; margin-right:6px; vertical-align:middle }}
.tablewrap {{ overflow-x:auto }}
table {{ width:100%; border-collapse:collapse; font-size:13px }}
th {{ text-align:left; color:var(--muted); font-weight:600; font-size:12px; padding:8px; border-bottom:1px solid var(--line); position:sticky; top:0; background:var(--card) }}
td {{ padding:6px 8px; border-bottom:1px solid var(--line); vertical-align:middle }}
tr.nopattern td {{ color:var(--muted) }}
.num {{ text-align:right; font-variant-numeric:tabular-nums }} .mono {{ font-family:ui-monospace,Menlo,Consolas,monospace }}
.nowrap {{ white-space:nowrap }} .notes {{ max-width:280px; font-size:12px }}
.pill {{ display:inline-block; padding:1px 9px; border-radius:999px; font-size:12px; font-weight:550 }}
.pill.ok {{ color:var(--ok); background:var(--okbg) }} .pill.bad {{ color:var(--bad); background:var(--badbg) }}
.pill.warn {{ color:var(--warn); background:var(--warnbg) }}
.sid {{ padding:0 4px; border-radius:4px; font-weight:600; white-space:nowrap }}
.sid.warn {{ color:var(--warn); background:var(--warnbg) }} .sid.bad {{ color:var(--bad); background:var(--badbg) }}
.spark polyline {{ fill:none; stroke:var(--accent); stroke-width:1.3 }}
.spark polyline.cold {{ stroke:var(--cold) }} .spark polyline.hot {{ stroke:var(--hot) }}
.muted {{ color:var(--muted) }} .good-text {{ color:var(--ok) }}
.toolbar {{ display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:8px }}
.tools {{ display:flex; align-items:center; gap:16px; flex-wrap:wrap }}
.colpick {{ position:relative }}
.colpick summary {{ margin:0; list-style:none; border:1px solid var(--line); border-radius:6px; padding:3px 10px; color:var(--fg) }}
.colpick summary::-webkit-details-marker {{ display:none }}
.colpick .menu {{ position:absolute; right:0; z-index:5; margin-top:4px; background:var(--card); border:1px solid var(--line);
  border-radius:8px; padding:8px 12px; box-shadow:0 6px 20px rgba(0,0,0,.15); display:grid; gap:4px; min-width:170px; font-size:13px }}
.colpick .menu label {{ white-space:nowrap; cursor:pointer }}
{col_css}
.hero {{ margin-top:18px }} .hero .big {{ font-size:20px; font-weight:600 }}
.bar {{ height:10px; border-radius:999px; background:var(--line); overflow:hidden; margin:8px 0 6px; max-width:640px }}
.bar span {{ display:block; height:100%; background:var(--ok) }}
.small {{ font-size:12px }}
details.diag > summary {{ font-size:17px; font-weight:600; color:var(--fg); margin:0 }}
details.diag > summary .sub {{ font-weight:400 }}
details.diag h3 {{ font-size:15px; margin:18px 0 10px }}
footer {{ color:var(--muted); font-size:12px; margin-top:24px }}
@media print {{ body {{ background:#fff }} .card,.tile {{ break-inside:avoid }} .tools {{ display:none }} }}
</style></head><body><main>
<h1>Session report · {escape(session)}</h1>
<div class="sub">Generated {datetime.now():%Y-%m-%d %H:%M} · visit <span class="mono">{escape(str(visit))}</span>
 · runs from tiled <span class="mono">{escape(f"{beamline}/{session}")}</span>{centring_note}</div>

{hero}
<div class="tiles">{tiles}</div>

<section class="card"><h2>Samples</h2>
<div class="tablewrap"><table><thead><tr><th>Sample</th>{energy_th}<th>Type</th><th class="num">Processed</th>
<th>Scans</th><th class="num">Q<sub>max</sub> (Å⁻¹)</th><th class="num">Collection time</th><th>Latest I(Q)</th></tr></thead>
<tbody>{"".join(sample_rows)}</tbody></table></div></section>

<section class="card"><div class="toolbar"><h2 style="margin:0">All scans</h2>
<div class="tools"><label class="sub"><input type="checkbox" id="onlyflag"> show only scans without a pattern</label>
<details class="colpick"><summary class="sub">Columns ▾</summary><div class="menu">{col_picker}</div></details></div></div>
<div class="tablewrap"><table id="scans"><thead><tr>{header}</tr></thead>
<tbody>{"".join(rows)}</tbody></table></div></section>

<details class="card diag"><summary>Processing diagnostics <span class="sub">· {diag_summary}</span></summary>
<p class="sub">Details for facility staff. Notes about warnings or cross-checks do not mean a
scan's data is unusable: scans with a pattern in the table above processed successfully.</p>
<h3>Processing notes</h3>{issues_html}
<h3>Bad pixels per scan</h3>
<div class="sub" style="margin-bottom:8px">Pixels flagged in <span class="mono">corrections/bad_pixel_mask</span>
 of each scan's detector_corrections.h5. Hover a point for details.</div>
{svg_bad_pixels(catalogued, colours)}
<div class="legend">{legend}</div></details>

<footer>Generated by visit_check.py. The processing pipeline notes that integrity checks passing
does not certify scientific accuracy.</footer>
</main>
<script>
document.getElementById('onlyflag').addEventListener('change', function (e) {{
  document.querySelectorAll('#scans tbody tr').forEach(function (tr) {{
    tr.style.display = e.target.checked && !tr.classList.contains('nopattern') ? 'none' : '';
  }});
}});
// Printing includes the diagnostics even if they are collapsed
window.addEventListener('beforeprint', function () {{
  document.querySelectorAll('details.diag').forEach(function (d) {{ d.open = true; }});
}});
// Column selector; hidden columns are remembered in this browser (if storage is allowed)
(function () {{
  var table = document.getElementById('scans'), KEY = 'visit_check_hidden_cols';
  var hidden = [];
  try {{ hidden = JSON.parse(localStorage.getItem(KEY) || '[]'); }} catch (e) {{}}
  document.querySelectorAll('[data-toggle]').forEach(function (cb) {{
    var k = cb.dataset.toggle;
    if (hidden.indexOf(k) >= 0) {{ cb.checked = false; table.classList.add('hide-' + k); }}
    cb.addEventListener('change', function () {{
      table.classList.toggle('hide-' + k, !cb.checked);
      var now = [];
      document.querySelectorAll('[data-toggle]').forEach(function (c) {{ if (!c.checked) now.push(c.dataset.toggle); }});
      try {{ localStorage.setItem(KEY, JSON.stringify(now)); }} catch (e) {{}}
    }});
  }});
  document.addEventListener('click', function (e) {{
    var d = document.querySelector('.colpick');
    if (d.open && !d.contains(e.target)) d.open = false;
  }});
}})();
</script></body></html>
"""
    out.write_text(page)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", help="instrument session, e.g. cy41669-3 (case-insensitive)")
    ap.add_argument("--beamline", default="i15-1", help="beamline (default: i15-1)")
    ap.add_argument("--visit", type=Path,
                    help="visit directory (default: /dls/<beamline>/data/<year>/<session>)")
    ap.add_argument("--include-centring", action="store_true",
                    help="also check centring scans (skipped by default)")
    ap.add_argument("--gap-hours", type=float, default=1.0,
                    help="idle gaps between runs longer than this are not counted "
                         "as beamtime used (default: 1)")
    ap.add_argument("--setup-hours", type=float, default=1.0,
                    help="added to the beamtime estimate for setup and overheads "
                         "that tiled does not record (default: 1)")
    ap.add_argument("--no-h5", action="store_true", help="skip reading detector_corrections.h5")
    ap.add_argument("--output", type=Path,
                    help="directory to write outputs/ and the zip into "
                         "(default: <visit>/processing)")
    args = ap.parse_args(argv)

    session = args.session.strip().lower()  # CM12345-1 and cm12345-1 both work
    visit = args.visit or find_visit(args.beamline, session)
    if visit is None or not visit.is_dir():
        ap.error(f"visit directory not found for {session}; pass --visit")
    visit = visit.resolve()
    processing = (args.output.expanduser() if args.output else visit / "processing").resolve()
    outputs = processing / "outputs"
    print(f"visit: {visit}")

    runs = read_runs_tiled(args.beamline, session)
    print(f"{len(runs)} runs in tiled for {args.beamline}/{session}")

    results, centring = check_visit(visit, runs, read_h5=not args.no_h5,
                                    include_centring=args.include_centring)
    counts = collect_outputs(results, outputs)
    print("copied " + ", ".join(f"{n} -> {outputs / k}" for k, n in counts.items()) + "\n")
    beamtime = estimate_beamtime(runs, args.gap_hours, args.setup_hours)
    print_summary(results, centring, beamtime)

    summary_csv = outputs / f"{session}_summary.csv"
    html = outputs / f"{session}_report.html"
    if results:
        write_csv(results, summary_csv)
        print(f"\nwrote {summary_csv}")
    write_html(results, html, visit, session, args.beamline, centring, beamtime)
    print(f"wrote {html}")
    zip_path = zip_outputs(outputs, processing / f"{session}_outputs.zip")
    print(f"wrote {zip_path}")
    print(f"\nemail text for users: {EMAIL_TEMPLATE_URL}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
