"""Tests for get_ace: archiving the NOAA ACE EPAM 5-minute feed in ACE.h5.

``data/ace_epam_5m_sample.txt`` is the real NOAA feed ``ace_epam_5m.txt`` from
2026-12-28. Its last rows have NOAA's missing-data values (-1.00e+05).
"""

import io
import urllib.error
from pathlib import Path
from typing import NoReturn

import numpy as np
import pytest
import tables

from replan_central import get_ace

SAMPLE_PATH = Path(__file__).parent / "data" / "ace_epam_5m_sample.txt"


def sample_data_lines() -> list[str]:
    return [
        line
        for line in SAMPLE_PATH.read_text().splitlines()
        if line[:1].isdigit()  # Data lines start with the year
    ]


def run_main(monkeypatch: pytest.MonkeyPatch, h5_path: Path, feed: bytes) -> None:
    """Run get_ace.main on ``h5_path`` with the NOAA feed faked."""
    monkeypatch.setattr(get_ace.urllib.request, "urlopen", lambda url: io.BytesIO(feed))
    monkeypatch.setattr("sys.argv", ["replan-central-get-ace", "--h5", str(h5_path)])
    get_ace.main()


def read_h5(h5_path: Path) -> np.ndarray:
    with tables.open_file(h5_path) as h5:
        return h5.root.data.read()


def test_main_creates_h5_without_trailing_bad_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h5_path = tmp_path / "ACE.h5"
    run_main(monkeypatch, h5_path, SAMPLE_PATH.read_bytes())

    data = read_h5(h5_path)
    # Up to two bad rows (any value negative) are dropped from the end of the feed
    assert len(data) == len(sample_data_lines()) - 2
    first_values = sample_data_lines()[0].split()
    assert data["p3"][0] == float(first_values[11])
    assert data["mjd"][0] == int(first_values[4])
    assert np.all(np.diff(data["time"]) > 0)


def test_main_appends_only_new_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h5_path = tmp_path / "ACE.h5"
    lines = SAMPLE_PATH.read_text().splitlines()
    header = [line for line in lines if not line[:1].isdigit()]
    data_lines = sample_data_lines()

    # First the feed without its last 5 data rows, then the full feed
    first_feed = "\n".join(header + data_lines[:-5]) + "\n"
    run_main(monkeypatch, h5_path, first_feed.encode())
    rows_after_first = len(read_h5(h5_path))

    run_main(monkeypatch, h5_path, SAMPLE_PATH.read_bytes())
    data = read_h5(h5_path)
    assert len(data) > rows_after_first
    assert np.all(np.diff(data["time"]) > 0)  # Nothing stored twice

    # The same data again adds nothing
    run_main(monkeypatch, h5_path, SAMPLE_PATH.read_bytes())
    assert len(read_h5(h5_path)) == len(data)


def test_main_url_failure_exits_quietly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing_urlopen(url: str) -> NoReturn:
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(get_ace.urllib.request, "urlopen", failing_urlopen)
    monkeypatch.setattr(get_ace.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        "sys.argv", ["replan-central-get-ace", "--h5", str(tmp_path / "ACE.h5")]
    )
    with pytest.raises(SystemExit) as exit_info:
        get_ace.main()
    assert exit_info.value.code == 0
    assert "Warning: failed to open URL" in capsys.readouterr().out
    assert not (tmp_path / "ACE.h5").exists()


def test_main_malformed_feed_exits_quietly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run_main(monkeypatch, tmp_path / "ACE.h5", b"<html>not the feed</html>\n")
    assert exit_info.value.code == 0
    assert "Warning: malformed ACE data" in capsys.readouterr().out


def test_main_feed_with_only_bad_rows_adds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropping the trailing bad rows can leave nothing; that must not crash."""
    lines = SAMPLE_PATH.read_text().splitlines()
    header = [line for line in lines if not line[:1].isdigit()]
    bad_rows = [line for line in sample_data_lines() if "-1.00e+05" in line][:1]
    h5_path = tmp_path / "ACE.h5"
    run_main(monkeypatch, h5_path, ("\n".join(header + bad_rows) + "\n").encode())
    assert len(read_h5(h5_path)) == 0
