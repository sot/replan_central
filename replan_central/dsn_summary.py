"""Summarize the near-term Chandra DSN comm schedule (``replan-central-dsn-summary``).

Python replacement for the Perl ``dsn_summary.pl``. It reads the most recent iFOT comm
events file written by ``replan-central-get-iFOT-events`` and writes the schedule in
four formats to each output directory:

=====================  ==================================================
``dsn_summary.dat``    Human-readable text table
``dsn_summary.yaml``   YAML (read by ``make_timeline.py``)
``dsn_summary.dmp``    Perl ``Data::Dumper`` (``$VAR1 = [...]``), for Perl
``dsn_summary.xml``    Perl ``Data::DumpXML`` layout
=====================  ==================================================

Other teams read these files, some by character position, so check them before
changing any output. Known readers: ``make_timeline.py`` (YAML; slices
``track_local`` and ``station``), acisops/acispy ``load_review.py``
(``dsn_summary.dat``, last 4 words), sot/sot-shift-report ``sot_shift.py``
(``dsn_summary.dat`` from the CXC web, fixed columns) and acisops/RT_Web_Pages
``acis-P3-fluence.pl`` (``DSN_summary.dat``, first 3 words).

Input
-----
Arc writes the comm passes to an RDB (tab-separated) file named for the iFOT query
time, e.g. ``$SKA/data/arc3/iFOT_events/comm/2024:177:12:30:00.000.rdb``. Line 1 has
the column names (``TStart (GMT)``, ``DSN_COMM.bot``, ...), line 2 the RDB column
types, and each further line one comm pass. Only the most recent file is used, and it
must be less than ``--max-age`` days old (judged by its name).

iFOT gives BOT and EOT as ``HHMM`` only. They are taken to be on the day the
scheduled support starts (``TStart (GMT)``), or on the next day if that would put
them before the support start.

Records
-------
Each comm pass becomes a record mapping each output field name to a
``{"label": ..., "value": ...}`` dict, with every value a string, e.g.::

    {
        "station": {"label": "Station", "value": "DSS-24"},
        "bot": {"label": "BOT", "value": "0300"},
        "track_local": {"label": "Track time (local)", "value": "2300-0000 EDT, Sat 22 Jun"},
        ...
    }

The YAML output loads with ``yaml.safe_load`` with every value a string. To read
older YAML files written by the Perl tool, use :func:`read_dsn_summary`.

Running
-------
It is the last ``exec 10`` step of the replan_central ``arc`` task
(``task_schedule.cfg``), every 10 minutes. All exec counters advance together, so
it always runs after ``replan-central-get-iFOT-events`` has written the comm file in
the same run, and being last, its failure skips no other step. An earlier step that
fails or times out (one 300 s timeout covers the whole run) skips it for that run.
After any failed step, immediate alert emails for the whole task are muted until
the 09:30 ``enable_alerts`` step; the daily log check still reports every error.

Exit status and bad rows
------------------------
- 0: written. ``WARNING no upcoming DSN comm in <file>`` is logged when no BOT is
  ahead (the files are still written).
- 1: one or more bad comm rows. Each is skipped and logged as ``ERROR skipped comm
  pass at <file> line <n>`` with the iFOT DSN_COMM event (TStart, station), the
  reason and the raw row; the rest is written. A row is bad if TStart (GMT) is not
  a valid date, BOT or EOT is not an ``HHMM`` time, or it has a different number of
  fields than the header has columns.
- 1, nothing written (existing files kept): every row bad, no comm file or one
  older than ``--max-age``, no header or RDB type line, or no TStart (GMT), BOT or
  EOT column. Also 1 if an output can't be written.
- 2: bad options.

Log lines go to standard error, which task_schedule copies into ``arc.log``.

Monitoring
----------
The hourly job watch (sot/jobwatch, ``--jobs=mta``) alerts if ``dsn_summary.yaml``
is over an hour old or has no pass with BOT in the future. The daily job watch
checks ``dsn_summary.dat`` in both output folders and the errors in ``arc.log``.

Differences from the Perl
-------------------------
- ``.dat``, ``.dmp`` and ``.xml`` match the Perl output byte for byte. The YAML has
  the same layout and values but quotes values a YAML reader would not read as
  text: Perl wrote BOT ``0035`` bare, which ``yaml.safe_load`` reads as the octal
  number 29; this writes ``'0035'``.
- On BOT/EOT rollover to the next day the Perl added 86402 s; this adds 86400 s.
- Bad rows are skipped and reported (the Perl wrote a bad BOT/EOT as ``0000`` with
  no alert), and if every row is bad the existing files are kept.
- An empty schedule loads as ``[]``, not None.
- Input is ``$SKA/data/arc3/iFOT_events/comm`` (the Perl read ``data/arc``); local
  time is fixed as US Eastern; ``--allow-stale`` replaces ``-test``; it runs in the
  ``arc`` task every 10 minutes instead of as its own hourly task.

Cutover from the Perl task
--------------------------
1. Check that flight Ska3 has Python 3.12 or later, that ``$SKA/data/dsn_summary``
   is the folder the CXC web copy is published from, and that the ``arc`` account
   can write the existing ``/data/mta4/proj/rac/ops/ephem/dsn_summary.*`` files.
2. Install this replan_central and restart the ``arc`` task schedule, and at the
   same time stop the Perl ``dsn_summary`` task (both write the same files).
3. Deploy the sot/jobwatch hourly DSN checks with it; that change also drops the
   daily check on the Perl task's log, which stops updating.
4. Check that the hourly job watch passes and the readers' copies still update.

To roll back, restart the Perl task and remove the ``exec 10 :
replan-central-dsn-summary`` line from ``task_schedule.cfg``.

Examples
--------
Typical use, as in ``task_schedule.cfg``::

    replan-central-dsn-summary --comm-dir $SKA/data/arc3/iFOT_events/comm \\
        --out-dir $SKA/data/dsn_summary --out-dir /data/mta4/proj/rac/ops/ephem
"""

