# Monthly HPC usage reporting

The first target is Alpine's `csu-general` allocation for October 2026,
with an initial monthly reporting threshold of 40,000 service units (SUs).
Run from the project directory with Python 3.10 or newer.

## Generate both HTML reports

On Alpine, the reporting command retrieves or reuses the validated monthly
accounting pair and writes both reports.

```sh
python3 -m hpc_report.report alpine --month 2026-10
```

Use `--refresh` once to replace a cached pair from the original ten-column
retriever. New job exports add an array-aware `JobID` and ask Slurm to
expand array tasks and return duplicate records so the analysis can
reconstruct original submissions from available history.

On a Mac, use the supplied legacy files or omit both file flags to use a
transferred accounting pair.

```sh
python3 -m hpc_report.report local --month 2026-10 \
  --sacct-file data/october_jobs.txt --sreport-file data/october_su.txt
```

The output is `reports/summary_2026-10.html` and
`reports/monthly_report_2026-10.html`. Open either directly in a browser.
Use `--threshold`, `--account`, `--cluster`, or `--output-dir` to configure
generation. Pseudonyms are assigned within each report by billing rank.
Use `--show-usernames` for private output with the original logins.
The detailed report discovers validated past exports for the same account
and cluster in the local data directory. It shows a historical chart when
at least two billing totals are available, without querying for past months.

The October job export provides observed counts. Its numeric-only raw IDs
cannot reliably identify arrays or the original submission after a requeue.
The billing export supports the account rollup at whole-hour precision,
and its truncated login column makes user rankings and threshold results
unavailable. Retrieve a fresh pair on Alpine for the improved schema.
Live permissions and the completeness of eligible and held-job coverage
need checking on Alpine.

## Validate accounting exports without generating HTML

### Alpine mode

Run from an Alpine login environment where both accounting commands are
available and your account can see the allocation's data.

```sh
python3 -m hpc_report.sources alpine --month 2026-10
```

The default cluster and account are `alpine` and `csu-general`. Set
`--cluster`, `--account`, and `--month YYYY-MM` for another report. The
program computes the first day of the month and the first day of the next
month in the Slurm command environment's timezone.

On the first successful run, one call each to `sacct` and `sreport` produces
`sacct.txt` and `sreport.txt`. The active pair is available under
`data/alpine/csu-general/2026-10/current/`. Subsequent runs reuse the saved
pair. Run with `--refresh` to make a fresh pair after an accounting update.
Both command outputs must pass validation before the active pair changes.
Previous versions are kept in the report-month directory. `--data-dir PATH`
selects another data directory for either mode.

