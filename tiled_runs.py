"""Read the runs of an instrument session from tiled.

Shared by the live Streamlit app (app.py) and the end-of-session report
(visit_check.py) so both see the same table.
"""

import json
from datetime import datetime, timezone

import pandas as pd
from tiled.client import from_uri
from tiled.queries import Eq


TILED_URL = "https://tiled.diamond.ac.uk"

# h*c in keV·m, to turn a wavelength in metres into an energy in keV
HC_KEV_M = 1.2398419843320026e-9


def energy_kev(start: dict) -> float | None:
    """Beam energy from the start document's geometry_calibration wavelength (m).

    This is the wavelength the processing pipeline uses, and it follows energy
    changes within a session. (The baseline stream's xtal-energy_kev agrees but
    costs an extra request per run.)
    """
    calibration = start.get("geometry_calibration") or {}
    try:
        if isinstance(calibration, str):  # stored as a JSON string
            calibration = json.loads(calibration)
        return round(HC_KEV_M / float(calibration.get("wavelength")), 2)
    except (AttributeError, TypeError, ValueError, ZeroDivisionError):
        return None


class SessionNotInTiled(LookupError):
    """Tiled has no entry for the instrument session."""


def load_scans(beamline: str, instrument_session: str) -> pd.DataFrame:
    session_prefix = instrument_session.split("-", maxsplit=1)[0]
    if len(session_prefix) < 3:
        raise ValueError("Enter an instrument session such as cy44996-1.")

    proposal_code = session_prefix[:2]
    proposal_number = session_prefix[2:]
    client = from_uri(uri=TILED_URL, include_data_sources=True)
    path = f"/{beamline}/{proposal_code}{proposal_number}/{instrument_session}"
    try:
        session = client[path]
    except KeyError:
        raise SessionNotInTiled(
            f"Tiled has no runs for {instrument_session} on {beamline} "
            f"({TILED_URL} {path}). Check the session code and beamline: "
            "either no data has been collected yet, or you do not have "
            "access to this session."
        ) from None
    results = (
        session.search(Eq("start.instrument", beamline))
        .search(Eq("start.instrument_session", instrument_session))
    )

    rows = []
    for _, thing in results.items().page_size(300):
        run_metadata = thing.metadata
        start = run_metadata.get("start") or {}
        stop = run_metadata.get("stop") or {}
        scan_id = start.get("scan_id")
        if scan_id is None:
            continue

        sample_info = start.get("sample_info") or {}
        sample_data = sample_info.get("data") or {}
        experiment_definition = start.get("experiment_definition") or {}
        experiment_data = experiment_definition.get("data") or {}
        start_timestamp = start.get("time")
        stop_timestamp = stop.get("time")
        start_time = (
            datetime.fromtimestamp(round(start_timestamp), tz=timezone.utc)
            if start_timestamp is not None
            else None
        )
        elapsed_time = (
            round(stop_timestamp - start_timestamp)
            if stop_timestamp is not None and start_timestamp is not None
            else None
        )

        rows.append(
            {
                "scan_id": scan_id,
                "start_time": start_time,
                "uuid": start.get("uid"),
                "sample_name": sample_info.get("name"),
                # GraphQL IDs; empty for auxiliary runs (backgrounds etc.)
                "sample_id": sample_info.get("id") or None,
                "experiment_plan": experiment_definition.get("name"),
                "experiment_plan_id": experiment_definition.get("id") or None,
                "composition": sample_data.get("composition"),
                "density": sample_data.get("density"),
                "packing_fraction": sample_data.get("packing_fraction"),
                "capillary": sample_data.get("capillary"),
                "qmax": experiment_data.get("q_max"),
                "time_per_pdf": experiment_data.get("time_per_pdf"),
                "energy_kev": energy_kev(start),
                "elapsed time (s)": elapsed_time,
                "plan_name": start.get("plan_name"),
                "scan_type": start.get("scan_type"),
                "exit_status": stop.get("exit_status"),
            }
        )

    columns = [
        "scan_id",
        "start_time",
        "uuid",
        "sample_name",
        "sample_id",
        "experiment_plan",
        "experiment_plan_id",
        "composition",
        "density",
        "packing_fraction",
        "capillary",
        "qmax",
        "time_per_pdf",
        "energy_kev",
        "elapsed time (s)",
        "plan_name",
        "scan_type",
        "exit_status",
    ]
    frame = pd.DataFrame(rows, columns=columns)
    if frame["scan_id"].duplicated().any():
        raise ValueError("Tiled returned duplicate scan IDs for this session.")
    return frame.set_index("scan_id")