import argparse
import base64
import calendar
import logging
import os
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

import yaml

logger = logging.getLogger("replan_central.dsn_summary")

UTC = timezone.utc
SECONDS_PER_DAY = 86400

DEFAULT_DSN_TYPE = "DSN_COMM"
# Time zone of the 'Track time (local)' field: US Eastern, the zone of the HEAD
# servers the Perl ran on and of the readers (make_timeline shows EST/EDT).
LOCAL_TIMEZONE = "America/New_York"

OUTPUT_FILE_STEM = "dsn_summary"
OUTPUT_ENCODING = "latin-1"

# Arc names the comm files by query time: YYYY:DOY:HH:MM:SS.sss.rdb
COMM_FILE_GLOB = "????:???:??:??:??*.rdb"
COMM_FILE_DATE_PATTERN = re.compile(r"^(\d{4}:\d{3}:\d{2}:\d{2}:\d{2})")

# An RDB column type, such as 13S or 4N (width, then type, then optional alignment)
RDB_COLUMN_TYPE_PATTERN = re.compile(r"\d*[A-Za-z][<>]?")

# A TStart (GMT) value: YYYY:DOY:HH:MM[:SS[.sss]]
DOY_DATE_PATTERN = re.compile(r"^\d{4}:\d{3}:\d{2}:\d{2}(:\d{2}(\.\d*)?)?$")

# The comm files are Latin-1: the LGA field is typically a lone non-breaking space.
COMM_FILE_ENCODING = "latin-1"

# Only ASCII whitespace is stripped from field values, as in the Perl code, so the
# LGA non-breaking space survives into the outputs that keep it.
ASCII_WHITESPACE = " \t\n\r\f\v"

DsnRecord = dict[str, dict[str, str]]

# Values the Perl Data::Dumper and Data::DumpXML formats are written from
type PerlValue = str | list[PerlValue] | dict[str, PerlValue]
type XmlValue = str | dict[str, XmlValue]


class NoUsablePassesError(ValueError):
    """The comm file has pass rows, but every one of them was skipped as bad."""


class StaleCommFileError(ValueError):
    """The most recent comm events file is older than the allowed maximum age."""


class CommRow(NamedTuple):
    """One comm pass line of an iFOT comm events file.

    ``line_number`` counts every line of the file from 1, so ``sed -n <n>p <file>``
    shows the line. ``problem`` says why the line can't be used, if it can't be
    (e.g. it has more fields than the header has columns).
    """

    line_number: int
    text: str
    values: dict[str, str]
    problem: str | None = None


class SkippedRow(NamedTuple):
    """A comm pass row left out of the summary, and why."""

    comm_row: CommRow
    reason: str


class OutputField(NamedTuple):
    """Definition of one field of a DSN summary record.

    ``table_format`` is the printf-style format for the field's column in the text
    table (``dsn_summary.dat``). Fields without one (None) are left out of the table
    but kept in the other output formats.
    """

    name: str
    label: str
    table_format: str | None = None


# The record fields, in the order of dsn_summary.pl. Those with a table_format are
# the columns of the text table, in this order.
OUTPUT_FIELDS = (
    OutputField("sched_support_time", "Support (GMT)", "%-15s"),
    OutputField("bot", "BOT", "%-4s"),
    OutputField("eot", "EOT", "%-4s"),
    OutputField("activity", "Activity"),
    OutputField("soe", "SOE"),
    OutputField("station", "Station", "%-9s"),
    OutputField("site", "Site", "%-9s"),
    OutputField("lga", "LGA"),
    OutputField("track_local", "Track time (local)", " %-25s"),
    OutputField("bot_year_day", "BOT year", " %-13s"),
    OutputField("eot_year_day", "EOT year", " %-13s"),
    OutputField("bot_date", "BOT date"),
    OutputField("eot_date", "EOT date"),
    OutputField("bot_time", "BOT time"),
    OutputField("eot_time", "EOT time"),
)


# ---------------------------------------------------------------------------------
# Reading the iFOT comm events files
# ---------------------------------------------------------------------------------


def doy_date_to_unix_time(date: str) -> float:
    """Convert a UTC ``YYYY:DOY:HH:MM[:SS[.sss]]`` date to unix time.

    Examples
    --------
    >>> doy_date_to_unix_time("2024:174:19:50:00.000")
    1719085800.0
    """
    date_parts = date.split(":")
    if not 4 <= len(date_parts) <= 5:
        raise ValueError(f"cannot parse date {date!r}, expected YYYY:DOY:HH:MM[:SS]")
    year, day_of_year, hour, minute = (int(part) for part in date_parts[:4])
    seconds = float(date_parts[4]) if len(date_parts) == 5 else 0.0
    days_in_year = 366 if calendar.isleap(year) else 365
    if not (
        1 <= day_of_year <= days_in_year
        and 0 <= hour < 24
        and 0 <= minute < 60
        and 0 <= seconds < 61  # Allows a leap second
    ):
        raise ValueError(f"date {date!r} has a day or time out of range")
    start_of_year = datetime(year, 1, 1, tzinfo=UTC)
    start_of_day = start_of_year + timedelta(days=day_of_year - 1)
    return start_of_day.timestamp() + hour * 3600 + minute * 60 + seconds


