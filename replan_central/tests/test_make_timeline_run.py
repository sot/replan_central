"""End-to-end test of make_timeline.main with small synthetic inputs.

The ACE, GOES X-ray and HRC proxy HDF5 files, the ACE 2-hour averages, the ACIS
fluence file and the DSN summary YAML are all written by the test. Commanded states
and radiation zones come from kadi, so the test is skipped where kadi has no data
for the chosen time. The OCCweb available-comms page is faked (no network).
"""

import json
from pathlib import Path

import astropy.units as u
import numpy as np
import pytest
import tables
from cxotime import CxoTime

from replan_central import make_timeline
from replan_central.dsn_summary import format_yaml, make_pass_record

NOW = CxoTime("2024:177:12:30:00")
SAMPLE_SECONDS = 300


@pytest.fixture(scope="module")
def kadi_has_states() -> None:
    import kadi.commands.states as kadi_states

    try:
        kadi_states.get_states(start=NOW - 3 * u.day, stop=NOW, scenario="flight")
    except Exception as error:
        pytest.skip(f"kadi states not available for {NOW.date}: {error}")


def write_h5(path: Path, column: str, value: float) -> None:
    """Write a data table with ``time`` and ``column``, every 5 min for 4 days."""
    times = np.arange(NOW.secs - 4 * 86400, NOW.secs, SAMPLE_SECONDS)
    data = np.zeros(len(times), dtype=[("time", "f8"), (column, "f8")])
    data["time"] = times
    data[column] = value
    with tables.open_file(path, mode="w") as h5:
        h5.create_table(h5.root, "data", data)


def write_acis_fluence(path: Path) -> None:
    """Write the three lines of current.dat that get_fluence reads."""
    mjd = int(NOW.mjd)
    seconds_of_day = int(round((NOW.mjd - mjd) * 86400)) - 1800
    path.write_text(
        f"2024  6 25  1200  {mjd}   {seconds_of_day}     5.0e+03  2.9e+01   5.9e+03\n"
        "ACIS Fluence data...Start DOY,SOD\n"
        "2024  6 25  1205    177   43500     1.7e+08  9.1e+05   1.4e+08   4.9e+07\n"
    )


def write_dsn_yaml(path: Path) -> None:
    """Write a DSN summary with one pass 4 hours after NOW."""
    support_start = NOW + 4 * u.hr
    bot = support_start + 1 * u.hr
    eot = bot + 1 * u.hr
    row = {
        "TStart (GMT)": support_start.date,
        "DSN_COMM.bot": bot.date[9:11] + bot.date[12:14],
        "DSN_COMM.eot": eot.date[9:11] + eot.date[12:14],
        "DSN_COMM.station": "DSS-24",
        "DSN_COMM.site": "GOLDSTONE",
        "DSN_COMM.activity": "TKG PASS",
    }
    path.write_text(format_yaml([make_pass_record(row)]))


def test_make_timeline_runs_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kadi_has_states: None
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_h5(data_dir / "ACE.h5", "p3", 1000.0)
    write_h5(data_dir / "GOES_X.h5", "long", 1e-7)
    write_h5(data_dir / "hrc_shield.h5", "hrc_shield", 5000.0)
    (tmp_path / "ace.html").write_text(
        "AVERAGE           28126.087     147.783   32152.174   1011.739   16480.000\n"
    )
    write_acis_fluence(tmp_path / "current.dat")
    write_dsn_yaml(tmp_path / "dsn_summary.yaml")
    monkeypatch.setattr(make_timeline, "get_comms_avail", lambda start, stop: None)
    out_dir = tmp_path / "out"
    out_dir.mkdir()  # make_timeline expects it to exist, as in production

    make_timeline.main(
        [
            "--data-dir",
            str(data_dir),
            "--out",
            str(out_dir),
            "--date-now",
            NOW.date,
            "--acis-fluence-file",
            str(tmp_path / "current.dat"),
            "--ace-avg-file",
            str(tmp_path / "ace.html"),
            "--dsn-comms-file",
            str(tmp_path / "dsn_summary.yaml"),
        ]
    )

    assert (out_dir / "timeline.png").stat().st_size > 10_000
    assert (out_dir / "comms_avail.html").exists()
    states_js = (out_dir / "timeline_states.js").read_text()
    data = json.loads(states_js.removeprefix("var data = "))
    assert len(data["states"]) > 100  # One entry per 10 minutes across the plot
    assert data["p3_avg_now"] == "1012"
    assert data["track_station"] == "GOLDSTONE-24"
    assert data["track_activity"] == "TKG PASS"
    assert data["track_dt"] == "NOW + 5:00"  # BOT is 5 hours after NOW
