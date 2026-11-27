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
- `<visit>/processing/outputs/<session>_report.html`: the HTML report
- `<visit>/processing/outputs/<session>_summary.csv`: per-scan table
- `<visit>/processing/<session>_outputs.zip`: zip of the `outputs` directory

Both the app and the report read runs through `tiled_runs.load_scans`.