def find_latest_comm_file(comm_dir: Path) -> Path:
    """Return the most recent iFOT comm events file in ``comm_dir``.

    The most recent file is the last one when sorting by name, since the names are
    ``YYYY:DOY:HH:MM:SS`` dates.

    Raises
    ------
    FileNotFoundError
        If ``comm_dir`` holds no comm events files.
    """
    comm_files = sorted(Path(comm_dir).glob(COMM_FILE_GLOB))
    if not comm_files:
        raise FileNotFoundError(
            f"no iFOT comm events files matching {COMM_FILE_GLOB} in {comm_dir}"
        )
    return comm_files[-1]


def comm_file_unix_time(comm_file: Path) -> float:
    """Return the query time encoded in a comm events file name, as unix time.

    Examples
    --------
    >>> comm_file_unix_time(Path("2024:174:19:50:00.000.rdb"))
    1719085800.0
    """
    match = COMM_FILE_DATE_PATTERN.match(Path(comm_file).name)
    if match is None:
        raise ValueError(
            f"comm file name {comm_file} does not start with YYYY:DOY:HH:MM:SS"
        )
    return doy_date_to_unix_time(match.group(1))


def check_comm_file_age(
    comm_file: Path, current_unix_time: float, max_age_days: float
) -> None:
    """Check that ``comm_file`` is less than ``max_age_days`` old.

    This guards against summarizing an out-of-date schedule if arc stops updating
    the comm files. The age comes from the file name, not the file modification time.

    Raises
    ------
    StaleCommFileError
        If the file is too old.
    """
    age_seconds = current_unix_time - comm_file_unix_time(comm_file)
    if age_seconds >= max_age_days * SECONDS_PER_DAY:
        raise StaleCommFileError(
            f"most recent comm iFOT file {comm_file} is too old "
            f"({age_seconds / SECONDS_PER_DAY:.2f} days, maximum {max_age_days} days)"
        )


def read_comm_rows(
    comm_file: Path, required_columns: tuple[str, ...] = ()
) -> list[CommRow]:
    """Read the comm pass rows of an iFOT comm events RDB file.

    Each row maps column name to value, with leading and trailing ASCII whitespace
    removed; all values are kept as strings. Lines starting with ``#`` and blank lines
    are skipped. A row with more fields than the header has columns is returned with
    its ``problem`` set rather than stopping the read.

    Lines are split on newlines only (``\\r`` is removed), as the Perl code did:
    ``str.splitlines`` would also split on Latin-1 control characters such as
    ``\\x85`` inside a value.

    Raises
    ------
    ValueError
        If the file has no header and type lines, its second line is not RDB column
        types, or it lacks any of ``required_columns``.

    Examples
    --------
    >>> comm_dir = Path(os.environ["SKA"], "data", "arc3", "iFOT_events", "comm")
    >>> comm_file = comm_dir / "2024:177:12:30:00.000.rdb"
    >>> rows = read_comm_rows(comm_file)  # doctest: +SKIP
    >>> rows[0].line_number, rows[0].values["DSN_COMM.station"]  # doctest: +SKIP
    (3, 'DSS-56')
    """
    text = Path(comm_file).read_bytes().decode(COMM_FILE_ENCODING)
    content_lines = [
        (line_number, line.rstrip("\r"))
        for line_number, line in enumerate(text.split("\n"), start=1)
        if line.strip(ASCII_WHITESPACE) and not line.startswith("#")
    ]
    if len(content_lines) < 2:
        raise ValueError(f"comm file {comm_file} has no RDB header and type lines")

    # The first line has the column names, the second the RDB column types.
    column_names = [
        name.strip(ASCII_WHITESPACE) for name in content_lines[0][1].split("\t")
    ]
    type_line_number, type_line = content_lines[1]
    if not all(
        RDB_COLUMN_TYPE_PATTERN.fullmatch(field.strip(ASCII_WHITESPACE))
        for field in type_line.split("\t")
    ):
        raise ValueError(
            f"comm file {comm_file} line {type_line_number} is not an RDB column "
            f"type line: {escape_non_printable(type_line)}"
        )
    missing_columns = [name for name in required_columns if name not in column_names]
    if missing_columns:
        missing = ", ".join(repr(name) for name in missing_columns)
        raise ValueError(f"comm file {comm_file} has no {missing} column")

    rows = []
    for line_number, line in content_lines[2:]:
        fields = [field.strip(ASCII_WHITESPACE) for field in line.split("\t")]
        problem = None
        if len(fields) != len(column_names):
            problem = (
                f"has {len(fields)} fields but the header has "
                f"{len(column_names)} columns"
            )
        # Fit the fields to the columns so the skipped-row report can name them
        fields = fields[: len(column_names)]
        fields += [""] * (len(column_names) - len(fields))
        values = dict(zip(column_names, fields, strict=True))
        rows.append(CommRow(line_number, line, values, problem))

    logger.debug("Read %d comm pass rows from %s", len(rows), comm_file)
    return rows


