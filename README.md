# cronwarp

[![CI](https://github.com/SlateGitOrg/cronwarp/actions/workflows/ci.yml/badge.svg)](https://github.com/SlateGitOrg/cronwarp/actions/workflows/ci.yml)

![cronwarp](assets/hero.png)

cronwarp audits a fleet of crontabs. It reads user crontabs, system crontabs and `cron.d` files, replays a year of firings under three scheduling rules (`utc`, `wall` and `vixie`), and reports jobs that are skipped, shifted or doubled by daylight-saving changes (each DST finding is read from the firing list around the transition, not from the rule), schedules whose day-of-month and day-of-week are ORed by mistake, entries that can never fire, jobs whose p95 runtime reaches their gap, and minutes where many jobs start together. A minute-by-minute oracle, written independently of the fast engine, cross-checks the firing lists, and `cronwarp stagger` proposes new minute fields that spread a thundering herd.

## The problem

A payments platform runs about 150 cron entries on batch hosts, many in local time because settlement cutoffs are set in America/New_York. Twice a year a 02:30 job does not run, or a 01:30 settlement export runs twice. `0 9 1-7 * MON`, meant as "first Monday", fires every Monday because cron ORs day-of-month and day-of-week. Hourly jobs that run 70 minutes overlap without a lock, and 24 jobs at midnight spike the database. Each of these is normally found in an incident review. cronwarp finds them from the crontab files and a run log before the next transition.

## How it works

```mermaid
flowchart LR
    files["Crontab files<br/>user, system, cron.d"] --> parse["parse<br/>CRON_TZ blocks, macros, errors with file:line:field"]
    runlog["Run log CSV<br/>job, duration"] --> findings
    parse --> expr["expr<br/>compiled fields, Vixie day rule"]
    expr --> engine["engine<br/>wall-clock carry, then map to UTC<br/>utc / wall / vixie"]
    expr --> oracle["oracle<br/>walk every real UTC minute"]
    engine <-. "must be identical" .-> oracle
    engine --> fires["Firing lists"]
    fires --> findings["findings<br/>DST, DOM_DOW_OR, NEVER_FIRES, OVERLAP, HERD"]
    fires --> stagger["stagger<br/>greedy minute offsets"]
    findings --> report["table / json / md report"]
    stagger --> report
```

The three semantics are written down in `cronwarp/engine.py` and are the contract both implementations follow:

- `utc`: the fields are matched against UTC. Time zones are ignored.
- `wall`: the fields are matched against local wall-clock time at every real minute. A wall minute inside a spring-forward gap never occurs, so a job pinned there does not run. A wall minute inside a fall-back overlap occurs twice, so the job runs twice.
- `vixie`: as `wall` for wildcard jobs. A fixed-time job (minute and hour fields both not starting with `*`) whose wall time falls in a forward gap shorter than 3 hours runs once, at the first real minute after the transition. One whose wall time falls in a repeated interval shorter than 3 hours runs only on its first occurrence. Shifts of 3 hours or more behave as `wall`.

The day rule is Vixie's: a day-of-month or day-of-week field is unrestricted when its text starts with `*` (so `*/2` keeps AND semantics); when both are restricted a day matches if either matches.

The fast engine finds the next matching local wall minute by field-wise carry (month, day, hour, minute) and maps each one to real instants with the PEP 495 `fold` attribute. The oracle walks every real UTC minute of a window, converts it with `astimezone`, and finds gaps and repeats by comparing each minute's UTC offset with the previous minute's. They share no code beyond the compiled expression, and the tests require identical firing lists.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"   # or: uv sync --locked --extra dev, for the versions in uv.lock

# the end-to-end demo: generates a seeded fleet into .tmp/cronwarp-demo, audits 2026, plans a stagger
.venv/bin/cronwarp demo

# one expression across the 2026 spring-forward gap
.venv/bin/cronwarp next "30 2 * * *" --tz America/New_York --from 2026-03-07 --n 3 --semantics wall
.venv/bin/cronwarp next "30 2 * * *" --tz America/New_York --from 2026-03-07 --n 3 --semantics vixie

# audit your own fleet: one directory per host, see "Project layout"
.venv/bin/cronwarp audit ./fleet --from 2026-01-01 --to 2027-01-01 --semantics vixie --format md
.venv/bin/cronwarp stagger ./fleet --window 20
.venv/bin/cronwarp verify ./fleet            # engine against oracle around every DST shift
```

Fleet layout: `<dir>/<host>/crontab` and `<dir>/<host>/cron.d/*` use the system format (user field), `<dir>/<host>/crontabs/<user>` the user format, `<dir>/inventory.yaml` lists the jobs `stagger` may move (`jobs: [{id: "host:file:line", staggerable: true}]`) and `<dir>/runlog.csv` has `job,duration_seconds` rows. Jobs outside a `CRON_TZ=`/`TZ=` block use `--tz-default` (America/New_York unless given). `audit` exits 1 under `--fail-on high|medium` when a finding of that severity exists, and 2 on parse errors.

## Example output

`cronwarp demo` with its default seed. The data is synthetic: three hosts and 120 entries generated from seed 7, with a 60-day run log of lognormal durations.

```text
wrote 120 entries on 3 hosts to .tmp/cronwarp-demo (seed 7)

cronwarp audit  2026-01-01 .. 2027-01-01  semantics=vixie  tz-default=America/New_York
120 entries (119 scheduled, 1 @reboot) on 3 hosts, 11 findings

DST_SHIFTED  medium  (4)  fixed-time job in a short gap runs at the first minute after the shift
  batch-nyc-1:crontabs/settle:6  30 2 * * *  America/New_York  e.g. 2026-03-08T07:00Z (02:30 America/New_York does not exist)
  batch-nyc-1:crontabs/settle:7  0 2 * * *   America/New_York  e.g. 2026-03-08T07:00Z (02:00 America/New_York does not exist)
  batch-nyc-1:crontabs/settle:8  45 2 * * *  America/New_York  e.g. 2026-03-08T07:00Z (02:45 America/New_York does not exist)
  lon-1:crontabs/ops:3           30 1 * * *  Europe/London     e.g. 2026-03-29T01:00Z (01:30 Europe/London does not exist)

DST_DOUBLED  high  (1)  wall time falls in a fall-back overlap and the job runs twice
  batch-nyc-1:crontabs/settle:11  */20 1 * * *  America/New_York  e.g. 2026-11-01T05:00Z and 2026-11-01T06:00Z (01:00 America/New_York twice)

DOM_DOW_OR  high  (2)  day-of-month and day-of-week are ORed, not ANDed
  batch-nyc-1:crontabs/settle:14  0 9 1-7 * MON  America/New_York  e.g. 2026-01-12T14:00Z | 2026-01-19T14:00Z
      fires on 124 days in the window; AND semantics would fire on 12
  batch-nyc-1:crontabs/settle:15  15 6 8-14 * 0  America/New_York  e.g. 2026-01-04T11:15Z | 2026-01-18T11:15Z
      fires on 124 days in the window; AND semantics would fire on 12

NEVER_FIRES  high  (2)  no calendar date matches within a leap-year cycle
  batch-nyc-1:crontabs/settle:18  0 0 31 4 *  America/New_York
      no month and day-of-month combination exists, so the job never runs
  batch-nyc-1:crontabs/settle:19  0 0 30 2 *  America/New_York
      no month and day-of-month combination exists, so the job never runs

OVERLAP  high  (1)  p95 runtime reaches the smallest gap between consecutive runs
  batch-nyc-1:crontabs/settle:22  10 * * * *  America/New_York  e.g. 2026-01-01T00:10Z | 2026-01-01T01:10Z
      p95 runtime 70.0 min >= smallest gap between runs 60.0 min (240 samples); runs pile up without a lock

HERD  medium  (1)  many jobs start in the same minute
  batch-nyc-1:crontabs/settle:26  0 0 * * *  America/New_York  e.g. 2026-01-01T05:00Z | 2026-01-02T05:00Z
      24 jobs start in the same minute on 365 occasions (threshold 10)
      members: crontabs/settle:26, crontabs/settle:27, crontabs/settle:28, crontabs/settle:29, ... (24 jobs)

summary: DST_SHIFTED=4, DST_DOUBLED=1, DOM_DOW_OR=2, NEVER_FIRES=2, OVERLAP=1, HERD=1

cronwarp stagger  window=+/-20 min  2026-06-01 .. 2026-06-08  semantics=vixie
busiest start minute   24 -> 4 starts
peak running jobs      24 -> 4
moved 20 jobs; 0 staggerable jobs could not be moved
  batch-nyc-1:crontabs/settle:26  0 0 * * *  ->  10 0 * * *  (+10 min)
  batch-nyc-1:crontabs/settle:27  0 0 * * *  ->  15 0 * * *  (+15 min)
  batch-nyc-1:crontabs/settle:28  0 0 * * *  ->  4 0 * * *  (+4 min)
  batch-nyc-1:crontabs/settle:29  0 0 * * *  ->  14 0 * * *  (+14 min)
  batch-nyc-1:crontabs/settle:30  0 0 * * *  ->  5 0 * * *  (+5 min)
  ...
```

`cronwarp next` across the 2026 spring-forward gap, `wall` then `vixie`:

```text
$ cronwarp next "30 2 * * *" --tz America/New_York --from 2026-03-07 --n 3 --semantics wall
2026-03-07T07:30:00Z  2026-03-07 02:30 EST
2026-03-09T06:30:00Z  2026-03-09 02:30 EDT
2026-03-10T06:30:00Z  2026-03-10 02:30 EDT

$ cronwarp next "30 2 * * *" --tz America/New_York --from 2026-03-07 --n 3 --semantics vixie
2026-03-07T07:30:00Z  2026-03-07 02:30 EST
2026-03-08T07:00:00Z  2026-03-08 03:00 EDT
2026-03-09T06:30:00Z  2026-03-09 02:30 EDT
```

Under `wall` there is no run on 8 March at all: the 47 hours between the runs on 7 and 9 March are the missing run. Under `vixie` the job runs at 03:00 EDT, the first real minute after the gap.

`cronwarp verify` on the same fleet:

```text
$ cronwarp verify .tmp/cronwarp-demo --from 2026-01-01 --to 2027-01-01
cronwarp verify  119 jobs x 3 semantics (utc, vixie, wall), 669 window checks, 5122 firings compared
engine and oracle agree on every firing
```

## Design decisions

- **DST findings come from the firing lists.** `detect_dst` picks the transitions where a job asks for a skipped or repeated wall minute, then classifies each one from the firing list around it. Tests run the detector on the engine's list and on the oracle's list for 10 schedules in 3 zones and 2 rules and require identical findings.
- **Two independent implementations.** The engine is written for speed (field-wise carry, no per-minute scan) and the oracle for obviousness (every real minute). Agreement of two different algorithms on the same written rules is stronger evidence than either alone. A regression test pins the `utc` window-end case: the engine never returns a firing at or past the end of the window.
- **The `vixie` rule is defined here, not inherited.** Cron implementations differ at shifts, so the exact behaviour is stated in the docstring and in this README and pinned by hand-computed tests (New York, London, Lord Howe, and Samoa's 24-hour jump for the 3-hour cutoff). Under `wall` nothing collapses: the runs for the gap's wall minutes are lost and a run at 03:00 is the job's own. Under `vixie` several wall minutes of one job landing in the same gap collapse into one run (reported as `DST_SKIPPED`, since runs are lost; `0,30 1-3 * * *` loses its 02:00 and 02:30 runs to the 03:00 run), and `DST_SHIFTED` means exactly one run that moved.
- **DST findings are suppressed for busy jobs.** A job asking for more than 6 runs on the affected local day (`--dst-max-runs`) regains its cadence on its own, so a missing or repeated run is noise. The hourly jobs in the demo fleet are not reported; `*/20 1 * * *`, which runs 3 times, is.
- **`stagger` moves the minute field only, and only inside the hour.** Moving a job from 00:00 to 23:50 would change its day, month or weekday meaning, so offsets that leave the hour are not allowed and a job at minute 0 can only move later. Placement is greedy, longest p95 first, minimising the peak number of jobs running during the job's own runs, with ties broken by smallest offset and then job id. Greedy is not optimal but is predictable and reproducible.
- **Only inventory jobs take part in `stagger`.** Jobs marked `staggerable: false` stay put and still count as load; jobs missing from the inventory are ignored unless `--with-background` is given, because long unrelated jobs otherwise dominate the peak and hide the herd.
- **`stagger` scores one window.** Placement is evaluated over the `--from`/`--to` window (one week by default) using each job's original day-of-month and day-of-week fields, so concurrency a moved job causes on days outside that window is not checked. Pass a longer `--from`/`--to` range to cover rarer schedules.
- **Wrapping weekday ranges are rejected.** A range whose start is after its end, such as `FRI-SUN` or `5-1`, is a parse error ("runs backwards"), as in Vixie cron. Write it as a list: `FRI,SAT,SUN`.
- **Job ids are `host:file:line`.** Crontab entries have no names, so the location is the id used by findings, the inventory and the run log. The cost is that editing a file renumbers its jobs.

## Testing

```bash
.venv/bin/python -m pytest
```

151 tests pass in about 14 seconds. They cover parsing and error positions, the Vixie day rule (including the 11-day first-Monday trap in June 2026), hand-computed firing lists on the 2026 transition days in four zones, 30 seeded random expressions in 4 zones for each of 3 semantics against the oracle (Lord Howe has a 30-minute shift, Kolkata none), a Hypothesis property test of the same equality, recovery of every planted finding in the synthetic fleet (and nothing else at high severity), the stagger plan (24 starts in one minute become 4), DST findings computed from the engine's and the oracle's firing lists (identical in 3 zones and 2 rules), and the CLI.

## Project layout

```text
src/cronwarp/
  expr.py       fields, compiled expression, Vixie day rule, never-fires check
  parse.py      crontab parser with file:line:field errors
  tzutil.py     zones and DST transitions located to the minute
  engine.py     next-fire engine for utc / wall / vixie
  oracle.py     brute-force minute-by-minute reference
  fleet.py      directory loader and inventory YAML
  runlog.py     run-log CSV and nearest-rank p95
  findings.py   detectors and severities
  stagger.py    greedy minute-offset planner
  synth.py      seeded fleet and run-log generator
  verify.py     engine against oracle on a fleet
  report.py     table, JSON and Markdown renderers
  cli.py        audit, next, stagger, verify, demo
tests/          151 tests
```

## License

MIT, see `LICENSE`.
