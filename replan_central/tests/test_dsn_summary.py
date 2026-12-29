"""Tests for replan_central.dsn_summary.

Test data in ``tests/data/dsn_summary``:

- ``comm_2024_177.rdb``: a real iFOT comm events file as written by arc
  (originally ``2024:177:12:30:00.000.rdb``).
- ``comm_2026_357.rdb``: an iFOT comm events file rebuilt from the production
  ``dsn_summary.yaml`` that the Perl ``dsn_summary.pl`` wrote in December 2026.
- ``expected/dsn_summary.*``: the production Perl outputs for ``comm_2026_357.rdb``,
  with one intentional change: the Perl code added 2 s to BOT/EOT times that roll
  over to the next day, which this module does not do. The .dat, .dmp and .xml
  outputs must match these byte for byte. The YAML output is compared by value
  instead: it quotes values such as ``'0035'`` that the Perl output left bare.

The files are stored without colons in their names and copied to a temporary
directory with the arc-style ``YYYY:DOY:HH:MM:SS.sss.rdb`` names as needed.
"""

import doctest
import logging
import re
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest
import yaml

from replan_central import dsn_summary
from replan_central.dsn_summary import (
    OUTPUT_FIELDS,
    OUTPUT_FORMATTERS,
    DsnRecord,
    StaleCommFileError,
    check_comm_file_age,
    column_width,
    escape_non_printable,
    find_latest_comm_file,
    format_yaml,
    main,
    make_pass_record,
    read_comm_rows,
    read_dsn_summary,
)

TEST_DATA_DIR = Path(__file__).parent / "data" / "dsn_summary"
EXPECTED_DIR = TEST_DATA_DIR / "expected"
EXTENSIONS = ["dat", "yaml", "dmp", "xml"]
# Outputs that match the Perl output byte for byte (YAML is compared by value)
EXACT_MATCH_EXTENSIONS = ["dat", "dmp", "xml"]

# Arc-style file name for comm_2026_357.rdb, a "current" time 30 minutes later, and
# a time when that file is more than a day old.
COMM_2026_FILE_NAME = "2026:357:12:00:00.000.rdb"
COMM_2026_CURRENT_DATE = "2026:357:12:30:00.000"
COMM_2026_STALE_DATE = "2026:359:00:00:00.000"

COMM_HEADER = (
    "Type Description\tTStart (GMT)\tTStop (GMT)\tDSN_COMM.bot\tDSN_COMM.eot\t"
    "DSN_COMM.station\tDSN_COMM.config\tDSN_COMM.site\tDSN_COMM.sched_support_time\t"
    "DSN_COMM.activity\tDSN_COMM.lga\tDSN_COMM.soe\n"
    "13S\t21S\t21S\t4N\t4N\t6S\t4S\t9S\t13S\t14S\t1S\t1S\n"
)


def read_expected(extension: str) -> str:
    """Read an expected output file as text (the files are Latin-1 encoded)."""
    return (EXPECTED_DIR / f"dsn_summary.{extension}").read_bytes().decode("latin-1")


def load_perl_yaml_values() -> list[DsnRecord]:
    """Load the Perl-written YAML with every value as the string Perl meant."""
    return yaml.load(read_expected("yaml"), Loader=yaml.BaseLoader)


def run_main(
    comm_dir_path: Path,
    out_dir: Path | str,
    *extra_args: str,
    date: str = COMM_2026_CURRENT_DATE,
) -> int:
    """Run the command on a comm folder and output folder, at ``date``."""
    return main(
        [
            "--comm-dir",
            str(comm_dir_path),
            "--out-dir",
            str(out_dir),
            "--date",
            date,
            *extra_args,
        ]
    )


@pytest.fixture
def comm_dir(tmp_path: Path) -> Path:
    """Directory holding comm_2026_357.rdb under its arc-style file name."""
    comm_dir_path = tmp_path / "comm"
    comm_dir_path.mkdir()
    shutil.copy(
        TEST_DATA_DIR / "comm_2026_357.rdb", comm_dir_path / COMM_2026_FILE_NAME
    )
    return comm_dir_path