# ---------------------------------------------------------------------------------
# Making DSN summary records
# ---------------------------------------------------------------------------------


def format_year_day(unix_time: float) -> str:
    """Format a unix time as UTC year and fractional day of year.

    Examples
    --------
    >>> format_year_day(1719085800.0)
    '2024 174.826'
    """
    utc_datetime = datetime.fromtimestamp(unix_time, tz=UTC)
    hours = utc_datetime.hour + utc_datetime.minute / 60 + utc_datetime.second / 3600
    day_of_year = utc_datetime.timetuple().tm_yday + hours / 24
    return f"{utc_datetime.year:4d} {day_of_year:7.3f}"


def format_doy_date(unix_time: float) -> str:
    """Format a unix time as a UTC ``YYYY:DOY:HH:MM:SS.sss`` date.

    Examples
    --------
    >>> format_doy_date(1719085800.0)
    '2024:174:19:50:00.000'
    """
    utc_datetime = datetime.fromtimestamp(unix_time, tz=UTC)
    milliseconds = utc_datetime.microsecond // 1000
    return f"{utc_datetime:%Y:%j:%H:%M:%S}.{milliseconds:03d}"


def format_track_local(bot_unix_time: float, eot_unix_time: float) -> str:
    """Format the track BOT/EOT in US Eastern time, e.g. ``1550-1650 EDT, Sat 22 Jun``.

    ``make_timeline.py`` slices this string at fixed character positions, so the day
    of month is space-padded to two characters.

    Examples
    --------
    >>> format_track_local(1719085800.0, 1719089400.0)
    '1550-1650 EDT, Sat 22 Jun'
    """
    zone = ZoneInfo(LOCAL_TIMEZONE)
    bot_local = datetime.fromtimestamp(bot_unix_time, tz=zone)
    eot_local = datetime.fromtimestamp(eot_unix_time, tz=zone)
    return (
        f"{bot_local:%H%M}-{eot_local:%H%M} "
        f"{bot_local:%Z}, {bot_local:%a} {bot_local.day:2d} {bot_local:%b}"
    )


def format_perl_number(number: float) -> str:
    """Format a number the way Perl stringifies it (15 significant digits).

    Examples
    --------
    >>> format_perl_number(1719085800.0)
    '1719085800'
    """
    return format(number, ".15g")


def track_unix_time(hhmm: str, support_start_date: str) -> float:
    """Return the unix time of a BOT or EOT given as ``HHMM``.

    The time is taken to be on the day of the scheduled support start, or on the
    next day if that would put it before the support start.

    Examples
    --------
    >>> track_unix_time("0035", "2026:363:23:50:00.000")  # next day, 2026:364
    1798590900.0
    """
    if not hhmm.isdigit() or len(hhmm) > 4:
        raise ValueError(f"BOT/EOT {hhmm!r} is not an HHMM time")
    hhmm = hhmm.zfill(4)
    if int(hhmm[:2]) > 23 or int(hhmm[2:]) > 59:
        raise ValueError(f"BOT/EOT {hhmm!r} is not an HHMM time")
    support_start_unix_time = doy_date_to_unix_time(support_start_date)
    year_doy = support_start_date[:8]
    unix_time = doy_date_to_unix_time(f"{year_doy}:{hhmm[:2]}:{hhmm[2:]}:00")
    if unix_time < support_start_unix_time:
        unix_time += SECONDS_PER_DAY
    return unix_time


def make_pass_record(
    row: dict[str, str],
    dsn_type: str = DEFAULT_DSN_TYPE,
) -> DsnRecord:
    """Make a DSN summary record for one comm pass row from an iFOT comm file.

    Parameters
    ----------
    row : dict[str, str]
        One row from :func:`read_comm_rows`.
    dsn_type : str
        iFOT table the columns come from, i.e. the column name prefix: ``DSN_COMM``
        or ``PASSPLAN``.

    Returns
    -------
    dict[str, dict[str, str]]
        Record mapping each field in :data:`OUTPUT_FIELDS` to its label and value.

    Raises
    ------
    ValueError
        If ``TStart (GMT)`` is not a ``YYYY:DOY:HH:MM[:SS]`` date, or BOT or EOT
        is not an ``HHMM`` time. The message names the field and its value.

    Examples
    --------
    >>> row = {
    ...     "TStart (GMT)": "2024:175:02:00:00.000",
    ...     "DSN_COMM.bot": "0300",
    ...     "DSN_COMM.eot": "0400",
    ...     "DSN_COMM.station": "DSS-24",
    ... }
    >>> record = make_pass_record(row)
    >>> record["track_local"]
    {'label': 'Track time (local)', 'value': '2300-0000 EDT, Sat 22 Jun'}
    """

    def column(field_name: str) -> str:
        return row.get(f"{dsn_type}.{field_name}", "")

    support_start_date = row.get("TStart (GMT)", "")
    try:
        if not DOY_DATE_PATTERN.match(support_start_date):
            raise ValueError("bad format")
        doy_date_to_unix_time(support_start_date)  # Checks day and time ranges
    except ValueError:
        raise ValueError(
            f"TStart (GMT) {support_start_date!r} is not a YYYY:DOY:HH:MM:SS date"
        ) from None
    computed_values = {}
    track_unix_times = {}
    for track in ("bot", "eot"):
        try:
            unix_time = track_unix_time(column(track), support_start_date)
        except ValueError:
            raise ValueError(
                f"{track.upper()} {column(track)!r} is not an HHMM time"
            ) from None
        track_unix_times[track] = unix_time
        computed_values[track] = column(track).zfill(4)
        computed_values[f"{track}_year_day"] = format_year_day(unix_time)
        computed_values[f"{track}_date"] = format_doy_date(unix_time)
        computed_values[f"{track}_time"] = format_perl_number(unix_time)
    computed_values["track_local"] = format_track_local(
        track_unix_times["bot"], track_unix_times["eot"]
    )

    return {
        output_field.name: {
            "label": output_field.label,
            "value": computed_values.get(output_field.name, column(output_field.name)),
        }
        for output_field in OUTPUT_FIELDS
    }


