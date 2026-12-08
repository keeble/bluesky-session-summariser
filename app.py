import argparse
from datetime import datetime, timezone

import streamlit as st

from tiled_runs import load_scans


BEAMLINE = "i15-1"

parser = argparse.ArgumentParser()
parser.add_argument("--instrument-session", default="cm44163-5")
INSTRUMENT_SESSION = parser.parse_args().instrument_session


st.set_page_config(page_title="Bluesky Run Explorer", layout="wide")
st.title("Bluesky Run Explorer")

if "scans" not in st.session_state:
    st.session_state.scans = None
if "session_config" not in st.session_state:
    st.session_state.session_config = None
if "last_refresh" not in st.session_state:
    st.session_state.last_refresh = None
if "refresh_error" not in st.session_state:
    st.session_state.refresh_error = None

with st.sidebar:
    st.subheader("Tiled session")
    with st.form("session_form"):
        beamline = st.text_input("Beamline", value=BEAMLINE)
        instrument_session = st.text_input(
            "Instrument session", value=INSTRUMENT_SESSION
        )
        submitted = st.form_submit_button("Load runs", type="primary")

    if submitted:
        st.session_state.scans = None
        st.session_state.session_config = (
            beamline.strip(),
            instrument_session.strip(),
        )
        st.session_state.last_refresh = None
        st.session_state.refresh_error = None


@st.fragment(run_every="30s")
def show_runs() -> None:
    session_config = st.session_state.session_config
    if session_config is None:
        st.info("Enter an instrument session in the sidebar and select Load runs.")
        return

    beamline, instrument_session = session_config
    try:
        st.session_state.scans = load_scans(beamline, instrument_session)
        st.session_state.last_refresh = datetime.now(timezone.utc)
        st.session_state.refresh_error = None
    except Exception as exc:
        st.session_state.refresh_error = str(exc)

    scans = st.session_state.scans
    if st.session_state.refresh_error:
        if scans is None:
            st.error(f"Could not load runs: {st.session_state.refresh_error}")
            return
        st.warning(f"Refresh failed; showing last loaded data. {st.session_state.refresh_error}")

    if scans is None:
        return
    if scans.empty:
        st.warning("No runs were found for this session.")
        return

    success_count = int(scans["exit_status"].eq("success").sum())
    failure_count = int(scans["exit_status"].eq("fail").sum())
    missing_sample_count = int(scans["sample_name"].isna().sum())

    metric_columns = st.columns(4)
    metric_columns[0].metric("Runs", len(scans))
    metric_columns[1].metric("Successful", success_count)
    metric_columns[2].metric("Failed", failure_count)
    metric_columns[3].metric("Missing sample info", missing_sample_count)
    if st.session_state.last_refresh is not None:
        st.caption(
            "Last refreshed "
            + st.session_state.last_refresh.strftime("%Y-%m-%d %H:%M:%S UTC")
        )

    table = scans.reset_index()
    sample_options = sorted(table["sample_name"].dropna().astype(str).unique())
    scan_type_options = sorted(table["scan_type"].dropna().astype(str).unique())
    default_scan_types = [
        scan_type
        for scan_type in scan_type_options
        if scan_type.casefold() != "centring"
    ]
    status_options = sorted(table["exit_status"].dropna().astype(str).unique())

    with st.sidebar:
        selected_types = st.multiselect(
            "Scan type", scan_type_options, default=default_scan_types
        )

    sample_filter, status_filter, search_column = st.columns([1, 1, 2])
    selected_sample = sample_filter.selectbox("Sample", ["All", *sample_options])
    selected_status = status_filter.selectbox("Exit status", ["All", *status_options])
    search_text = search_column.text_input(
        "Search", placeholder="Scan ID, UUID, sample..."
    )

    filtered = table
    if selected_sample != "All":
        filtered = filtered[filtered["sample_name"] == selected_sample]
    filtered = filtered[filtered["scan_type"].isin(selected_types)]
    if selected_status != "All":
        filtered = filtered[filtered["exit_status"] == selected_status]
    if search_text:
        matching = filtered.astype(str).apply(
            lambda column: column.str.contains(search_text, case=False, regex=False)
        )
        filtered = filtered[matching.any(axis=1)]

    st.caption(f"Showing {len(filtered)} of {len(scans)} runs")
    hidden_columns = ["uuid", "sample_id", "experiment_plan_id"]
    st.dataframe(
        filtered,
        width="stretch",
        height=600,
        hide_index=True,
        column_order=[column for column in filtered.columns if column not in hidden_columns],
        column_config={
            "scan_id": st.column_config.NumberColumn("Scan ID", format="%d"),
            "start_time": st.column_config.DatetimeColumn(
                "Start time (UTC)", format="YYYY-MM-DD HH:mm:ss"
            ),
            "uuid": st.column_config.TextColumn("Run UUID"),
            "qmax": st.column_config.NumberColumn("Qmax", format="%.2f"),
            "time_per_pdf": st.column_config.NumberColumn(
                "Requested time (s)", format="%.2f"
            ),
            "energy_kev": st.column_config.NumberColumn("Energy (keV)", format="%.2f"),
            "elapsed time (s)": st.column_config.NumberColumn(
                "Elapsed time (s)", format="%.0f"
            ),
        },
    )

    st.download_button(
        "Download filtered runs as CSV",
        data=filtered.to_csv(index=False).encode("utf-8"),
        file_name=f"{instrument_session}_runs.csv",
        mime="text/csv",
    )


show_runs()