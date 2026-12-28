"""Tests for get_goes_x: parsing the NOAA GOES X-ray JSON feed.

``data/goes_xrays_6_hour_sample.json`` is the first 6 minutes (12 records, two
energy bands per minute) of the real NOAA feed ``xrays-6-hour.json`` from
2026-12-23.
"""

import io
import json
import urllib.error
from pathlib import Path
from typing import NoReturn

import numpy as np
import pytest
from astropy.table import Table
from cxotime import CxoTime

from replan_central import get_goes_x

TEST_DATA_DIR = Path(__file__).parent / "data"
SAMPLE_PATH = TEST_DATA_DIR / "goes_xrays_6_hour_sample.json"

# Column layout of the existing GOES_X.h5 table; new rows are appended to it, so
# process_xray_data must keep this layout.
GOES_X_H5_COLUMNS = (
    "year",
    "month",
    "dom",
    "hhmm",
    "mjd",
    "secs",
    "short",
    "long",
    "ratio",
    "time",
    "satellite",
)


@pytest.fixture
def xray_records() -> list[dict]:
    return json.loads(SAMPLE_PATH.read_text())


def flux_by_time_and_energy(records: list[dict]) -> dict[tuple[str, str], float]:
    return {
        (record["time_tag"], record["energy"]): record["flux"] for record in records
    }


def test_process_xray_data(xray_records: list[dict]) -> None:
    processed = get_goes_x.process_xray_data(Table(xray_records))

    assert processed.dtype.names == GOES_X_H5_COLUMNS
    assert len(processed) == 6

    flux = flux_by_time_and_energy(xray_records)
    first_row = processed[0]
    time_tag = "2026-12-23T13:16:00Z"
    assert (first_row["year"], first_row["month"], first_row["dom"]) == (2026, 12, 23)
    assert first_row["hhmm"] == 1316
    assert first_row["mjd"] == 61397
    assert first_row["secs"] == 13 * 3600 + 16 * 60
    assert first_row["short"] == flux[(time_tag, "0.05-0.4nm")]
    assert first_row["long"] == flux[(time_tag, "0.1-0.8nm")]
    assert first_row["ratio"] == pytest.approx(first_row["short"] / first_row["long"])
    assert first_row["time"] == pytest.approx(CxoTime("2026-12-23T13:16:00").secs)
    assert first_row["satellite"] == 18
    # Rows are in time order
    assert np.all(np.diff(processed["time"]) == 60)


def test_process_xray_data_ratio_flag_for_zero_long(xray_records: list[dict]) -> None:
    for record in xray_records:
        if record["energy"] == "0.1-0.8nm":
            record["flux"] = 0.0
    processed = get_goes_x.process_xray_data(Table(xray_records))
    assert np.all(processed["ratio"] == -100000.0)


def test_process_xray_data_satellite_filter(xray_records: list[dict]) -> None:
    """Only the requested satellite's records are kept.

    The sample has only GOES-18, so add a copy of every record as GOES-16 with
    different fluxes, and check the GOES-16 rows are dropped.
    """
    other_satellite_records = [
        {**record, "satellite": 16, "flux": record["flux"] * 10}
        for record in xray_records
    ]
    mixed_table = Table(xray_records + other_satellite_records)

    processed = get_goes_x.process_xray_data(mixed_table, satellite=18)

    assert len(processed) == 6
    assert set(processed["satellite"]) == {18}
    flux = flux_by_time_and_energy(xray_records)
    assert processed[0]["long"] == flux[("2026-12-23T13:16:00Z", "0.1-0.8nm")]
    # Without the filter, both satellites are kept
    assert len(get_goes_x.process_xray_data(mixed_table)) == 12


def test_process_xray_data_no_matching_satellite_exits_quietly(
    xray_records: list[dict], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        get_goes_x.process_xray_data(Table(xray_records), satellite=16)
    assert exit_info.value.code == 0
    assert (
        "Warning: No data in fetched file for satellite 16" in capsys.readouterr().out
    )


def test_process_xray_data_empty_exits_quietly(
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_table = Table(names=["time_tag", "satellite", "flux", "energy"])
    with pytest.raises(SystemExit) as exit_info:
        get_goes_x.process_xray_data(empty_table)
    assert exit_info.value.code == 0
    assert "Warning: No data in fetched file" in capsys.readouterr().out


def test_get_json_data(monkeypatch: pytest.MonkeyPatch) -> None:
    sample_bytes = SAMPLE_PATH.read_bytes()
    monkeypatch.setattr(
        get_goes_x.urllib.request, "urlopen", lambda url: io.BytesIO(sample_bytes)
    )
    table = get_goes_x.get_json_data("https://example.invalid/xrays.json")
    assert len(table) == 12
    assert "flux" in table.colnames


def test_get_json_data_retries_then_exits_quietly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attempts = []

    def failing_urlopen(url: str) -> NoReturn:
        attempts.append(url)
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(get_goes_x.urllib.request, "urlopen", failing_urlopen)
    monkeypatch.setattr(get_goes_x.time, "sleep", lambda seconds: None)
    with pytest.raises(SystemExit) as exit_info:
        get_goes_x.get_json_data("https://example.invalid/xrays.json")
    assert exit_info.value.code == 0
    assert len(attempts) == 3
    assert "Warning: failed to open URL" in capsys.readouterr().out


def test_get_json_data_malformed_exits_quietly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        get_goes_x.urllib.request, "urlopen", lambda url: io.BytesIO(b"<html>")
    )
    with pytest.raises(SystemExit) as exit_info:
        get_goes_x.get_json_data("https://example.invalid/xrays.json")
    assert exit_info.value.code == 0
    assert "Malformed GOES_X data" in capsys.readouterr().out