The new billing export uses headerless, pipe-delimited
`Cluster|Account|Login|TresName|Used`. The `Used` field is in billing TRES
seconds. A blank login indicates an account total. The program retains
the raw Slurm output. [Slurm sreport manual](https://slurm.schedmd.com/sreport.html)

### Local mode

Validate a saved pair without calling Slurm. If you transfer the generated
month directory, preserve the relative `current` symlink (for example with
`rsync -a`).

```sh
python3 -m hpc_report.sources local --month 2026-10
```

To use the two existing October exports, specify both paths. Local mode
also recognizes their legacy billing-hours display format. That format may
truncate logins. For manually saved files, supply the exports from the
intended month because the job export has no query metadata.

```sh
python3 -m hpc_report.sources local --month 2026-10 \
  --sacct-file data/october_jobs.txt --sreport-file data/october_su.txt
```

The CLI prints validated row counts and paths. To run only the existing
job-file validator or the synthetic tests, use the following commands.

```sh
python3 -m hpc_report.sacct data/october_jobs.txt
python3 -m unittest discover -s tests -v
```

The input contract is UTF-8, headerless `sacct --parsable2` with these exact
first ten columns in this order. New exports append `JobID` as an eleventh column.

```text
JobIDRaw|User|Account|State|Submit|Start|End|AllocCPUS|ElapsedRaw|Cluster
```

`read_sacct(path)` streams typed records. Consume the iterator completely to
validate the whole file. Missing users, timestamps, and counters become
`None`. Explicit zeros stay zero. Timestamps retain the export's wall clock.
Blank lines are ignored. Malformed rows raise an error with the line number
and field, and empty files fail validation because the export alone cannot
establish whether the accounting command succeeded. Steps and duplicate rows
are preserved for later analysis. Keep real exports in `data/` and private
reports in `reports/`, both ignored by Git. Use synthetic rows in tests.

## SlurmPy review

- `sacct_tools.py` runs `sacct` with subprocess, splits display output on
  whitespace into pandas rows, and filters by job-name keywords. Reuse the
  argument-list subprocess pattern. Request explicit pipe-delimited fields,
  validate their types, and identify steps by structured IDs.
  [sacct_tools.py](https://github.com/ColostateResearchServices/SlurmPy/blob/main/sacct_tools.py)
- `cu_slurmtools_py.py` uses `sreport -t hours -T billing` for billing usage.
  `monthly_usage_report.py` requests `AccountUtilizationByUser` for
  `csu-general` and uses the `Used` values for its charts. Reuse the billing
  rollup approach. Use explicit calendar boundaries, machine-readable output,
  and checked exit status. The old wrapper slices fixed display lines and
  does not check the subprocess exit status.
  [Billing wrapper](https://github.com/ColostateResearchServices/SlurmPy/blob/main/cu_slurmtools_py.py#L1809)
  [Usage charts](https://github.com/ColostateResearchServices/SlurmPy/blob/main/monthly_usage_report.py)
- `generate_html_report.py` renders a template with base64-embedded PNG
  charts. Reuse the standalone HTML approach and add accessible tables and
  summary statistics. The old project optionally sources project titles from
  an RCAMP scrape. The requested metrics use native Slurm accounting.
  [HTML generator](https://github.com/ColostateResearchServices/SlurmPy/blob/main/generate_html_report.py)
  [Repository README](https://github.com/ColostateResearchServices/SlurmPy)

## Module layout

| Path | Responsibility | Status |
| --- | --- | --- |
| `hpc_report/sacct.py` | Read and validate saved job accounting data | Implemented |
| `tests/test_sacct.py` | Exercise parsing with synthetic rows | Implemented |
| `hpc_report/config.py` | Cluster, allocation, month, accounting timezone, and SU threshold | Planned |
| `hpc_report/sources.py` | Compute month bounds, retrieve or load exports, and validate and cache the pair | Implemented |
| `tests/test_sources.py` | Exercise retrieval, failure handling, and local reuse with mocked commands | Implemented |
| `hpc_report/analysis.py` | Compute submission and billing metrics from validated records | Implemented |
| `hpc_report/report.py` and `report.css` | Run the workflow and write two standalone HTML reports | Implemented |
| `tests/test_report.py` | Check analysis and HTML using synthetic data | Implemented |

`month_bounds()` computes the dates and `AccountingRequest.commands()`
builds the two subprocess argument lists. `retrieve_alpine()` runs or
reuses the saved pair. `load_saved()` validates existing files. Both
paths use `read_sacct()`, which calls `parse_sacct()`.

## Metric definitions

**Submitted jobs.** Filter to the selected cluster and allocation, then count
distinct original submissions whose `Submit` falls in the half-open interval
from October 1 at midnight through November 1 at midnight in the accounting
timezone. Count one submission per array or heterogeneous job. Exclude steps.
The current export has only numeric `JobIDRaw` values, so the next export
needs array-aware `JobID` alongside `JobIDRaw`. Verify requeue history with
`--duplicates`, because requeue can reset `Submit`. Verify coverage for held
or otherwise ineligible jobs on Alpine, because the default time-window query
is eligibility-based. Missing original submit times need to be surfaced as
incomplete coverage. [Slurm sacct manual](https://slurm.schedmd.com/sacct.html)

**Unique submitters.** Count distinct user identities among those same
submissions regardless of state. Missing user identities need to be surfaced
as incomplete coverage.

**Job status distribution.** Each submission contributes one state based
on the latest available attempt for each member. Arrays or heterogeneous
jobs whose member states disagree are counted as mixed. This is the
state recorded in the export, which may have been collected after month-end.

**Total SUs, top 10, and above threshold.** Use the `sreport` billing TRES
rollup for the requested cluster, account, and calendar window. Use the
account rollup for the total and the per-user rows for rankings. Slurm
applies the configured weights and allocates usage across monthly boundaries.
CSU defines the SU in core-hours, CURC publishes Alpine's billing weights,
and Slurm reports the resulting weighted time. Convert billing seconds to
SUs by dividing by 3,600. Keep legacy billing hours at their saved
precision. Compare fresh values strictly above the threshold before
display rounding. The 40,000-SU threshold here is a monthly report filter.
[CSU Alpine allocations](https://www.research.colostate.edu/rit/get-started-with-alpine/)
[Alpine billing weights](https://curc.readthedocs.io/en/latest/clusters/alpine/alpine-hardware.html)
[Slurm sreport manual](https://slurm.schedmd.com/sreport.html)
