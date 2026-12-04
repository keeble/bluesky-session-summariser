# bluesky-session-summariser

Start the app with an optional default instrument session:

```sh
streamlit run app.py -- --instrument-session cy44996-1
```

The session is pre-filled in the sidebar. Select **Load runs** to load it.
Without the argument, the default is `cy44996-1`.
## End-of-session report

After the visit, generate the processing report directly from tiled (no CSV
download needed):

```sh
python visit_check.py cy44996-1
```

The visit directory is found as `/dls/i15-1/data/<year>/<session>`; override
it with `--visit /path/to/visit`, and the beamline with `--beamline`. It writes:

- `<visit>/processing/outputs/q/` and `outputs/tth/`: pattern files of completed scans
- `<visit>/processing/outputs/<session>_report.html`: the HTML session report
- `<visit>/processing/outputs/<session>_summary.csv`: per-scan table
- `<visit>/processing/<session>_outputs.zip`: zip of the `outputs` directory

To write these somewhere else, pass `--output DIR`; `DIR` then takes the place
of `<visit>/processing` (e.g. `DIR/outputs/...` and `DIR/<session>_outputs.zip`).

[`docs/visit_check_email.md`](docs/visit_check_email.md) has the text to
include when emailing the zip to users. Update it whenever the zip contents or
the report layout change.

The report's "beamtime used" figure is an estimate: the time from the first
run's start to the last run's end, minus any idle gap between runs longer than
1 hour (change this with `--gap-hours`), plus 1 hour for setup and overheads
that tiled does not record (`--setup-hours`). It is also shown in 8-hour
shifts. Hover the tile to see the breakdown and which gaps were excluded.

Both the app and the report read runs through `tiled_runs.load_scans`.

## Puck report

List the pucks, samples and experiment plans of a session from the Diamond
GraphQL API:

```sh
GRAPH_COOKIE='<Cookie header from a logged-in browser>' python puck_report.py cy12345-1
```

Without `GRAPH_COOKIE` it asks for the cookie (input hidden). It prints one
table per puck (position, sample, parent experiment plans), then a "samples
with issues" table: samples not in any puck, with no experiment plans, or both.

## Plan check

After the visit, check that every planned experiment (a sample with an
experiment plan in GraphQL) has a data collection in tiled:

```sh
GRAPH_COOKIE='<Cookie header from a logged-in browser>' python plan_check.py cy12345-1
```

Runs are matched to plans by the GraphQL IDs that bluesky records in each
run's start document (`sample_info.id`, `experiment_definition.id`). Each
planned experiment is shown as collected (a successful data collection run),
attempted (runs, but none ended with success) or missing (no runs).
Alignment runs (sample centring) are left out entirely. It also lists
unplanned runs (IDs that match no planned experiment) and auxiliary runs (no
IDs: backgrounds, standards...). The exit code is 1 if anything is not
collected. It is 2, with a short message, if tiled has no runs for the
session (wrong session or beamline, nothing collected yet, or no access).
