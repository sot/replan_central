#!/usr/bin/env python3
"""Run the jobwatch hourly mta report against DSN summary failure scenarios.

This builds a fake ``$SKA`` tree in a new subfolder of ``--work-dir`` with fresh Replan Central
(arc3) files and a ``dsn_summary.yaml`` written by this checkout's
replan-central-dsn-summary from a schedule with passes in the next day, then runs
the hourly mta report (``skawatch_hourly --jobs=mta``) from a sot/jobwatch checkout
for each scenario:

- good: all DSN checks pass;
- empty schedule: ``next DSN comm in dsn_summary.yaml`` fails;
- half-written YAML: the same check fails, and the report must not crash;
- YAML 3 hours old: the ``dsn_summary.yaml`` age check fails;
- empty eclipse iFOT folder: that one check fails, and the report must not crash.

No email is sent: jobwatch's sendmail is replaced so the subject that would be sent
is captured instead. Each scenario passes if the subject lists exactly the expected
failing check on top of the "good" scenario's baseline, and the report did not
crash; the script exits 1 if any scenario fails. The hourly report also fetches the
live Replan Central web pages (its URL checks), so it needs network access. Items
listed in every scenario are baseline failures of the fake tree, for example
``ACE.h5`` when ``--ace-h5`` is not given, or the MTA snapshot when /data/mta4 is
not mounted.

Usage::

    python validate/dsn_hourly_watch_scenarios.py \\
        --jobwatch-dir ~/git/jobwatch \\
        --work-dir /tmp/dsn_hourly_watch \\
        --ace-h5 /proj/sot/ska/data/arc3/ACE.h5
"""

import argparse
import os
import sys
import tempfile
import time
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

# Use this checkout's replan_central, not an installed one.
REPO_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_DIR))

from replan_central import dsn_summary  # noqa: E402

IFOT_QUERIES = [
    "comm",
    "eclipse",
    "grating",
    "load_segment",
    "maneuver",
    "momentum_mon",
    "or_er",
    "radmon",
    "safe",
    "sim",
    "sun_pos_mon",
]
WEB_FILES = ["index.html", "chandra.snapshot", "ACE_5min.gif"]
DSN_AND_IFOT_CHECKS = {
    "dsn_summary.yaml",
    "next DSN comm in dsn_summary.yaml",
    *IFOT_QUERIES,
}
COMM_HEADER = (
    "Type Description\tTStart (GMT)\tTStop (GMT)\tDSN_COMM.bot\tDSN_COMM.eot\t"
    "DSN_COMM.station\tDSN_COMM.config\tDSN_COMM.site\tDSN_COMM.sched_support_time\t"
    "DSN_COMM.activity\tDSN_COMM.lga\tDSN_COMM.soe\n"
    "13S\t21S\t21S\t4N\t4N\t6S\t4S\t9S\t13S\t14S\t1S\t1S\n"
)


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--jobwatch-dir", type=Path, required=True, help="sot/jobwatch checkout"
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        required=True,
        help="Scratch folder; each run builds its fake SKA tree in a new subfolder of it",
    )
    parser.add_argument(
        "--ace-h5", type=Path, help="Real ACE.h5 to link into the fake tree (optional)"
    )
    return parser


def doy_date(when: datetime) -> str:
    return when.strftime("%Y:%j:%H:%M:00.000")


def make_upcoming_comm_file(comm_dir: Path) -> None:
    """Write an arc-style comm file with passes 2, 10 and 20 hours from now."""
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    rows = []
    for hours_ahead in (2, 10, 20):
        support_start = now + timedelta(hours=hours_ahead)
        support_stop = support_start + timedelta(hours=2, minutes=15)
        bot = support_start + timedelta(minutes=45)
        eot = bot + timedelta(hours=1)
        support_time = f"{support_start:%j}/{support_start:%H%M}-{support_stop:%H%M}"
        rows.append(
            "\t".join(
                [
                    "DSN Comm Time",
                    doy_date(support_start),
                    doy_date(support_stop),
                    f"{bot:%H%M}",
                    f"{eot:%H%M}",
                    "DSS-24",
                    "0077",
                    "GOLDSTONE",
                    support_time,
                    "TKG PASS",
                    "\xa0",
                    "A",
                ]
            )
        )
    comm_file = comm_dir / f"{doy_date(now)}.rdb"
    comm_file.write_bytes((COMM_HEADER + "\n".join(rows) + "\n").encode("latin-1"))


def build_fake_ska(fake_ska: Path, work_dir: Path, ace_h5: Path | None) -> Path:
    """Build the fake SKA tree; return the dsn_summary.yaml path."""
    for query in IFOT_QUERIES:
        query_dir = fake_ska / "data" / "arc3" / "iFOT_events" / query
        query_dir.mkdir(parents=True)
        (query_dir / f"{doy_date(datetime.now(UTC))}.rdb").write_text("x\n")
    if ace_h5 is not None:
        (fake_ska / "data" / "arc3" / "ACE.h5").symlink_to(ace_h5.resolve())
    web_dir = fake_ska / "www" / "ASPECT" / "arc3"
    web_dir.mkdir(parents=True)
    for name in WEB_FILES:
        (web_dir / name).write_text("x\n")

    comm_dir = work_dir / "comm"
    comm_dir.mkdir()
    make_upcoming_comm_file(comm_dir)
    dsn_dir = fake_ska / "data" / "dsn_summary"
    exit_code = dsn_summary.main(
        ["--comm-dir", str(comm_dir), "--out-dir", str(dsn_dir), "--log-level", "ERROR"]
    )
    if exit_code != 0:
        raise RuntimeError(f"replan-central-dsn-summary exited {exit_code}")
    return dsn_dir / "dsn_summary.yaml"