@pytest.fixture(scope="module")
def production_records() -> list[DsnRecord]:
    rows = read_comm_rows(TEST_DATA_DIR / "comm_2026_357.rdb")
    return [make_pass_record(row.values) for row in rows]


@pytest.fixture
def dsn_log(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    """Captured log of replan_central.dsn_summary, from INFO up."""
    caplog.set_level(logging.INFO, logger="replan_central.dsn_summary")
    return caplog


def test_docstring_examples() -> None:
    """The examples in the dsn_summary docstrings run and give the output shown."""
    results = doctest.testmod(dsn_summary)
    assert results.attempted > 0
    assert results.failed == 0


# ---------------------------------------------------------------------------------
# Reading comm files
# ---------------------------------------------------------------------------------


def test_find_latest_comm_file_picks_latest_name(tmp_path: Path) -> None:
    for name in [
        "2024:177:12:20:00.000.rdb",
        "2024:177:12:30:00.000.rdb",
        "2024:176:23:59:00.000.rdb",
        "zzz_not_a_comm_file.rdb",
        "2024:177:12:40:00.000.txt",
    ]:
        (tmp_path / name).write_text("")
    assert find_latest_comm_file(tmp_path).name == "2024:177:12:30:00.000.rdb"


def test_find_latest_comm_file_raises_when_none(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="no iFOT comm events files"):
        find_latest_comm_file(tmp_path)


def test_check_comm_file_age_ok() -> None:
    path = Path("2024:174:19:50:00.000.rdb")
    check_comm_file_age(path, current_unix_time=1719085800.0 + 86000, max_age_days=1.0)


def test_check_comm_file_age_too_old() -> None:
    path = Path("2024:174:19:50:00.000.rdb")
    with pytest.raises(StaleCommFileError, match="too old"):
        check_comm_file_age(
            path, current_unix_time=1719085800.0 + 86400, max_age_days=1.0
        )


def test_read_comm_rows_real_file() -> None:
    rows = read_comm_rows(TEST_DATA_DIR / "comm_2024_177.rdb")
    assert len(rows) == 28
    assert rows[0].line_number == 3
    assert rows[0].problem is None
    first_row = rows[0].values
    assert first_row["TStart (GMT)"] == "2024:174:18:50:00.000"
    assert first_row["DSN_COMM.bot"] == "1950"
    assert first_row["DSN_COMM.station"] == "DSS-56"
    assert first_row["DSN_COMM.site"] == "MADRID"
    assert first_row["DSN_COMM.activity"] == "TKG PASS"
    # The LGA field is a Latin-1 non-breaking space, which is kept (the Perl code only
    # stripped ASCII whitespace).
    assert first_row["DSN_COMM.lga"] == "\xa0"


def test_read_comm_rows_strips_ascii_whitespace_and_skips_comments(
    tmp_path: Path,
) -> None:
    rdb_path = tmp_path / "test.rdb"
    rdb_path.write_bytes(
        b"# comment line\n"
        b"TStart (GMT)\tDSN_COMM.bot\tDSN_COMM.site\n"
        b"21S\t4N\t9S\n"
        b"  2024:174:18:50:00.000 \t0300\t\n"
    )
    rows = read_comm_rows(rdb_path)
    assert len(rows) == 1
    assert rows[0].values == {
        "TStart (GMT)": "2024:174:18:50:00.000",
        "DSN_COMM.bot": "0300",
        "DSN_COMM.site": "",
    }
    # Line numbers count every line in the file, including the comment
    assert rows[0].line_number == 4
    assert rows[0].text == "  2024:174:18:50:00.000 \t0300\t"


def test_read_comm_rows_splits_only_on_newline(tmp_path: Path) -> None:
    """Latin-1 control characters such as \\x85 must not split a row (as in Perl)."""
    rdb_path = tmp_path / "test.rdb"
    rdb_path.write_bytes(
        b"TStart (GMT)\tDSN_COMM.activity\r\n"
        b"21S\t14S\r\n"
        b"2024:174:18:50:00.000\tTKG\x85PASS\x0c\r\n"
    )
    rows = read_comm_rows(rdb_path)
    assert len(rows) == 1
    assert rows[0].values["DSN_COMM.activity"] == "TKG\x85PASS"


# ---------------------------------------------------------------------------------
# Making records
# ---------------------------------------------------------------------------------


def make_row(
    tstart: str, bot: str, eot: str, prefix: str = "DSN_COMM", lga: str = "\xa0"
) -> dict[str, str]:
    return {
        "Type Description": "DSN Comm Time",
        "TStart (GMT)": tstart,
        f"{prefix}.bot": bot,
        f"{prefix}.eot": eot,
        f"{prefix}.station": "DSS-24",
        f"{prefix}.config": "0077",
        f"{prefix}.site": "GOLDSTONE",
        f"{prefix}.sched_support_time": "174/1850-2105",
        f"{prefix}.activity": "TKG PASS",
        f"{prefix}.lga": lga,
        f"{prefix}.soe": "A",
    }


def record_values(record: DsnRecord) -> dict[str, str]:
    return {field: entry["value"] for field, entry in record.items()}


def test_make_pass_record_real_row() -> None:
    row = read_comm_rows(TEST_DATA_DIR / "comm_2024_177.rdb")[0].values
    record = make_pass_record(row)
    assert record_values(record) == {
        "sched_support_time": "174/1850-2105",
        "bot": "1950",
        "eot": "2050",
        "activity": "TKG PASS",
        "soe": "O",
        "station": "DSS-56",
        "site": "MADRID",
        "lga": "\xa0",
        "track_local": "1550-1650 EDT, Sat 22 Jun",
        "bot_year_day": "2024 174.826",
        "eot_year_day": "2024 174.868",
        "bot_date": "2024:174:19:50:00.000",
        "eot_date": "2024:174:20:50:00.000",
        "bot_time": "1719085800",
        "eot_time": "1719089400",
    }
    assert record["track_local"]["label"] == "Track time (local)"
    assert set(record) == {output_field.name for output_field in OUTPUT_FIELDS}


def test_make_pass_record_rolls_over_to_next_day() -> None:
    # Support starts at 23:50 but BOT is 00:35, so the track is on the next day.
    # The Perl code also added 2 s here; this module does not.
    row = make_row("2026:363:23:50:00.000", bot="0035", eot="0135")
    values = record_values(make_pass_record(row))
    assert values["bot_date"] == "2026:364:00:35:00.000"
    assert values["eot_date"] == "2026:364:01:35:00.000"
    assert values["bot_time"] == "1798590900"
    assert values["bot_year_day"] == "2026 364.024"
    assert values["track_local"] == "1935-2035 EST, Tue 29 Dec"


@pytest.mark.parametrize(
    ("support_start", "bot", "bot_date", "bot_year_day"),
    [
        # Rollover past the end of a normal year
        ("2026:365:23:50:00.000", "0035", "2027:001:00:35:00.000", "2027   1.024"),
        # Leap year: day 365 rolls to day 366, and day 366 to the next year
        ("2024:365:23:50:00.000", "0010", "2024:366:00:10:00.000", "2024 366.007"),
        ("2024:366:23:50:00.000", "0010", "2025:001:00:10:00.000", "2025   1.007"),
    ],
)
def test_make_pass_record_year_end_rollover(
    support_start: str, bot: str, bot_date: str, bot_year_day: str
) -> None:
    row = make_row(support_start, bot=bot, eot="0200")
    values = record_values(make_pass_record(row))
    assert values["bot_date"] == bot_date
    assert values["bot_year_day"] == bot_year_day


def test_make_pass_record_daylight_saving_end() -> None:
    """Known quirk, same as the Perl code: around the switch from EDT to EST, BOT
    and EOT can show the same local time, and the zone is the one at BOT.

    On 2026 Nov 1, 05:30 UTC is 01:30 EDT and 06:30 UTC is 01:30 EST.
    """
    row = make_row("2026:305:05:00:00.000", bot="0530", eot="0630")
    values = record_values(make_pass_record(row))
    assert values["track_local"] == "0130-0130 EDT, Sun  1 Nov"


def test_make_pass_record_zero_pads_bot_eot() -> None:
    row = make_row("2024:175:02:00:00.000", bot="300", eot="400")
    values = record_values(make_pass_record(row))
    assert values["bot"] == "0300"
    assert values["eot"] == "0400"
    assert values["bot_date"] == "2024:175:03:00:00.000"


def test_make_pass_record_passplan_columns() -> None:
    row = make_row("2024:175:02:00:00.000", bot="0300", eot="0400", prefix="PASSPLAN")
    values = record_values(make_pass_record(row, dsn_type="PASSPLAN"))
    assert values["station"] == "DSS-24"
    assert values["bot"] == "0300"


@pytest.mark.parametrize(
    ("tstart", "bot", "eot", "message"),
    [
        ("2024:175:02:00:00.000", "03:00", "0400", "BOT '03:00' is not an HHMM time"),
        ("2024:175:02:00:00.000", "2575", "0400", "BOT '2575' is not an HHMM time"),
        ("2024:175:02:00:00.000", "0300", "9999", "EOT '9999' is not an HHMM time"),
        ("2024:175:99:30", "0300", "0400", "TStart (GMT) '2024:175:99:30' is not a"),
        ("2024:367:02:00", "0300", "0400", "TStart (GMT) '2024:367:02:00' is not a"),
    ],
    ids=["BOT not digits", "BOT hour 25", "EOT minute 99", "TStart hour 99", "day 367"],
)
def test_make_pass_record_bad_times_raise(
    tstart: str, bot: str, eot: str, message: str
) -> None:
    row = make_row(tstart, bot=bot, eot=eot)
    with pytest.raises(ValueError, match=re.escape(message)):
        make_pass_record(row)


def test_track_local_positions_used_by_make_timeline(
    production_records: list[DsnRecord],
) -> None:
    """make_timeline.py slices track_local and station at fixed positions."""
    rollover_row = make_row("2026:363:23:50:00.000", bot="0035", eot="0135")
    for record in [*production_records, make_pass_record(rollover_row)]:
        track = record["track_local"]["value"]
        assert track[:4].isdigit()  # BOT local HHMM
        assert track[10:13] in ("EST", "EDT")
        assert track[15:18] in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        assert track[18] == " "
        assert track[4] == "-"
        assert track[:9].replace("-", "").isdigit()  # HHMM-HHMM label
        assert record["station"]["value"][4:6].isdigit()


# ---------------------------------------------------------------------------------
# Output formats
# ---------------------------------------------------------------------------------


@pytest.mark.parametrize("extension", EXACT_MATCH_EXTENSIONS)
def test_output_matches_perl_production_file(
    production_records: list[DsnRecord], extension: str
) -> None:
    """These outputs reproduce the Perl dsn_summary.pl output byte for byte."""
    formatter = OUTPUT_FORMATTERS[extension]
    assert formatter(production_records) == read_expected(extension)


def test_yaml_matches_perl_values(production_records: list[DsnRecord]) -> None:
    """A standard YAML load gives the same strings Perl wrote (and meant)."""
    loaded = yaml.safe_load(format_yaml(production_records))
    assert loaded == load_perl_yaml_values()


@pytest.mark.parametrize(
    "value",
    [
        "0035",  # Bare, YAML 1.1 reads this as octal 29
        "0800",
        "1915",
        "1797794100",
        "yes",
        "on",
        "~",
        "12:30",  # Bare, YAML 1.1 reads this as base 60
        "2026-12-23",  # Bare, YAML reads this as a date
        "",
        "a: b",
        "it's",
        "1415-1515 EST, Sun 20 Dec",
    ],
)
def test_yaml_values_round_trip_as_strings(value: str) -> None:
    records = [{"field": {"label": "Label", "value": value}}]
    assert yaml.safe_load(format_yaml(records)) == records


def test_yaml_layout() -> None:
    records = [
        {
            "station": {"label": "Station", "value": "DSS-24"},
            "bot": {"label": "BOT", "value": "0035"},
            "lga": {"label": "LGA", "value": "\xa0"},
        }
    ]
    # Keys sorted, ambiguous values quoted, non-ASCII removed (as the Perl did)
    assert format_yaml(records) == (
        "--- #YAML:1.0\n"
        "- bot:\n"
        "    label: BOT\n"
        "    value: '0035'\n"
        "  lga:\n"
        "    label: LGA\n"
        "    value: ''\n"
        "  station:\n"
        "    label: Station\n"
        "    value: DSS-24\n"
    )


def test_read_dsn_summary_keeps_strings(tmp_path: Path) -> None:
    """read_dsn_summary also reads older Perl-written files correctly."""
    yaml_path = tmp_path / "dsn_summary.yaml"
    yaml_path.write_text(read_expected("yaml"))
    records = read_dsn_summary(yaml_path)
    assert len(records) == 26
    # A plain YAML 1.1 loader would read "0035" as the octal integer 29.
    bot_values = [record["bot"]["value"] for record in records]
    assert "0035" in bot_values
    assert records[0]["track_local"] == {
        "label": "Track time (local)",
        "value": "1415-1515 EST, Sun 20 Dec",
    }


@pytest.mark.skipif(shutil.which("perl") is None, reason="perl not available")
def test_perl_dump_evaluates_in_perl(comm_dir: Path, tmp_path: Path) -> None:
    """The .dmp file can still be read the way Perl readers read it."""
    assert run_main(comm_dir, tmp_path) == 0
    perl_code = (
        "local $/; open(my $fh, $ARGV[0]) or die $!; my $VAR1; eval <$fh>; die $@ if $@;"
        " print scalar(@$VAR1), ' ', $VAR1->[0]{station}{value};"
    )
    completed = subprocess.run(
        ["perl", "-e", perl_code, str(tmp_path / "dsn_summary.dmp")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.stdout == "26 DSS-23"


# ---------------------------------------------------------------------------------
# Command line tool
# ---------------------------------------------------------------------------------


def assert_outputs_match_expected(out_dir: Path) -> None:
    for extension in EXACT_MATCH_EXTENSIONS:
        output_text = (
            (out_dir / f"dsn_summary.{extension}").read_bytes().decode("latin-1")
        )
        assert output_text == read_expected(extension), extension
    yaml_text = (out_dir / "dsn_summary.yaml").read_text(encoding="ascii")
    assert yaml.safe_load(yaml_text) == load_perl_yaml_values()
    # Only the four output files are written
    assert sorted(path.name for path in out_dir.iterdir()) == sorted(
        f"dsn_summary.{extension}" for extension in EXTENSIONS
    )


def test_main_writes_all_outputs_to_each_out_dir(
    comm_dir: Path, tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    out_dirs = [tmp_path / "out1", tmp_path / "nested" / "out2"]
    assert run_main(comm_dir, out_dirs[0], "--out-dir", str(out_dirs[1])) == 0
    for out_dir in out_dirs:
        assert_outputs_match_expected(out_dir)
    assert "no upcoming DSN comm" not in dsn_log.text


def test_main_accepts_colon_separated_out_dirs(comm_dir: Path, tmp_path: Path) -> None:
    out_dirs = [tmp_path / "out1", tmp_path / "out2"]
    assert run_main(comm_dir, f"{out_dirs[0]}:{out_dirs[1]}") == 0
    for out_dir in out_dirs:
        assert_outputs_match_expected(out_dir)


def test_main_uses_ska_defaults(
    comm_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ska_root = tmp_path / "ska"
    default_comm_dir = ska_root / "data" / "arc3" / "iFOT_events"
    default_comm_dir.mkdir(parents=True)
    comm_dir.rename(default_comm_dir / "comm")
    monkeypatch.setenv("SKA", str(ska_root))
    assert main(["--date", COMM_2026_CURRENT_DATE]) == 0
    assert_outputs_match_expected(ska_root / "data" / "dsn_summary")


def test_main_stale_file_fails(
    comm_dir: Path, tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    out_dir = tmp_path / "out"
    assert run_main(comm_dir, out_dir, date=COMM_2026_STALE_DATE) == 1
    assert "ERROR" in dsn_log.text
    assert "too old" in dsn_log.text
    assert not out_dir.exists()


def test_main_allow_stale_writes_outputs(
    comm_dir: Path, tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    out_dir = tmp_path / "out"
    assert run_main(comm_dir, out_dir, "--allow-stale", date=COMM_2026_STALE_DATE) == 0
    assert "too old" in dsn_log.text
    assert_outputs_match_expected(out_dir)


def test_main_no_comm_files_fails(
    tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    assert run_main(tmp_path, tmp_path / "out") == 1
    assert "no iFOT comm events files" in dsn_log.text


def test_main_requires_ska_without_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKA", raising=False)
    with pytest.raises(SystemExit) as exit_info:
        main([])
    assert exit_info.value.code == 2


def test_main_warns_when_no_upcoming_comm(
    comm_dir: Path, tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    """All passes are in the past: still write the files, but log a warning."""
    out_dir = tmp_path / "out"
    exit_code = run_main(
        comm_dir, out_dir, "--max-age", "30", date="2027:010:00:00:00.000"
    )
    assert exit_code == 0
    assert "WARNING" in dsn_log.text
    assert "no upcoming DSN comm" in dsn_log.text
    assert_outputs_match_expected(out_dir)


def test_main_empty_schedule(tmp_path: Path, dsn_log: pytest.LogCaptureFixture) -> None:
    """A comm file with no passes writes empty outputs and warns.

    The YAML must load as an empty list, not None: make_timeline.py loops over it.
    """
    comm_dir_path = tmp_path / "comm"
    comm_dir_path.mkdir()
    (comm_dir_path / COMM_2026_FILE_NAME).write_text(COMM_HEADER)
    out_dir = tmp_path / "out"

    assert run_main(comm_dir_path, out_dir) == 0

    assert "no upcoming DSN comm" in dsn_log.text
    yaml_text = (out_dir / "dsn_summary.yaml").read_text()
    assert yaml_text == "--- #YAML:1.0\n[]\n"
    assert yaml.safe_load(yaml_text) == []
    assert read_dsn_summary(out_dir / "dsn_summary.yaml") == []
    assert (out_dir / "dsn_summary.dmp").read_text() == "$VAR1 = [];\n"
    dat_lines = (out_dir / "dsn_summary.dat").read_text().splitlines()
    assert len(dat_lines) == 2  # Header and dashes only
    assert len(ElementTree.parse(out_dir / "dsn_summary.xml").getroot()) == 0


# ---------------------------------------------------------------------------------
# Bad rows
# ---------------------------------------------------------------------------------

BAD_ROW_LINE_NUMBER = 7  # The 5th pass in comm_2026_357.rdb (DSS-36, 2026:356)


def original_line(line_number: int) -> str:
    text = (TEST_DATA_DIR / "comm_2026_357.rdb").read_bytes().decode("latin-1")
    return text.split("\n")[line_number - 1]


def make_comm_dir_with_line(tmp_path: Path, line_number: int, new_line: str) -> Path:
    """Copy comm_2026_357.rdb with one line replaced, under its arc-style name."""
    comm_dir_path = tmp_path / "comm"
    comm_dir_path.mkdir()
    lines = (TEST_DATA_DIR / "comm_2026_357.rdb").read_bytes().decode("latin-1")
    lines = lines.split("\n")
    lines[line_number - 1] = new_line
    (comm_dir_path / COMM_2026_FILE_NAME).write_bytes(
        "\n".join(lines).encode("latin-1")
    )
    return comm_dir_path


def test_main_skips_bad_row_writes_rest_and_fails(
    tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    bad_line = original_line(BAD_ROW_LINE_NUMBER).replace("\t0320\t", "\tXX20\t")
    comm_dir_path = make_comm_dir_with_line(tmp_path, BAD_ROW_LINE_NUMBER, bad_line)
    out_dir = tmp_path / "out"

    assert run_main(comm_dir_path, out_dir) == 1

    comm_file = comm_dir_path / COMM_2026_FILE_NAME
    assert f"skipped comm pass at {comm_file} line 7\n" in dsn_log.text
    assert (
        "  (iFOT DSN_COMM event TStart 2026:356:02:35:00.000, station DSS-36): "
        "BOT 'XX20' is not an HHMM time\n"
    ) in dsn_log.text
    assert "  row: " + escape_non_printable(bad_line) in dsn_log.text
    assert "\\xa0" in dsn_log.text  # Non-printing LGA shown escaped

    # The other 25 passes are written
    expected_values = load_perl_yaml_values()
    # Records are numbered from 0; file line 3 (after the 2 header lines) is the first
    del expected_values[BAD_ROW_LINE_NUMBER - 3]
    written = yaml.safe_load((out_dir / "dsn_summary.yaml").read_text())
    assert written == expected_values
    assert len((out_dir / "dsn_summary.dat").read_text().splitlines()) == 2 + 25


@pytest.mark.parametrize(
    ("bad_line", "message"),
    [
        (
            original_line(BAD_ROW_LINE_NUMBER).replace(
                "2026:356:02:35:00.000", "2026:356:2:35", 1
            ),
            "TStart (GMT) '2026:356:2:35' is not a YYYY:DOY:HH:MM:SS date",
        ),
        (
            original_line(BAD_ROW_LINE_NUMBER) + "\textra",
            "has 13 fields but the header has 12 columns",
        ),
        (
            # Cut off after EOT: no station, site or support time
            "\t".join(original_line(BAD_ROW_LINE_NUMBER).split("\t")[:5]),
            "has 5 fields but the header has 12 columns",
        ),
    ],
    ids=["bad TStart", "extra field", "short row"],
)
def test_main_skips_other_bad_rows(
    tmp_path: Path, dsn_log: pytest.LogCaptureFixture, bad_line: str, message: str
) -> None:
    comm_dir_path = make_comm_dir_with_line(tmp_path, BAD_ROW_LINE_NUMBER, bad_line)
    assert run_main(comm_dir_path, tmp_path / "out") == 1
    assert message in dsn_log.text


def write_comm_file(tmp_path: Path, lines: list[str]) -> Path:
    """Write a comm folder holding one comm file made of ``lines``."""
    comm_dir_path = tmp_path / "comm"
    comm_dir_path.mkdir()
    (comm_dir_path / COMM_2026_FILE_NAME).write_bytes(
        ("\n".join(lines) + "\n").encode("latin-1")
    )
    return comm_dir_path


def test_main_all_rows_bad_keeps_existing_outputs(
    tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    """If no row is usable, the last good DSN summary is left in place, not emptied."""
    bad_rows = []
    for line_number in (3, 4):
        fields = original_line(line_number).split("\t")
        fields[3] = "XX" + fields[3][2:]  # BOT is the 4th field
        bad_rows.append("\t".join(fields))
    comm_dir_path = write_comm_file(
        tmp_path, [original_line(1), original_line(2), *bad_rows]
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    for extension in ("dat", "yaml", "dmp", "xml"):
        shutil.copy(EXPECTED_DIR / f"dsn_summary.{extension}", out_dir)

    assert run_main(comm_dir_path, out_dir) == 1

    for extension in ("dat", "yaml", "dmp", "xml"):
        assert (out_dir / f"dsn_summary.{extension}").read_bytes() == (
            EXPECTED_DIR / f"dsn_summary.{extension}"
        ).read_bytes()
    assert "no usable comm passes" in dsn_log.text
    assert "all 2 rows were skipped" in dsn_log.text


def test_main_missing_type_line_fails_whole_file(
    tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    """Without the RDB type line, the first pass must not be taken for it."""
    comm_dir_path = write_comm_file(
        tmp_path, [original_line(1), original_line(3), original_line(4)]
    )
    out_dir = tmp_path / "out"
    assert run_main(comm_dir_path, out_dir) == 1
    assert "line 2 is not an RDB column type line" in dsn_log.text
    assert not out_dir.exists()


def test_main_missing_required_column_fails_whole_file(
    tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    header = original_line(1).replace("TStart (GMT)", "Start time")
    comm_dir_path = make_comm_dir_with_line(tmp_path, 1, header)
    out_dir = tmp_path / "out"
    assert run_main(comm_dir_path, out_dir) == 1
    assert "has no 'TStart (GMT)' column" in dsn_log.text
    assert not out_dir.exists()


# ---------------------------------------------------------------------------------
# Writing outputs
# ---------------------------------------------------------------------------------


def test_main_overwrites_existing_outputs_in_place(
    comm_dir: Path, tmp_path: Path
) -> None:
    """Existing output files are overwritten in place, as the Perl did.

    The file keeps its identity (inode, owner, permissions), so for example a hard
    link to it made by another team's copy setup sees the new contents.
    """
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    dat_path = out_dir / "dsn_summary.dat"
    dat_path.write_text("old contents\n")
    hard_link_path = tmp_path / "linked_copy.dat"
    hard_link_path.hardlink_to(dat_path)
    inode_before = dat_path.stat().st_ino

    assert run_main(comm_dir, out_dir) == 0

    assert dat_path.stat().st_ino == inode_before
    assert hard_link_path.read_bytes().decode("latin-1") == read_expected("dat")


def test_main_output_folder_not_writable_fails(
    comm_dir: Path, tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    """An output folder that can't be created or written gives exit 1 and an ERROR."""
    blocking_file = tmp_path / "not_a_folder"
    blocking_file.write_text("a file where the output folder should be\n")
    assert run_main(comm_dir, blocking_file) == 1
    assert "ERROR" in dsn_log.text
    assert str(blocking_file) in dsn_log.text


def test_main_failed_run_leaves_previous_outputs_untouched(
    comm_dir: Path, tmp_path: Path
) -> None:
    """A run that fails before writing (here: stale comm file) changes nothing."""
    out_dir = tmp_path / "out"
    assert run_main(comm_dir, out_dir) == 0

    def snapshot() -> dict[str, tuple[bytes, int]]:
        return {
            path.name: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in out_dir.iterdir()
        }

    before = snapshot()
    assert run_main(comm_dir, out_dir, date=COMM_2026_STALE_DATE) == 1
    assert snapshot() == before


# ---------------------------------------------------------------------------------
# Documentation
# ---------------------------------------------------------------------------------

DOCS_PATH = Path(__file__).parents[2] / "docs" / "dsn_summary.md"


@pytest.mark.skipif(not DOCS_PATH.exists(), reason="needs a source checkout with docs/")
def test_docs_dat_column_positions_match_code() -> None:
    """docs/dsn_summary.md documents the .dat column positions other teams rely on."""
    documented = dict(
        re.findall(
            r"^\| ([A-Za-z() ]+?) \| `\[(\d+:\d+)\]` \|$", DOCS_PATH.read_text(), re.M
        )
    )
    computed = {}
    position = 0
    for output_field in OUTPUT_FIELDS:
        if output_field.table_format is None:
            continue
        start = position + (1 if output_field.table_format.startswith(" ") else 0)
        end = start + column_width(output_field.table_format)
        computed[output_field.label] = f"{start}:{end}"
        position = end + 1  # Every column is followed by one space
    assert documented == computed


def test_successful_run_log_passes_arc_log_check(
    comm_dir: Path, tmp_path: Path, dsn_log: pytest.LogCaptureFixture
) -> None:
    """A good run logs nothing that the arc task's daily log check reports.

    The patterns are those in replan_central/task_schedule.cfg for arc.log.
    """
    arc_log_check_patterns = [
        "uninitialized value",
        "(?<!Program caused arithmetic )error",
        r"warning(?!:\s+\d+\s)",
        "fatal",
        "undefined value",
        "failed",
    ]
    assert run_main(comm_dir, tmp_path / "out") == 0
    assert dsn_log.messages  # The run does log (INFO lines)
    for message in dsn_log.messages:
        for pattern in arc_log_check_patterns:
            assert not re.search(pattern, message, re.IGNORECASE), (pattern, message)