def make_pass_records(
    comm_rows: list[CommRow],
    dsn_type: str = DEFAULT_DSN_TYPE,
) -> tuple[list[DsnRecord], list[SkippedRow]]:
    """Make DSN summary records from comm pass rows, skipping rows that are bad.

    Returns the records for the good rows, and the skipped rows with the reason.

    Examples
    --------
    >>> def make_row(line_number, bot):
    ...     values = {
    ...         "TStart (GMT)": "2024:175:02:00:00.000",
    ...         "DSN_COMM.bot": bot,
    ...         "DSN_COMM.eot": "0400",
    ...     }
    ...     return CommRow(line_number, "", values)
    >>> records, skipped_rows = make_pass_records([make_row(3, "0300"), make_row(4, "XX00")])
    >>> len(records), skipped_rows[0].comm_row.line_number, skipped_rows[0].reason
    (1, 4, "BOT 'XX00' is not an HHMM time")
    """
    records = []
    skipped_rows = []
    for comm_row in comm_rows:
        if comm_row.problem is not None:
            skipped_rows.append(SkippedRow(comm_row, comm_row.problem))
            continue
        try:
            records.append(make_pass_record(comm_row.values, dsn_type=dsn_type))
        except ValueError as error:
            skipped_rows.append(SkippedRow(comm_row, str(error)))
    return records, skipped_rows


def escape_non_printable(text: str) -> str:
    """Show non-printing and non-ASCII characters (other than tab) as ``\\xNN``.

    Examples
    --------
    >>> print(escape_non_printable("LGA \\xa0"))
    LGA \\xa0
    """
    return "".join(
        character
        if character == "\t" or (character.isascii() and character.isprintable())
        else f"\\x{ord(character):02x}"
        for character in text
    )


def format_skipped_row(comm_file: Path, skipped_row: SkippedRow, dsn_type: str) -> str:
    """Format the log message for a skipped comm pass row.

    It gives where the row is in the comm file, what identifies the event in iFOT,
    why it was skipped, and the raw row with non-printing characters escaped.

    Examples
    --------
    >>> values = {"TStart (GMT)": "2026:356:02:35", "DSN_COMM.station": "DSS-36"}
    >>> comm_row = CommRow(7, "DSN Comm Time 2026:356:02:35 XX20", values)
    >>> skipped_row = SkippedRow(comm_row, "BOT 'XX20' is not an HHMM time")
    >>> print(format_skipped_row(Path("comm.rdb"), skipped_row, "DSN_COMM"))
    skipped comm pass at comm.rdb line 7
      (iFOT DSN_COMM event TStart 2026:356:02:35, station DSS-36): BOT 'XX20' is not an HHMM time
      row: DSN Comm Time 2026:356:02:35 XX20
    """
    comm_row = skipped_row.comm_row
    tstart = comm_row.values.get("TStart (GMT)") or "?"
    station = comm_row.values.get(f"{dsn_type}.station") or "?"
    return (
        f"skipped comm pass at {comm_file} line {comm_row.line_number}\n"
        f"  (iFOT {dsn_type} event TStart {tstart}, station {station}): "
        f"{skipped_row.reason}\n"
        f"  row: {escape_non_printable(comm_row.text)}"
    )


# ---------------------------------------------------------------------------------
# Output formats
# ---------------------------------------------------------------------------------


def column_width(table_format: str) -> int:
    """Return the width of a text-table column from its printf-style format.

    Examples
    --------
    >>> column_width(" %-25s")
    25
    """
    return len(table_format.strip() % "")


def format_text_table(records: list[DsnRecord]) -> str:
    """Format records as the human-readable text table of ``dsn_summary.dat``.

    The table has a header line of labels, a line of dashes, then one line per comm
    pass. Every column is followed by a space, as in the Perl output.

    Examples
    --------
    >>> row = {
    ...     "TStart (GMT)": "2024:175:02:00:00.000",
    ...     "DSN_COMM.sched_support_time": "175/0200-0415",
    ...     "DSN_COMM.bot": "0300",
    ...     "DSN_COMM.eot": "0400",
    ...     "DSN_COMM.station": "DSS-24",
    ... }
    >>> lines = format_text_table([make_pass_record(row)]).splitlines()
    >>> len(lines)
    3
    >>> lines[2][:32]
    '175/0200-0415   0300 0400 DSS-24'
    """
    table_fields = [
        output_field
        for output_field in OUTPUT_FIELDS
        if output_field.table_format is not None
    ]

    def format_line(values: list[str]) -> str:
        cells = [
            (output_field.table_format % value) + " "
            for output_field, value in zip(table_fields, values, strict=True)
        ]
        return "".join(cells) + "\n"

    label_line = format_line([output_field.label for output_field in table_fields])
    dash_line = format_line(
        ["-" * column_width(output_field.table_format) for output_field in table_fields]
    )
    record_lines = [
        format_line(
            [record[output_field.name]["value"] for output_field in table_fields]
        )
        for record in records
    ]
    return label_line + dash_line + "".join(record_lines)