def cut_inside_first_bot_time(yaml_text: str) -> str:
    """Cut YAML text inside the first bot_time value, as if read mid-write."""
    value_start = yaml_text.index("value: '", yaml_text.index("bot_time:"))
    return yaml_text[: value_start + len("value: '") + 4]


def set_age_hours(path: Path, hours: float) -> None:
    """Set a file's modification time to ``hours`` ago."""
    file_time = time.time() - hours * 3600
    os.utime(path, (file_time, file_time))


def check_jobwatch_checkout(jobwatch_dir: Path, hourly_watch_path: Path) -> None:
    """Exit unless hourly_watch came from ``jobwatch_dir`` and has the DSN checks.

    A ``--jobwatch-dir`` that does not exist is silently left out of the import
    path, so the installed jobwatch would be tested instead.
    """
    if not hourly_watch_path.resolve().is_relative_to(jobwatch_dir.resolve()):
        sys.exit(
            f"jobwatch was imported from {hourly_watch_path.parent}, not from "
            f"--jobwatch-dir {jobwatch_dir}: is that a sot/jobwatch checkout?"
        )
    if "class DsnUpcomingCommWatch" not in hourly_watch_path.read_text():
        sys.exit(
            f"{hourly_watch_path} has no DSN checks: check out the "
            "dsn-summary-checks branch of sot/jobwatch"
        )


def import_hourly_watch(jobwatch_dir: Path, sent_subjects: list[str]) -> ModuleType:
    """Import hourly_watch from ``jobwatch_dir``, with email captured, not sent.

    The subject of each email the report would send is appended to
    ``sent_subjects``.
    """
    if not (jobwatch_dir / "jobwatch" / "hourly_watch.py").exists():
        sys.exit(f"--jobwatch-dir {jobwatch_dir} is not a sot/jobwatch checkout")
    sys.path.insert(0, str(jobwatch_dir.resolve()))
    import jobwatch
    from jobwatch import hourly_watch

    check_jobwatch_checkout(jobwatch_dir, Path(hourly_watch.__file__))

    def capture_email(*_email_args: object, subject: str | None = None) -> None:
        sent_subjects.append(subject or "")

    jobwatch.sendmail = capture_email
    return hourly_watch


def make_run_dir(work_dir: Path) -> Path:
    """Make and return a new, empty folder for this run inside ``work_dir``.

    Nothing already in ``work_dir`` is touched, so a mistyped ``--work-dir`` can't
    delete data.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{Path(__file__).stem}-", dir=work_dir))


def run_scenarios(jobwatch_dir: Path, work_dir: Path, ace_h5: Path | None) -> bool:
    run_dir = make_run_dir(work_dir)
    print(f"Working in {run_dir}")
    fake_ska = run_dir / "ska"
    os.environ["SKA"] = str(fake_ska)  # Must be set before hourly_watch is imported
    yaml_path = build_fake_ska(fake_ska, run_dir, ace_h5)
    good_yaml = yaml_path.read_text()

    sent_subjects: list[str] = []
    hourly_watch = import_hourly_watch(jobwatch_dir, sent_subjects)

    def failing_checks() -> set[str]:
        """The failing checks listed in the captured email subject (none if no email)."""
        if not sent_subjects:
            return set()
        return set(sent_subjects[0].split(" errors: ", 1)[1].split(", "))

    results: list[bool] = []
    baseline: set[str] = set()
    crashed: set[str] = set()

    def run_scenario(name: str, expected_failure: str | None) -> None:
        sent_subjects.clear()
        rootdir = run_dir / "reports" / name.replace(" ", "_")
        sys.argv = [
            "skawatch_hourly",
            "--jobs=mta",
            "--email",
            "--rootdir",
            str(rootdir),
        ]
        try:
            hourly_watch.main()
        except Exception as error:  # Report a crash instead of stopping
            print(f"FAIL {name}: report crashed: {type(error).__name__}: {error}")
            traceback.print_exc()
            results.append(False)
            crashed.add(name)
            return
        new_failures = failing_checks() - baseline
        expected = {expected_failure} if expected_failure else set()
        passed = new_failures == expected
        results.append(passed)
        shown = ", ".join(sorted(new_failures)) or "none"
        if expected_failure is not None:
            print(f"{'PASS' if passed else 'FAIL'} {name}: new failing checks: {shown}")

    run_scenario("good", None)
    # The good scenario sets the baseline: it passes if no DSN or iFOT check fails.
    if "good" not in crashed:
        results[-1] = not failing_checks() & DSN_AND_IFOT_CHECKS
        print(f"{'PASS' if results[-1] else 'FAIL'} good: no DSN or iFOT check fails")
    baseline.update(failing_checks())
    print(
        f"     baseline failures of the fake tree: {', '.join(sorted(baseline)) or 'none'}"
    )

    yaml_path.write_text("--- #YAML:1.0\n[]\n")
    run_scenario("empty schedule", "next DSN comm in dsn_summary.yaml")

    yaml_path.write_text(cut_inside_first_bot_time(good_yaml))
    run_scenario("half-written YAML", "next DSN comm in dsn_summary.yaml")

    yaml_path.write_text(good_yaml)
    set_age_hours(yaml_path, 3)
    run_scenario("YAML 3 hours old", "dsn_summary.yaml")

    os.utime(yaml_path, None)
    for path in (fake_ska / "data" / "arc3" / "iFOT_events" / "eclipse").iterdir():
        path.unlink()
    run_scenario("empty eclipse iFOT folder", "eclipse")
    return all(results)


if __name__ == "__main__":
    args = get_parser().parse_args()
    sys.exit(0 if run_scenarios(args.jobwatch_dir, args.work_dir, args.ace_h5) else 1)
