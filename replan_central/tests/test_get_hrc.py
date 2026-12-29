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
