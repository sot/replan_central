#!/usr/bin/env python3
"""Replay real arc iFOT comm files through replan-central-dsn-summary.

Each comm file in ``--comm-dir`` is run through the DSN summary on its own, with
"now" set to that file's query time, as it would have been in production. Each run
must exit 0 without warnings or errors, and its outputs must be consistent:

- every ``dsn_summary.dat`` line is 103 characters;
- ``dsn_summary.yaml`` loads with every value as a string;
- ``.dat``, ``.yaml`` and ``.dmp`` (loaded by Perl, if ``perl`` is available) have
  the same number of passes.

The script uses the replan_central code of the checkout it is in, not an installed
copy. It reads the comm files and writes only in a new subfolder of ``--work-dir``.

Usage::

    python validate/replay_dsn_summary.py \\
        --comm-dir /proj/sot/ska/data/arc3/iFOT_events/comm \\
        --work-dir /tmp/dsn_replay
"""

import argparse
import collections
import logging
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

# Use this checkout's replan_central, not an installed one.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from replan_central.dsn_summary import (  # noqa: E402
    COMM_FILE_GLOB,
    comm_file_unix_time,
    format_doy_date,
    main,
)

PERL_PASS_COUNT = (
    "local $/; open(my $fh, $ARGV[0]) or die $!; my $VAR1; eval <$fh>; die $@ if $@;"
    " print scalar(@$VAR1);"
)
DAT_LINE_LENGTH = 103


class RecordList(logging.Handler):
    """Logging handler that keeps the records it receives."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--comm-dir", type=Path, required=True, help="Folder of arc comm .rdb files"
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        required=True,
        help="Scratch folder; each run works in a new subfolder of it",
    )
    return parser


def check_outputs(out_dir: Path, has_perl: bool) -> tuple[list[str], list[dict]]:
    """Check one run's outputs; return the problems found and the YAML records."""
    problems = []
    dat_lines = (out_dir / "dsn_summary.dat").read_text(encoding="latin-1").splitlines()
    records = yaml.safe_load((out_dir / "dsn_summary.yaml").read_text())
    if any(len(line) != DAT_LINE_LENGTH for line in dat_lines):
        problems.append(".dat line not 103 characters")
    if not all(
        isinstance(field["value"], str)
        for record in records
        for field in record.values()
    ):
        problems.append("YAML value not a string")
    if len(dat_lines) != len(records) + 2:
        problems.append(f".dat has {len(dat_lines) - 2} passes, YAML {len(records)}")
    if has_perl:
        perl_count = subprocess.run(
            ["perl", "-e", PERL_PASS_COUNT, str(out_dir / "dsn_summary.dmp")],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        if perl_count != str(len(records)):
            problems.append(f".dmp has {perl_count} passes, YAML {len(records)}")
    return problems, records


def make_run_dir(work_dir: Path) -> Path:
    """Make and return a new, empty folder for this run inside ``work_dir``.

    Nothing already in ``work_dir`` is touched, so a mistyped ``--work-dir`` can't
    delete data.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{Path(__file__).stem}-", dir=work_dir))


def replay(comm_dir: Path, work_dir: Path) -> int:
    """Replay every comm file and print a summary. Returns the number of failures."""
    run_dir = make_run_dir(work_dir)
    print(f"Working in {run_dir}")
    log_records = RecordList()
    dsn_logger = logging.getLogger("replan_central.dsn_summary")
    dsn_logger.addHandler(log_records)
    dsn_logger.propagate = False
    has_perl = shutil.which("perl") is not None

    comm_files = sorted(comm_dir.glob(COMM_FILE_GLOB))
    if not comm_files:
        print(f"No comm files matching {COMM_FILE_GLOB} in {comm_dir}")
        return 1
    single_file_dir = run_dir / "comm"
    out_dir = run_dir / "out"
    exit_codes: collections.Counter = collections.Counter()
    failures = []
    pass_counts = []
    stations: collections.Counter = collections.Counter()
    next_day_passes = 0
    started = time.time()
    for comm_file in comm_files:
        shutil.rmtree(single_file_dir, ignore_errors=True)
        single_file_dir.mkdir()
        shutil.copy(comm_file, single_file_dir / comm_file.name)
        log_records.records.clear()
        now = format_doy_date(comm_file_unix_time(comm_file))
        exit_code = main(
            [
                "--comm-dir",
                str(single_file_dir),
                "--out-dir",
                str(out_dir),
                "--date",
                now,
            ]
        )
        exit_codes[exit_code] += 1
        messages = [
            record.getMessage()
            for record in log_records.records
            if record.levelno >= logging.WARNING
        ]
        if exit_code != 0 or messages:
            failures.append((comm_file.name, f"exit {exit_code}", messages))
            continue
        problems, records = check_outputs(out_dir, has_perl)
        if problems:
            failures.append((comm_file.name, "output check", problems))
        pass_counts.append(len(records))
        for record in records:
            stations[record["station"]["value"]] += 1
            support_day = record["sched_support_time"]["value"][:3]
            next_day_passes += record["bot_date"]["value"][5:8] != support_day

    print(
        f"Comm files replayed: {len(comm_files)} ({comm_files[0].name} .. "
        f"{comm_files[-1].name}) in {time.time() - started:.0f} s"
    )
    print(f"Exit codes: {dict(exit_codes)}")
    print(f"Runs with a warning, error or failed output check: {len(failures)}")
    for failure in failures[:20]:
        print(f"    {failure}")
    if pass_counts:
        print(f"Passes per file: {min(pass_counts)} to {max(pass_counts)}")
        print(f"Stations (pass count over all files): {dict(stations.most_common())}")
        print(f"Passes with BOT on the day after the support start: {next_day_passes}")
    perl_note = "" if has_perl else " (perl not found: .dmp not checked)"
    print(f"Output checks: .dat widths, YAML strings, pass counts{perl_note}")
    return len(failures)


if __name__ == "__main__":
    args = get_parser().parse_args()
    sys.exit(1 if replay(args.comm_dir, args.work_dir) else 0)