# First line of the YAML output, kept from the Perl YAML module's output.
YAML_HEADER = "--- #YAML:1.0\n"


def remove_non_ascii(value: str) -> str:
    """Remove non-ASCII characters.

    Examples
    --------
    >>> remove_non_ascii("\\xa0")
    ''
    """
    return value.encode("ascii", errors="ignore").decode("ascii")


def format_yaml(records: list[DsnRecord]) -> str:
    """Format records as YAML, with the layout the Perl YAML module wrote.

    Keys are sorted. Values that a YAML reader would otherwise take as something
    other than a string (``0035``, ``1915``, ``yes``, ...) are quoted, so
    ``yaml.safe_load`` gives back exactly these strings. Non-ASCII characters are
    removed (typically the non-breaking space in the LGA field, which becomes
    ``''``), as the Perl code did. With no records the output loads as ``[]``.

    Examples
    --------
    >>> print(format_yaml([{"bot": {"label": "BOT", "value": "0035"}}]), end="")
    --- #YAML:1.0
    - bot:
        label: BOT
        value: '0035'
    """
    ascii_records = [
        {
            field_name: {key: remove_non_ascii(value) for key, value in field.items()}
            for field_name, field in record.items()
        }
        for record in records
    ]
    body = yaml.safe_dump(
        ascii_records, sort_keys=True, default_flow_style=False, width=float("inf")
    )
    return YAML_HEADER + body


def format_perl_string(value: str) -> str:
    """Quote a string as a Perl single-quoted literal.

    Examples
    --------
    >>> print(format_perl_string("it's"))
    'it\\'s'
    """
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def format_perl_value(value: PerlValue, column: int) -> str:
    """Format a value as Perl ``Data::Dumper`` does with its default ``Indent = 2``.

    ``column`` is the column at which the value starts. Nested items are indented
    two spaces past their opening bracket, which in turn sits right after
    ``'key' => ``. Hash keys are sorted.
    """
    if isinstance(value, str):
        return format_perl_string(value)

    if isinstance(value, list):
        open_bracket, close_bracket = "[", "]"
        items = [("", item) for item in value]
    else:
        open_bracket, close_bracket = "{", "}"
        items = [
            (format_perl_string(key) + " => ", value[key]) for key in sorted(value)
        ]
    if not items:
        return open_bracket + close_bracket

    item_column = column + 2
    item_lines = [
        " " * item_column
        + key_text
        + format_perl_value(item, item_column + len(key_text))
        for key_text, item in items
    ]
    return (
        f"{open_bracket}\n"
        + ",\n".join(item_lines)
        + "\n"
        + " " * column
        + close_bracket
    )


def format_perl_dump(records: list[DsnRecord]) -> str:
    """Format records as Perl ``Data::Dumper`` output (``dsn_summary.dmp``).

    Perl code can read the file with ``my $VAR1; eval $file_contents;``.

    Examples
    --------
    >>> print(format_perl_dump([{"bot": {"label": "BOT", "value": "0300"}}]), end="")
    $VAR1 = [
              {
                'bot' => {
                           'label' => 'BOT',
                           'value' => '0300'
                         }
              }
            ];
    """
    prefix = "$VAR1 = "
    return prefix + format_perl_value(records, len(prefix)) + ";\n"


XML_HEADER = (
    '<?xml version="1.0" encoding="US-ASCII"?>\n'
    '<!DOCTYPE data SYSTEM "http://www.cpan.org/modules/by-authors/Gisle_Aas/'
    'Data-DumpXML-1.04.dtd">\n'
    '<data xmlns="http://www.cpan.org/modules/by-authors/Gisle_Aas/'
    'Data-DumpXML-1.05.xsd">\n'
)

# Strings with these characters are base64 encoded, as Data::DumpXML does.
XML_BASE64_PATTERN = re.compile(r"[^\t\n\r\x20-\x7e]")


def format_xml_string(value: str) -> str:
    """Format a string as a Data::DumpXML ``<str>`` element.

    Examples
    --------
    >>> format_xml_string("A & B")
    '<str>A &amp; B</str>'
    >>> format_xml_string("\\xa0")
    '<str encoding="base64">oA==</str>'
    """
    if XML_BASE64_PATTERN.search(value):
        encoded = base64.b64encode(value.encode(OUTPUT_ENCODING)).decode("ascii")
        return f'<str encoding="base64">{encoded}</str>'
    escaped = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"<str>{escaped}</str>"


def format_xml_lines(value: XmlValue, depth: int) -> list[str]:
    """Format a value as indented Data::DumpXML lines (one space per depth level)."""
    if isinstance(value, str):
        return [" " * depth + format_xml_string(value)]
    lines = [" " * depth + "<ref>", " " * (depth + 1) + "<hash>"]
    for key in sorted(value):
        lines.append(" " * (depth + 2) + f"<key>{key}</key>")
        lines.extend(format_xml_lines(value[key], depth + 3))
    lines += [" " * (depth + 1) + "</hash>", " " * depth + "</ref>"]
    return lines


