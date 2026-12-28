"""Tests for the calculation and formatting functions in make_timeline.

``data/acis_fluence_current.dat`` is the real ACIS fluence file
(https://cxc.cfa.harvard.edu/acis/Fluence/current.dat) from 2026-12-23.
"""

import doctest
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from astropy.table import Table
from cxotime import CxoTime

from replan_central import make_timeline

TEST_DATA_DIR = Path(__file__).parent / "data"


@pytest.fixture
def eastern_local_time(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make the process local time zone US Eastern (as on the HEAD servers).

    get_comms_avail_for_humans uses CxoTime local-time conversions, which follow
    the process TZ.
    """
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


# ---------------------------------------------------------------------------------
# Simple formatting
# ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("simpos", "science_instrument"),
    [
        (104840, "  NONE"),
        (104839, "ACIS-I"),
        (82109, "ACIS-I"),
        (82108, "ACIS-S"),
        (70736, "ACIS-S"),
        (70735, "  NONE"),
        (0, "  NONE"),
        (-19999, "  NONE"),
        (-20000, " HRC-I"),
        (-86147, " HRC-I"),
        (-86148, " HRC-S"),
        (-104362, " HRC-S"),
        (-104363, "  NONE"),
    ],
)
def test_get_si(simpos: int, science_instrument: str) -> None:
    assert make_timeline.get_si(simpos) == science_instrument


T0 = CxoTime("2026:357:12:00:00").secs


@pytest.mark.parametrize(
    ("delta_seconds", "formatted"),
    [
        (0, "NOW + 0:00"),
        (90 * 60, "NOW + 1:30"),
        (-90 * 60, "NOW - 1:30"),
        (59 * 60 + 29, "NOW + 0:59"),
        (26 * 3600 + 3 * 60, "NOW + 1d 2:03"),
        # Minutes that round up to 60 carry into the hours and days
        (2 * 3600 + 59 * 60 + 30, "NOW + 3:00"),
        (23 * 3600 + 59 * 60 + 30, "NOW + 1d 0:00"),
        (-(2 * 3600 + 59 * 60 + 30), "NOW - 3:00"),
    ],
)
def test_get_fmt_dt(delta_seconds: int, formatted: str) -> None:
    assert make_timeline.get_fmt_dt(T0 + delta_seconds, T0) == formatted


def test_date_zulu() -> None:
    assert make_timeline.date_zulu("2026:357:22:34:56.789") == "357/2234z"


def test_date_to_zulu() -> None:
    assert make_timeline.date_to_zulu("2026:357:22:34:56.789") == "2234"


def test_log_scale() -> None:
    assert make_timeline.log_scale(1000.0) == pytest.approx(1.0)
    values = np.array([1000.0, 0.0, -5.0])
    scaled = make_timeline.log_scale(values)
    # Zero and negative values are clipped to 1e-10 before taking the log
    assert scaled == pytest.approx([1.0, -5.5, -5.5])
    assert list(values) == [1000.0, 0.0, -5.0]  # Input not modified


# ---------------------------------------------------------------------------------
# Fluence calculations
# ---------------------------------------------------------------------------------


def make_state(
    tstart: float,
    tstop: float,
    simpos: int = 75000,
    hetg: str = "RETR",
    letg: str = "RETR",
) -> dict[str, float | str]:
    return {
        "tstart": tstart,
        "tstop": tstop,
        "simpos": simpos,
        "hetg": hetg,
        "letg": letg,
    }


def test_calc_fluence_attenuation_by_state() -> None:
    times = np.arange(10.0)
    rates = np.ones(10)
    states = [
        make_state(-1, 2.5),  # ACIS, no grating: full rate
        make_state(2.5, 5.5, hetg="INSR"),  # HETG in: rate / 5
        make_state(5.5, 7.5, letg="INSR"),  # LETG in: rate / 2
        make_state(7.5, 20, simpos=-50000),  # HRC (SIM-Z < 40000): no ACIS fluence
    ]
    fluence = make_timeline.calc_fluence(times, 1e9, rates, states)

    expected_rates = [1, 1, 1, 0.2, 0.2, 0.2, 0.5, 0.5, 0, 0]
    assert fluence == pytest.approx((1e9 + np.cumsum(expected_rates)) / 1e9)


def test_zero_fluence_at_radzone() -> None:
    times = np.arange(10.0)
    fluence = np.arange(10.0)
    # Radiation zone from t=3 to t=6: fluence restarts from zero at the first sample
    # inside it (t=4).
    make_timeline.zero_fluence_at_radzone(times, fluence, [(3.0, 6.0)])
    assert list(fluence) == [0, 1, 2, 3, 0, 1, 2, 3, 4, 5]


def test_zero_fluence_at_radzone_outside_times() -> None:
    times = np.arange(10.0)
    fluence = np.arange(10.0)
    make_timeline.zero_fluence_at_radzone(times, fluence, [(20.0, 30.0)])
    assert list(fluence) == list(range(10))


def test_get_fluence() -> None:
    start, p3_fluence = make_timeline.get_fluence(
        TEST_DATA_DIR / "acis_fluence_current.dat"
    )
    assert start.mjd == pytest.approx(61397 + 68100 / 86400)
    assert p3_fluence == 2.11e06


# ---------------------------------------------------------------------------------
# DSN comms
# ---------------------------------------------------------------------------------


def make_comms_avail(rows: list[tuple[str, str, str, str, str]]) -> Table:
    return Table(
        rows=rows,
        names=["station", "avail_bot", "avail_eot", "avail_soa", "avail_eoa"],
    )


def test_get_comms_avail_for_humans(eastern_local_time: None) -> None:
    comms_avail = make_comms_avail(
        [
            (
                "DSS-24",
                "2026:357:19:15:00.000",
                "2026:357:20:15:00.000",
                "2026:357:18:30:00.000",
                "2026:357:20:30:00.000",
            ),
            (
                "DSS-36",
                "2026:358:03:00:00.000",
                "2026:358:04:45:00.000",
                "2026:358:02:15:00.000",
                "2026:358:05:00:00.000",
            ),
            (
                "DSS-65",
                "2026:358:12:00:00.000",
                "2026:358:13:00:00.000",
                "2026:358:11:15:00.000",
                "2026:358:13:15:00.000",
            ),
        ]
    )
    humans = make_timeline.get_comms_avail_for_humans(comms_avail)

    assert list(humans.colnames) == [
        "Support (GMT)",
        "BOT",
        "EOT",
        "Station",
        "Site",
        "Track time (local)",
        "Dur",
    ]
    first_row = humans[0]
    assert first_row["Support (GMT)"] == "357/1830-2030"
    assert first_row["BOT"] == "1915"
    assert first_row["EOT"] == "2015"
    assert first_row["Track time (local)"] == "Wed Dec 23 02:15 PM EST"
    assert first_row["Dur"] == "1:00"
    assert list(humans["Site"]) == ["GOLDSTONE", "CANBERRA", "MADRID"]
    assert humans["Dur"][1] == "1:45"


def test_get_comms_avail_for_humans_none() -> None:
    assert make_timeline.get_comms_avail_for_humans(None) is None


def test_get_comms_avail_for_humans_empty() -> None:
    humans = make_timeline.get_comms_avail_for_humans(make_comms_avail([]))
    assert len(humans) == 0
    assert "Track time (local)" in humans.colnames


def make_dsn_summary_record() -> dict[str, dict[str, str]]:
    """One record as read from dsn_summary.yaml (only the fields used)."""
    return {
        "activity": {"label": "Activity", "value": "TKG PASS"},
        "bot_date": {"label": "BOT date", "value": "2026:357:19:15:00.000"},
        "site": {"label": "Site", "value": "GOLDSTONE"},
        "station": {"label": "Station", "value": "DSS-24"},
        "track_local": {
            "label": "Track time (local)",
            "value": "1415-1515 EST, Wed 23 Dec",
        },
    }


def test_format_next_comm() -> None:
    now_secs = CxoTime("2026:357:17:00:00").secs
    next_comm_fields = make_timeline.format_next_comm(
        make_dsn_summary_record(), now_secs
    )
    assert next_comm_fields == {
        "track_time": "&nbsp;&nbsp;Wed 1415 EST",
        "track_dt": "NOW + 2:15",
        "track_station": "GOLDSTONE-24",
        "track_activity": "TKG PASS",
    }


def test_format_next_comm_none() -> None:
    """With no upcoming comm (empty or stale DSN summary) show N/A, don't crash."""
    next_comm_fields = make_timeline.format_next_comm(None, T0)
    assert next_comm_fields == {
        "track_time": "N/A",
        "track_dt": "",
        "track_station": "",
        "track_activity": "",
    }


@pytest.mark.parametrize(
    ("file_text", "expected"),
    [
        ("", []),  # Zero-byte file
        ("--- #YAML:1.0\n[]\n", []),  # Empty schedule as written by dsn_summary
        (
            "- station:\n    label: Station\n    value: DSS-24\n",
            [{"station": {"label": "Station", "value": "DSS-24"}}],
        ),
    ],
)
def test_get_comms(
    tmp_path: Path, file_text: str, expected: list[dict[str, dict[str, str]]]
) -> None:
    """get_comms always returns a list, so drawing never loops over None."""
    dsn_comms_path = tmp_path / "dsn_summary.yaml"
    dsn_comms_path.write_text(file_text)
    assert make_timeline.get_comms(dsn_comms_path) == expected


def test_get_fmt_dt_docstring_examples() -> None:
    """The examples in the get_fmt_dt docstring run and give the output shown."""
    runner = doctest.DocTestRunner()
    for example_test in doctest.DocTestFinder().find(
        make_timeline.get_fmt_dt, globs={"get_fmt_dt": make_timeline.get_fmt_dt}
    ):
        runner.run(example_test)
    results = runner.summarize(verbose=False)
    assert results.attempted > 0
    assert results.failed == 0
