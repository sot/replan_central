# DSN summary (`replan-central-dsn-summary`)

`replan-central-dsn-summary` writes a summary of the near-term Chandra DSN comm
schedule. It replaces the Perl `dsn_summary.pl` (from the old `dsn_summary` task)
and runs as a step of the replan_central `arc` task.

Each run reads the most recent iFOT comm events file that arc has fetched, and writes
the same schedule in four formats (`dsn_summary.dat`, `.yaml`, `.dmp`, `.xml`) to
each output folder. Several tools in other teams read these files, so their content
and layout are a contract: see [Readers](#readers).

Code: `replan_central/dsn_summary.py`. Tests: `replan_central/tests/test_dsn_summary.py`.

- [Running it](#running-it)
- [Input](#input)
- [How the times are worked out](#how-the-times-are-worked-out)
- [Outputs](#outputs)
- [Fields](#fields)
- [File formats](#file-formats)
- [Readers](#readers)
- [Monitoring](#monitoring)
- [Differences from the Perl dsn_summary.pl](#differences-from-the-perl-dsn_summarypl)
- [Cutover from the Perl task](#cutover-from-the-perl-task)
- [Testing](#testing)

## Running it

### In production

`replan_central/task_schedule.cfg` runs it as the last `exec 10` step of the `arc`
task, every 10 minutes:

```
exec 10 : replan-central-dsn-summary --comm-dir $ENV{SKA}/data/arc3/iFOT_events/comm --out-dir $ENV{SKA}/data/dsn_summary --out-dir /data/mta4/proj/rac/ops/ephem
```

Why there:

- **After the input is written.** `task_schedule3.pl` starts every step's counter at
  0 and advances them all after every run, so all `exec 10` steps run in the same
  run, in the order listed. This step therefore always runs after
  `replan-central-get-iFOT-events` has finished writing the comm file it reads.
- **Last.** When a step exits non-zero, `task_schedule3.pl` skips the remaining steps
  of that run and sends an alert. As the last step, a failure here skips nothing.

What sharing the `arc` task means:

- **Earlier steps can skip it.** One `timeout` (300 s) covers the whole run, and a
  step that fails or times out ends the run, so this step doesn't run that time. A
  step that keeps failing stops DSN summary updates until it is fixed; the hourly
  job watch's `dsn_summary.yaml` age check reports that (see [Monitoring](#monitoring)).
- **Alerts are shared.** After any failed step, task_schedule touches the task's
  `task_sched_disable_alerts` file, which stops immediate alert emails for all `arc`
  steps until the `enable_alerts` task removes it at 09:30. So, for example, a bad
  comm row that recurs every 10 minutes also mutes immediate alerts from the other
  `arc` steps, and the other way round. The daily log check still reports each
  error.

### By hand

```bash
replan-central-dsn-summary --help
```

| Option | Default | Meaning |
|---|---|---|
| `--comm-dir DIR` | `$SKA/data/arc3/iFOT_events/comm` | Folder of arc comm event files |
| `--out-dir DIR` | `$SKA/data/dsn_summary` | Output folder, created if needed. Repeat the option, or separate folders with `:`, to write to several |
| `--max-age DAYS` | `1.0` | Fail if the newest comm file is this old or older |
| `--allow-stale` | off | Log a warning and carry on instead of failing on an old comm file |
| `--date DATE` | now | "Now" for the age check, in any CxoTime format |
| `--dsn-type NAME` | `DSN_COMM` | iFOT table name that prefixes the input columns (`DSN_COMM` or `PASSPLAN`) |
| `--log-level LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

`--comm-dir` and `--out-dir` default to folders under `$SKA`. If `SKA` is not set,
both must be given.

### Exit status and log messages

| Exit status | When | Logged |
|---|---|---|
| 0 | Summary written | `INFO Reading <comm file>`, `INFO Wrote <N> comm passes to <folders>` |
| 0 | No pass has its BOT after now (empty or past-only schedule) | as above, plus `WARNING no upcoming DSN comm in <comm file>`; the files are still written |
| 0 | Comm file too old, with `--allow-stale` | as above, plus `WARNING most recent comm iFOT file ... is too old ...` |
| 1 | One or more bad comm pass rows | `ERROR skipped comm pass at ...` for each (see [Bad rows](#bad-rows)); the files are written from the remaining rows |
| 1 | Every comm pass row is bad | `ERROR skipped comm pass at ...` for each, then `ERROR no usable comm passes in <comm file> ...`; nothing is written, so the existing files are kept |
| 1 | No comm file, comm file too old, no header or RDB type line, or missing `TStart (GMT)`, BOT or EOT column | `ERROR <reason>`; nothing is written |
| 1 | An output can't be written | `ERROR <reason>`; files written before the failure keep their new contents, and the file being written may be left incomplete |
| 1 | A `--date` CxoTime can't read, or any other unexpected error | Python traceback |
| 2 | Unknown option or missing option value, or `SKA` unset without `--comm-dir` and `--out-dir` | argparse usage message |

Log lines go to standard error as `<date> <LEVEL> <message>`; task_schedule copies
them into `arc.log`. The `arc` task's log check reports lines matching patterns
including `error`, `warning`, `fatal` and `failed` (case-insensitive). So a failure
here is reported by the daily log check, and by an immediate task alert (non-zero
exit) unless alerts are muted by an earlier failure (see
[What sharing the `arc` task means](#in-production)).

## Input

### Where it comes from

Every 10 minutes `replan-central-get-iFOT-events` queries iFOT's `DSN_COMM` table
(query `comm` in `replan_central/data/iFOT_queries.cfg`) and writes the result to a
new file named for the query time (UTC):

```
$SKA/data/arc3/iFOT_events/comm/2026:357:12:00:00.000.rdb
```

### Which file is used

- Only the **newest** file is read: the last name when sorted, which works because
  the names are `YYYY:DOY:HH:MM:SS` dates. Files not named `????:???:??:??:??*.rdb`
  are ignored.
- The file must be less than `--max-age` days old (default 1), judged by the date in
  its **name**, not its modification time. This guards against publishing an
  out-of-date schedule if arc stops fetching.

### Format

RDB: tab-separated text, Latin-1 encoded. The first line holds the column names, the
second the RDB column types (checked: each like `13S` or `4N`), and each further
line is one comm pass. Lines starting
with `#` and blank lines are skipped. Lines are split on newlines only (a trailing
`\r` is removed), so a stray Latin-1 control character inside a value can't split a
row. Leading and trailing ASCII whitespace is removed from each value; everything is
kept as text.

Example (tabs shown as spaces):

```
Type Description  TStart (GMT)           TStop (GMT)            DSN_COMM.bot  DSN_COMM.eot  DSN_COMM.station  DSN_COMM.config  DSN_COMM.site  DSN_COMM.sched_support_time  DSN_COMM.activity  DSN_COMM.lga  DSN_COMM.soe
13S               21S                    21S                    4N            4N            6S                4S               9S             13S                          14S                1S            1S
DSN Comm Time     2026:354:18:30:00.000  2026:354:20:30:00.000  1915          2015          DSS-23            0077             GOLDSTONE      354/1830-2030                TKG PASS           (nbsp)        O
```

Columns used:

| Column | Used for |
|---|---|
| `TStart (GMT)` | Year and day of the support start, to place BOT/EOT in time |
| `DSN_COMM.bot`, `DSN_COMM.eot` | Track start and end, `HHMM` UTC |
| `DSN_COMM.sched_support_time`, `.station`, `.site`, `.activity`, `.lga`, `.soe` | Copied to the outputs as they are |

`TStop (GMT)`, `Type Description` and `DSN_COMM.config` are read but not used. The
`DSN_COMM.lga` value is normally a single Latin-1 non-breaking space (byte `0xA0`),
which is kept: only ASCII whitespace is stripped.

### Bad rows

A comm pass row is skipped when:

- `TStart (GMT)` is not a valid `YYYY:DOY:HH:MM[:SS[.sss]]` date (day of year
  within the year, hour 00-23, minute 00-59);
- BOT or EOT is not an `HHMM` time (1 to 4 digits, hour 00-23, minute 00-59);
- it has a different number of tab-separated fields than the header has columns (a
  row cut short, or with extra fields).

The summary is still written from the other rows, so readers keep an up-to-date
schedule missing only that pass, and the run exits 1 so that task_schedule sends an
alert. If every row is bad, nothing is written: the existing files, from the last
good comm file, are kept, and the run exits 1. Each skipped row is logged as:

```
ERROR skipped comm pass at <comm file> line <n>
  (iFOT DSN_COMM event TStart <TStart (GMT)>, station <station>): <reason>
  row: <the line as read>
```

- `<n>` is the line number in the comm file, so `sed -n <n>p <comm file>` shows it.
- `TStart (GMT)` and the station identify the event in iFOT's `DSN_COMM` table.
- Non-printing and non-ASCII characters in the row (other than tabs) are shown as
  `\xNN`, so the row is unambiguous in an alert email.

The log line appears in the task alert email (task_schedule includes the last 50
lines of output of a failed step) and in `arc.log`. The comm file itself is kept for
5 days in `$SKA/data/arc3/iFOT_events/comm` (`keep_event_days` in `arc3.cfg`), and
permanently in the iFOT time machine, `$SKA/data/arc3/iFOT_time_machine` (a git
repository tagged by date).

A file with no header line, a second line that is not the RDB column types, or
without the `TStart (GMT)`, BOT or EOT column, is not a bad row: the run fails and
nothing is written. (Without the type check, a missing type line would make the
first pass be read as the types and silently dropped.)

## How the times are worked out

- **Day of BOT and EOT.** iFOT gives BOT and EOT as `HHMM` only. Each is placed on
  the day the scheduled support starts (`TStart (GMT)`), or on the next day if that
  would put it before the support start. For example, support starting 2026:363
  23:50 with BOT `0035` gives BOT 2026:364 00:35. This also rolls over year ends
  (2026:365 to 2027:001) and leap days (2024:366).
- **Local time.** `track_local` converts BOT and EOT to US Eastern time
  (`America/New_York`, fixed in the code as `LOCAL_TIMEZONE`). The zone name (EST or
  EDT) and date shown are those at BOT.
- **Daylight saving quirk** (same as the Perl): around the switch from daylight to
  standard time, BOT and EOT can show the same local time. On 2026 Nov 1, a track
  from 05:30 to 06:30 UTC shows as `0130-0130 EDT, Sun  1 Nov`.
- **Unix time.** `bot_time` and `eot_time` are seconds since 1970-01-01 UTC (not
  Chandra seconds).

## Outputs

### Files

Every run writes all four files to each `--out-dir`:

| File | Format | Encoding |
|---|---|---|
| `dsn_summary.dat` | Fixed-width text table | ASCII |
| `dsn_summary.yaml` | YAML | ASCII (non-ASCII characters removed) |
| `dsn_summary.dmp` | Perl `Data::Dumper` (`$VAR1 = [...]`) | Latin-1 (can contain `0xA0` in `lga`) |
| `dsn_summary.xml` | Perl `Data::DumpXML` layout | ASCII (non-ASCII values base64 encoded) |

Each file is overwritten in place, as the Perl did. An existing file keeps its
identity (inode, owner, group and permissions), so other teams' copy jobs, and any
links to the file, behave as before, and only write permission on the file itself is
needed. A new file gets the permissions of the account running the task. A reader that
opens a file while it is being written can see it incomplete, as with the Perl.

### Folders

| Folder | Why |
|---|---|
| `$SKA/data/dsn_summary` | Read by `make_timeline.py`. |
| `/data/mta4/proj/rac/ops/ephem` | The traditional location. Other teams copy the `.dat` from here; see [Readers](#readers). |

The web pages <https://cxc.cfa.harvard.edu/mta/ASPECT/dsn_summary/> (all four files)
and <https://cxc.harvard.edu/mta/dsn_summary.dat> serve copies. Which folder each is
published from is not recorded in any repository; check on the HEAD servers.

### Empty schedule

If the comm file has no passes, the run still succeeds and writes:

- `.dat`: the two header lines only;
- `.yaml`: `--- #YAML:1.0` then `[]`, which loads as an empty list;
- `.dmp`: `$VAR1 = [];`;
- `.xml`: the header and `</data>`, with no records.

## Fields

Each comm pass becomes one record with these 15 fields. In every format a field has
a `label` (the column title) and a `value`, and every value is text.

| Field | Label | Meaning | Example | In `.dat` |
|---|---|---|---|---|
| `sched_support_time` | Support (GMT) | Scheduled support window, `DOY/HHMM-HHMM` UTC. The window is longer than the track; the end can fall on the next day | `354/1830-2030` | yes |
| `bot` | BOT | Beginning of track, `HHMM` UTC | `1915` | yes |
| `eot` | EOT | End of track, `HHMM` UTC | `2015` | yes |
| `activity` | Activity | DSN activity | `TKG PASS` | no |
| `soe` | SOE | DSN sequence of events code | `O` | no |
| `station` | Station | DSN station; characters 4-5 are the antenna number | `DSS-23` | yes |
| `site` | Site | DSN complex | `GOLDSTONE` | yes |
| `lga` | LGA | Low-gain antenna field; normally a non-breaking space (empty in `.yaml`) | `\xa0` | no |
| `track_local` | Track time (local) | `HHMM-HHMM ZZZ, Ddd dd Mmm` in US Eastern time; day of month space-padded to 2 characters | `1415-1515 EST, Sun 20 Dec` | yes |
| `bot_year_day` | BOT year | BOT as `YYYY DOY.fff`, UTC, 3-decimal fraction of a day | `2026 354.802` | yes |
| `eot_year_day` | EOT year | EOT, same format | `2026 354.844` | yes |
| `bot_date` | BOT date | BOT as `YYYY:DOY:HH:MM:SS.sss` UTC | `2026:354:19:15:00.000` | no |
| `eot_date` | EOT date | EOT, same format | `2026:354:20:15:00.000` | no |
| `bot_time` | BOT time | BOT in unix seconds | `1797794100` | no |
| `eot_time` | EOT time | EOT in unix seconds | `1797797700` | no |

`bot` and `eot` are zero-padded to 4 digits.

## File formats

### `dsn_summary.dat`

A fixed-width table: a line of labels, a line of dashes, then one line per pass in
the order of the comm file. Every column is left-justified, padded to its width and
followed by one space, so every line is 103 characters plus the newline (including
trailing spaces).

```
Support (GMT)   BOT  EOT  Station   Site       Track time (local)         BOT year       EOT year
--------------- ---- ---- --------- ---------  -------------------------  -------------  -------------
354/1830-2030   1915 2015 DSS-23    GOLDSTONE  1415-1515 EST, Sun 20 Dec  2026 354.802   2026 354.844
355/0215-0415   0300 0400 DSS-65    MADRID     2200-2300 EST, Sun 20 Dec  2026 355.125   2026 355.167
```

Character positions (Python slice notation, values padded with spaces):

| Column | Positions |
|---|---|
| Support (GMT) | `[0:15]` |
| BOT | `[16:20]` |
| EOT | `[21:25]` |
| Station | `[26:35]` |
| Site | `[36:45]` |
| Track time (local) | `[47:72]` |
| BOT year | `[74:87]` |
| EOT year | `[89:102]` |

Readers parse this file both by position and by whitespace-separated words, so
**the layout must not change**.

### `dsn_summary.yaml`

A list with one entry per pass; each entry maps field name to `label` and `value`.
Keys are sorted.

```yaml
--- #YAML:1.0
- activity:
    label: Activity
    value: TKG PASS
  bot:
    label: BOT
    value: '1915'
  bot_date:
    label: BOT date
    value: 2026:354:19:15:00.000
  ...
```

Values that a YAML reader would otherwise read as something other than text are
quoted (`'1915'`, `'0035'`, `'1797794100'`), so `yaml.safe_load` returns every value
as a string. Non-ASCII characters are removed, so `lga` is `''`.

Older files written by the Perl tool left these values unquoted. With
`yaml.safe_load`, such a file gives `bot` `0035` as the number 29 (read as base 8),
`0800` as the text `'0800'`, and `1915` as the number 1915. To read either kind of
file with every value as text, use `replan_central.dsn_summary.read_dsn_summary()`.

### `dsn_summary.dmp`

Perl `Data::Dumper` output with its default indentation and sorted keys; a Perl
program reads it with `my $VAR1; eval $file_contents;`.

```perl
$VAR1 = [
          {
            'activity' => {
                            'label' => 'Activity',
                            'value' => 'TKG PASS'
                          },
            'bot' => {
                       'label' => 'BOT',
                       'value' => '1915'
          ...
        ];
```

### `dsn_summary.xml`

The layout of Perl `Data::DumpXML`: one `<ref><hash>` per pass, holding a
`<key>` and a nested `<ref><hash>` of `label` and `value` for each field. Values with
non-ASCII characters (normally `lga`) are written as
`<str encoding="base64">oA==</str>`.

```xml
<?xml version="1.0" encoding="US-ASCII"?>
<!DOCTYPE data SYSTEM "http://www.cpan.org/modules/by-authors/Gisle_Aas/Data-DumpXML-1.04.dtd">
<data xmlns="http://www.cpan.org/modules/by-authors/Gisle_Aas/Data-DumpXML-1.05.xsd">
 <ref>
  <hash>
   <key>activity</key>
    <ref>
     <hash>
      <key>label</key>
       <str>Activity</str>
      <key>value</key>
       <str>TKG PASS</str>
     </hash>
    </ref>
  ...
```

## Readers

Known readers, from a search of the sot and acisops repositories (December 2026).
Copies made outside these repositories (cron jobs, rsync) were not visible, so this
list may be incomplete.

| Reader | Reads | Relies on |
|---|---|---|
| replan_central `make_timeline.py` | `$SKA/data/dsn_summary/dsn_summary.yaml` (or `--dsn-comms-file`); with `--test-get-web`, the copy at `https://cxc.cfa.harvard.edu/mta/ASPECT/dsn_summary/dsn_summary.yaml` | `bot_date`, `eot_date`, `site`, `activity`; `station[4:6]`; `track_local[:9]`, `[:4]`, `[10:13]`, `[15:19]` |
| acisops/acispy `load_review.py` (`get_updated_dsn_comms`) | `/data/acis/dsn_summary.dat` | Skips 2 header lines; last 4 whitespace-separated words of each line (BOT year and day, EOT year and day) |
| sot/sot-shift-report `sot_shift.py` | `https://cxc.harvard.edu/mta/dsn_summary.dat` | 2 header lines; `line[0:3]` (support day), `line[9:13]` (support end), `line[0:72]` shown in the shift report |
| acisops/RT_Web_Pages `acis-P3-fluence.pl` | `/export/acis-flight/UTILITIES/DSN_summary.dat` | First 3 whitespace-separated words (support window, BOT, EOT); lists the next 3 contacts in the fluence alert |
| `read_summary.pl` (old example in the `dsn_summary` repository) | `/proj/rac/ops/ephem/dsn_summary.dmp` | `$VAR1` structure |

No reader of `dsn_summary.xml` was found, and no production reader of
`dsn_summary.dmp`.

How the `.dat` copies get to the ACIS and MTA locations is not in any repository.
Comments in `acis-P3-fluence.pl` record that the file was taken from
`/proj/rac/ops/ephem/dsn_summary.dat`, then (2016) from `/home/mta/Snap/DSN.schedule`,
then (2018) from `/export/acis-flight/UTILITIES/DSN_summary.dat`. The
`/data/mta4/proj/rac/ops/ephem` output folder is therefore the likely source of these
copies.

## Monitoring

A missing upcoming DSN comm is reported once per cause, mostly through the hourly
Ska job watch (`sot/jobwatch`, `skawatch_hourly --jobs=mta`), which emails
aca@cfa.harvard.edu and mtadude@cfa.harvard.edu every hour while a check fails.
The two `dsn_summary.yaml` checks below are added by the sot/jobwatch change merged at
cutover (see [Cutover](#cutover-from-the-perl-task), step 6).

| Cause | Detected by | Alert |
|---|---|---|
| iFOT returns no future passes (comm files fresh but empty or past-only) | Hourly job watch: `dsn_summary.yaml` has no pass with BOT in the future | Hourly email |
| arc stops fetching iFOT (comm files stale) | This command's age check (exit 1); hourly job watch: comm file age | Immediate task alert, then hourly email |
| This command stops running or can't write | Hourly job watch: `dsn_summary.yaml` older than about 1 hour | Hourly email |

In addition:

- This command logs `WARNING no upcoming DSN comm in <comm file>` when it writes a
  schedule with no future pass, so `arc.log` shows when the gap started (the daily
  06:00 log check also reports it).
- The daily job watch checks that `dsn_summary.dat` in both output folders is less
  than a day old.

## Differences from the Perl dsn_summary.pl

- `.dat`, `.dmp` and `.xml` match the Perl output byte for byte.
- `.yaml` has the same layout and values, but quotes values such as `'0035'` that
  Perl left bare (see [`dsn_summary.yaml`](#dsn_summaryyaml)).
- When BOT or EOT rolls over to the next day, the Perl code added 86402 s (a day
  plus 2 s meant for leap seconds, which unix time does not count), giving dates
  such as `2026:364:00:35:02.000`. This gives `2026:364:00:35:00.000`.
- An empty schedule gives YAML that loads as `[]` (`make_timeline.py` loops over
  it, so it must not load as `None`).
- A bad BOT or EOT is skipped and reported (see [Bad rows](#bad-rows)). The Perl
  printed it as `0000` and carried on, giving a wrong pass time with no alert. If
  every row is bad, the existing files are kept rather than overwritten.
- The default input folder is `$SKA/data/arc3/iFOT_events/comm` (Ska3 arc); the Perl
  read `$SKA/data/arc/iFOT_events/comm`.
- The local time zone is fixed as US Eastern (`America/New_York`) rather than taken
  from the host's time zone setting.
- The Perl `-test` option is replaced by `--allow-stale`; the outputs are not
  printed.
- It runs as the last step of the `arc` task runs that fetch the comm file (every 10
  minutes) rather than as its own hourly `dsn_summary` task.

## Cutover from the Perl task

Steps for replacing the Perl `dsn_summary` task (its own `task_schedule.cfg`, running
`dsn_summary.pl` hourly) with this command in the replan_central `arc` task.

### Before

1. Check that the flight Ska3 environment has Python 3.12 or later:
   `python -c "import sys; print(sys.version)"`.
2. Check that `$SKA/data/dsn_summary` under Ska3 is the folder that
   <https://cxc.cfa.harvard.edu/mta/ASPECT/dsn_summary/> is published from, and the
   one the daily job watch checks (`/proj/sot/ska/data/dsn_summary/dsn_summary.dat`).
3. Check that the account running the `arc` task can write the existing files in
   `/data/mta4/proj/rac/ops/ephem` (`ls -l /data/mta4/proj/rac/ops/ephem/dsn_summary.*`).

### Switch

4. Install the replan_central release that includes `replan-central-dsn-summary`, and
   restart the `arc` task_schedule so it picks up the new `task_schedule.cfg`.
5. **At the same time, stop the Perl `dsn_summary` task.** If both run, they write
   the same files with slightly different values (rollover times differ by 2 s, and
   the YAML quoting differs).

### After

6. Merge the `sot/jobwatch` change that adds the hourly DSN checks and removes the
   daily check on the Perl task's `dsn_summary_master` log, which stops updating once
   that task is stopped.
7. Confirm that the hourly job watch passes, and that the downstream copies still
   update: the shift report, the ACIS copies and the web page (see [Readers](#readers)).

### Rollback

Restart the Perl `dsn_summary` task and remove the `exec 10 : replan-central-dsn-summary`
line from `task_schedule.cfg`. The outputs are the same apart from the YAML quoting,
so readers don't depend on which tool wrote them.

## Testing

```bash
pytest replan_central/tests/test_dsn_summary.py
```

The main tests run the whole command on a comm file rebuilt from production output
of the Perl tool (December 2026) and check that `.dat`, `.dmp` and `.xml` match the
Perl files byte for byte and that `.yaml` loads to the same values. Other tests cover
the input rules, day and year rollover, the daylight-saving quirk, the character
positions `make_timeline.py` relies on, the empty schedule, and the failure exit
codes. If `perl` is installed, a test also checks that Perl can load the `.dmp`.

### Functional checks with real data

Two scripts in `validate/` run the command and the job watch end to end. Both use
the replan_central code of the checkout they are in and write only to a new
subfolder of `--work-dir` (printed at the start); nothing else there is touched.

- `validate/replay_dsn_summary.py` runs every comm file in a folder through the
  command, one at a time, with "now" at that file's query time. It reports any run
  that does not exit 0 cleanly, and checks each run's outputs (`.dat` line widths,
  YAML values are strings, the same number of passes in `.dat`, `.yaml` and, with
  Perl, `.dmp`). On HEAD, point it at the 5 days of files arc keeps:

  ```bash
  python validate/replay_dsn_summary.py --comm-dir $SKA/data/arc3/iFOT_events/comm --work-dir /tmp/dsn_replay
  ```

- `validate/dsn_hourly_watch_scenarios.py` runs the sot/jobwatch hourly mta report
  (from a jobwatch checkout) on a fake `$SKA` tree in five scenarios (good, empty
  schedule, half-written YAML, YAML 3 hours old, empty iFOT folder) and checks that
  each fails exactly the expected check without crashing the report. No email is
  sent. It needs network access for the report's checks of the live web pages.

  ```bash
  python validate/dsn_hourly_watch_scenarios.py --jobwatch-dir ~/git/jobwatch --work-dir /tmp/dsn_hourly_watch
  ```