def format_xml(records: list[DsnRecord]) -> str:
    """Format records as XML in the layout of Perl ``Data::DumpXML``.

    Examples
    --------
    >>> xml_text = format_xml([{"bot": {"label": "BOT", "value": "0300"}}])
    >>> print("\\n".join(xml_text.splitlines()[3:]))
     <ref>
      <hash>
       <key>bot</key>
        <ref>
         <hash>
          <key>label</key>
           <str>BOT</str>
          <key>value</key>
           <str>0300</str>
         </hash>
        </ref>
      </hash>
     </ref>
    </data>
    """
    record_lines = [
        line for record in records for line in format_xml_lines(record, depth=1)
    ]
    return XML_HEADER + "".join(line + "\n" for line in record_lines) + "</data>\n"


# Output file extension -> formatter. Files are named dsn_summary.<extension>.
OUTPUT_FORMATTERS: dict[str, Callable[[list[DsnRecord]], str]] = {
    "dat": format_text_table,
    "yaml": format_yaml,
    "dmp": format_perl_dump,
    "xml": format_xml,
}


def read_dsn_summary(path: str | Path) -> list[DsnRecord]:
    """Read a ``dsn_summary.yaml`` file, keeping every value as a string.

    Files written by this module load correctly with ``yaml.safe_load`` too. This
    function also handles older files written by the Perl tool, which left values
    such as BOT ``0035`` unquoted (``yaml.safe_load`` reads that as the octal 29).

    Examples
    --------
    >>> yaml_path = "/proj/sot/ska/data/dsn_summary/dsn_summary.yaml"
    >>> records = read_dsn_summary(yaml_path)  # doctest: +SKIP
    >>> records[0]["station"]["value"]  # doctest: +SKIP
    'DSS-23'
    """
    text = Path(path).read_text(encoding="ascii")
    return yaml.load(text, Loader=yaml.BaseLoader) or []


# ---------------------------------------------------------------------------------
# Writing the summary and the command line tool
# ---------------------------------------------------------------------------------


def write_text_in_place(path: Path, text: str) -> None:
    """Write ``text`` to ``path``, overwriting an existing file in place.

    This is what the Perl dsn_summary.pl did. An existing file keeps its identity
    (inode, owner, group, permissions), so other teams' copy jobs and any links to
    it behave as before, and only write permission on the file is needed. A reader
    that opens the file while it is being written can see it incomplete.
    """
    path.write_bytes(text.encode(OUTPUT_ENCODING))


def write_summary_files(records: list[DsnRecord], out_dirs: list[Path]) -> list[Path]:
    """Write every output format of the DSN summary to each of ``out_dirs``.

    Returns the paths written.

    Examples
    --------
    >>> out_dirs = [Path("/tmp/dsn_summary_a"), Path("/tmp/dsn_summary_b")]
    >>> written_paths = write_summary_files(records, out_dirs)  # doctest: +SKIP
    >>> [path.name for path in written_paths[:4]]  # doctest: +SKIP
    ['dsn_summary.dat', 'dsn_summary.yaml', 'dsn_summary.dmp', 'dsn_summary.xml']
    """
    file_texts = {
        f"{OUTPUT_FILE_STEM}.{extension}": formatter(records)
        for extension, formatter in OUTPUT_FORMATTERS.items()
    }
    written_paths = []
    for out_dir in out_dirs:
        out_dir.mkdir(parents=True, exist_ok=True)
        for file_name, text in file_texts.items():
            out_path = out_dir / file_name
            write_text_in_place(out_path, text)
            written_paths.append(out_path)
    return written_paths


def has_upcoming_comm(records: list[DsnRecord], current_unix_time: float) -> bool:
    """Return True if any comm pass has its BOT after ``current_unix_time``.

    Examples
    --------
    >>> records = [{"bot_time": {"label": "BOT time", "value": "1797794100"}}]
    >>> has_upcoming_comm(records, 1797794000.0)
    True
    >>> has_upcoming_comm(records, 1797794100.0)
    False
    """
    return any(
        float(record["bot_time"]["value"]) > current_unix_time for record in records
    )


