"""Tests for get_hrc: the HRC shield proxy from the NOAA GOES proton JSON feed.

``data/goes_protons_6_hour_sample.json`` is the first 3 time steps (13 channels
each) of the real NOAA feed ``differential-protons-6-hour.json`` from 2026-12-23.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn

import numpy as np
import pytest
import tables
from astropy.table import Table

from replan_central import get_hrc

TEST_DATA_DIR = Path(__file__).parent / "data"
SAMPLE_PATH = TEST_DATA_DIR / "goes_protons_6_hour_sample.json"

# Column layout of the existing hrc_shield.h5 table, written by hand. In production
# it is read from the file and passed as ``descrs``; format_proton_data builds its
# output from it, so these tests can't check it against the real file.
HRC_SHIELD_H5_DTYPE = np.dtype(
    [
        ("year", "<i8"),
        ("month", "<i8"),
        ("dom", "<i8"),
        ("hhmm", "<i8"),
        ("mjd", "<i8"),
        ("secs", "<i8"),
        ("p1", "<f8"),
        ("p2", "<f8"),
        ("p3", "<f8"),
        ("p4", "<f8"),
        ("p5", "<f8"),
        ("p6", "<f8"),
        ("p7", "<f8"),
        ("p8", "<f8"),
        ("p9", "<f8"),
        ("p10", "<f8"),
        ("p11", "<f8"),
        ("hrc_shield", "<f8"),
        ("time", "<f8"),
        ("p2a", "<f8"),
        ("p2b", "<f8"),
        ("p8a", "<f8"),
        ("p8b", "<f8"),
        ("p8c", "<f8"),
        ("satellite", "<i8"),
    ]
)


@pytest.fixture
def proton_records() -> list[dict]:
    return json.loads(SAMPLE_PATH.read_text())


def expected_hrc_shield(p5: float, p6: float, p7: float) -> float:
    """HRC shield proxy model fitted to 2SHLDART for the Sep 2017 flare."""
    return (143 * p5 + 64738 * p6 + 162505 * p7 + 4127) / 256.0


def test_calc_hrc_shield() -> None:
    channels = {
        "p5": np.array([0.0, 1.0, 0.0, 0.0]),
        "p6": np.array([0.0, 0.0, 1.0, 0.0]),
        "p7": np.array([0.0, 0.0, 0.0, 1.0]),
    }
    hrc_shield = get_hrc.calc_hrc_shield(channels)
    assert hrc_shield == pytest.approx(
        [4127 / 256, (143 + 4127) / 256, (64738 + 4127) / 256, (162505 + 4127) / 256]
    )


def test_format_proton_data(proton_records: list[dict]) -> None:
    formatted, hrc_bad = get_hrc.format_proton_data(
        Table(proton_records), descrs=HRC_SHIELD_H5_DTYPE
    )

    assert len(formatted) == 3
    assert not np.any(hrc_bad)

    first_time = "2026-12-23T13:20:00Z"
    flux = {
        record["channel"].lower(): record["flux"] * 1000
        for record in proton_records
        if record["time_tag"] == first_time
    }
    first_row = formatted[0]
    assert first_row["hhmm"] == 1320
    assert first_row["satellite"] == 18
    for channel in ("p1", "p3", "p5", "p6", "p7", "p2a", "p8c"):
        assert first_row[channel] == pytest.approx(flux[channel])
    # Channels NOAA no longer provides are flagged as bad
    for channel in ("p2", "p8", "p11"):
        assert first_row[channel] == get_hrc.BAD_VALUE
    assert first_row["hrc_shield"] == pytest.approx(
        expected_hrc_shield(flux["p5"], flux["p6"], flux["p7"])
    )
    assert np.all(np.diff(formatted["time"]) == 300)


def test_format_proton_data_missing_channel_flags_hrc_bad(
    proton_records: list[dict],
) -> None:
    """A shield input channel missing at one time step marks that step bad."""
    second_time = "2026-12-23T13:25:00Z"
    records = [
        record
        for record in proton_records
        if not (record["time_tag"] == second_time and record["channel"] == "P6")
    ]
    formatted, hrc_bad = get_hrc.format_proton_data(
        Table(records), descrs=HRC_SHIELD_H5_DTYPE
    )
    assert list(hrc_bad) == [False, True, False]
    assert formatted["p6"][1] == get_hrc.BAD_VALUE
    assert formatted["hrc_shield"][1] == get_hrc.BAD_VALUE


def test_get_json_data(
    monkeypatch: pytest.MonkeyPatch, proton_records: list[dict]
) -> None:
    monkeypatch.setattr(
        get_hrc.requests,
        "get",
        lambda url: SimpleNamespace(json=lambda: proton_records),
    )
    table = get_hrc.get_json_data("https://example.invalid/protons.json")
    assert len(table) == len(proton_records)


def test_get_json_data_retries_then_exits_quietly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attempts = []

    def failing_get(url: str) -> NoReturn:
        attempts.append(url)
        raise get_hrc.requests.ConnectionError("no network")

    monkeypatch.setattr(get_hrc.requests, "get", failing_get)
    monkeypatch.setattr(get_hrc.time, "sleep", lambda seconds: None)
    with pytest.raises(SystemExit) as exit_info:
        get_hrc.get_json_data("https://example.invalid/protons.json")
    assert exit_info.value.code == 0
    assert len(attempts) == 3
    assert "Warning: failed to open URL" in capsys.readouterr().out


# ---------------------------------------------------------------------------------
# Updating hrc_shield.h5 and the proxy files (main)
# ---------------------------------------------------------------------------------


def run_main(
    monkeypatch: pytest.MonkeyPatch, out_dir: Path, records: list[dict]
) -> list[str]:
    """Run get_hrc.main writing to ``out_dir`` with the NOAA feeds faked."""
    urls_read = []

    def fake_get_json_data(url: str) -> Table:
        urls_read.append(url)
        return Table(records)

    monkeypatch.setattr(get_hrc, "get_json_data", fake_get_json_data)
    monkeypatch.setattr("sys.argv", ["replan-central-get-hrc", "--out", str(out_dir)])
    get_hrc.main()
    return urls_read


def write_initial_h5(out_dir: Path, last_time: float) -> None:
    """Write an hrc_shield.h5 with one row at ``last_time``, as left by earlier runs."""
    initial = np.zeros(1, dtype=HRC_SHIELD_H5_DTYPE)
    initial["time"] = last_time
    with tables.open_file(out_dir / "hrc_shield.h5", mode="w") as h5:
        h5.create_table(h5.root, "data", initial, "HRC Antico shield + GOES")


def read_h5_times(out_dir: Path) -> np.ndarray:
    with tables.open_file(out_dir / "hrc_shield.h5") as h5:
        return h5.root.data.col("time")


def test_main_needs_existing_h5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run_main(monkeypatch, tmp_path, [])
    assert exit_info.value.code == 0
    assert "Warning: No previous GOES shield data" in capsys.readouterr().out


def test_main_appends_new_rows_and_writes_proxy_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proton_records: list[dict]
) -> None:
    # The stored data ends at the first sample time, so only the 2 later ones are new
    first_time = get_hrc.format_proton_data(
        Table(proton_records), descrs=HRC_SHIELD_H5_DTYPE
    )[0]["time"][0]
    write_initial_h5(tmp_path, first_time)

    urls_read = run_main(monkeypatch, tmp_path, proton_records)

    assert urls_read == [get_hrc.URL_6H]  # No gap, so no 7-day feed
    times = read_h5_times(tmp_path)
    assert len(times) == 3
    assert np.all(np.diff(times) == 300)

    # The same data again adds nothing
    run_main(monkeypatch, tmp_path, proton_records)
    assert len(read_h5_times(tmp_path)) == 3

    # hrc_shield.dat, p4gm.dat and p41gm.dat hold "<mean value> <mean unix time>" of
    # the last 3 samples
    for file_name in ("hrc_shield.dat", "p4gm.dat", "p41gm.dat"):
        mean_value, mean_unix_time = (
            float(word) for word in (tmp_path / file_name).read_text().split()
        )
        assert mean_value > 0, file_name
        assert 1.79e9 < mean_unix_time < 1.81e9, file_name  # December 2026