def make_dsn_summary(
    comm_dir: Path,
    out_dirs: list[Path],
    current_unix_time: float,
    *,
    max_age_days: float = 1.0,
    allow_stale: bool = False,
    dsn_type: str = DEFAULT_DSN_TYPE,
) -> list[SkippedRow]:
    """Make the DSN summary from the latest comm events file and write the outputs.

    Bad comm pass rows are skipped, each logged as an error, and the summary is
    written from the remaining rows. Returns the rows skipped (empty if none).

    Raises
    ------
    FileNotFoundError
        If ``comm_dir`` has no comm events files.
    StaleCommFileError
        If the latest comm events file is too old and ``allow_stale`` is false.
    NoUsablePassesError
        If the comm events file has pass rows but every one is bad. Nothing is
        written, so the existing files are kept.
    ValueError
        If the comm events file has no header or type line, or lacks the TStart (GMT),
        BOT or EOT column.

    Examples
    --------
    >>> skipped_rows = make_dsn_summary(  # doctest: +SKIP
    ...     comm_dir=Path("/proj/sot/ska3/flight/data/arc3/iFOT_events/comm"),
    ...     out_dirs=[Path("/tmp/dsn_summary")],
    ...     current_unix_time=time.time(),
    ... )
    >>> len(skipped_rows)  # doctest: +SKIP
    0
    """
    comm_file = find_latest_comm_file(comm_dir)
    logger.info("Reading %s", comm_file)
    try:
        check_comm_file_age(comm_file, current_unix_time, max_age_days)
    except StaleCommFileError as stale_error:
        if not allow_stale:
            raise
        logger.warning("%s (continuing because of --allow-stale)", stale_error)

    required_columns = ("TStart (GMT)", f"{dsn_type}.bot", f"{dsn_type}.eot")
    comm_rows = read_comm_rows(comm_file, required_columns=required_columns)
    records, skipped_rows = make_pass_records(comm_rows, dsn_type=dsn_type)
    for skipped_row in skipped_rows:
        logger.error("%s", format_skipped_row(comm_file, skipped_row, dsn_type))
    if comm_rows and not records:
        raise NoUsablePassesError(
            f"no usable comm passes in {comm_file}: all {len(comm_rows)} rows were "
            "skipped, so the existing DSN summary files are kept"
        )
    write_summary_files(records, out_dirs)
    logger.info(
        "Wrote %d comm passes to %s",
        len(records),
        ", ".join(str(out_dir) for out_dir in out_dirs),
    )
    if not has_upcoming_comm(records, current_unix_time):
        # Valid data (the files are still written), but worth noting: there should
        # always be passes ahead. The hourly job watch alerts on this condition
        # (sot/jobwatch DSN checks, merged at cutover).
        logger.warning("no upcoming DSN comm in %s", comm_file)
    return skipped_rows


def split_out_dirs(out_dir_args: list[str]) -> list[Path]:
    """Split ``--out-dir`` values, each of which may hold ':'-separated directories.

    Examples
    --------
    >>> split_out_dirs(["/a:/b", "/c"])
    [PosixPath('/a'), PosixPath('/b'), PosixPath('/c')]
    """
    return [
        Path(out_dir) for arg in out_dir_args for out_dir in arg.split(":") if out_dir
    ]


def date_to_unix_time(date: str) -> float:
    """Convert a date in any CxoTime format to unix time.

    Examples
    --------
    >>> date_to_unix_time("2024:174:19:50:00.000")
    1719085800.0
    """
    from cxotime import CxoTime

    return float(CxoTime(date).unix)


def get_parser() -> argparse.ArgumentParser:
    """Return the argument parser for ``replan-central-dsn-summary``."""
    parser = argparse.ArgumentParser(
        prog="replan-central-dsn-summary",
        description=(
            "Summarize the near-term Chandra DSN comm schedule from the most recent "
            "arc iFOT comm events file. Writes dsn_summary.dat (text table), .yaml, "
            ".dmp (Perl Data::Dumper) and .xml (Perl Data::DumpXML) to each output "
            "directory."
        ),
    )
    parser.add_argument(
        "--comm-dir",
        type=Path,
        help=(
            "Directory of arc iFOT comm events files named YYYY:DOY:HH:MM:SS.sss.rdb "
            "(default: $SKA/data/arc3/iFOT_events/comm)"
        ),
    )
    parser.add_argument(
        "--out-dir",
        action="append",
        help=(
            "Output directory, created if needed. Give the option more than once, or "
            "separate directories with ':', to write to several "
            "(default: $SKA/data/dsn_summary)"
        ),
    )
    parser.add_argument(
        "--max-age",
        type=float,
        default=1.0,
        help=(
            "Maximum age (days) of the most recent comm events file, judged by its "
            "name. Guards against using an out-of-date schedule (default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--allow-stale",
        action="store_true",
        help="Log a warning instead of failing when the comm events file is too old",
    )
    parser.add_argument(
        "--date",
        help="Current date for the file age check, any CxoTime format (default: now)",
    )
    parser.add_argument(
        "--dsn-type",
        default=DEFAULT_DSN_TYPE,
        help=(
            "iFOT table of the comm events columns: DSN_COMM or PASSPLAN "
            "(default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging level (default: %(default)s)",
    )
    return parser


def main(sys_args: list[str] | None = None) -> int:
    """Run ``replan-central-dsn-summary``. Returns the process exit status."""
    parser = get_parser()
    args = parser.parse_args(sys_args)

    ska_root = os.environ.get("SKA")
    if (args.comm_dir is None or args.out_dir is None) and not ska_root:
        parser.error("SKA is not set: give both --comm-dir and --out-dir")
    comm_dir = args.comm_dir or Path(ska_root, "data", "arc3", "iFOT_events", "comm")
    out_dirs = (
        split_out_dirs(args.out_dir)
        if args.out_dir
        else [Path(ska_root, "data", "dsn_summary")]
    )

    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    logger.setLevel(args.log_level)

    current_unix_time = date_to_unix_time(args.date) if args.date else time.time()
    try:
        skipped_rows = make_dsn_summary(
            comm_dir=comm_dir,
            out_dirs=out_dirs,
            current_unix_time=current_unix_time,
            max_age_days=args.max_age,
            allow_stale=args.allow_stale,
            dsn_type=args.dsn_type,
        )
    except (OSError, ValueError) as error:
        logger.error("%s", error)
        return 1
    # Skipped rows are already logged; fail so task_schedule sends an alert.
    return 1 if skipped_rows else 0


if __name__ == "__main__":
    raise SystemExit(main())
