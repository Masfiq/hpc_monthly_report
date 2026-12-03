# Generate the monthly HPC reports

Run these commands from the `hpc_monthly_report` directory with Python 3.10 or newer.

## On Alpine

Load the Slurm environment, then run:

```sh
python3 -m hpc_report.report alpine --month 2026-10
```

The command defaults to `alpine` and `csu-general`. Add `--refresh` to fetch fresh accounting data. Otherwise, it reuses saved data when available.

## On the local machine

you can run  the coes  if you have the saved report from alpine

```sh
python3 -m hpc_report.report local --month 2026-10 \
  --sacct-file data/october_jobs.txt \
  --sreport-file data/october_su.txt
```

## Open the reports

- `reports/summary_2026-10.html`
- `reports/monthly_report_2026-10.html`

Open either file directly in your browser. For other months, change `--month` and use that month's accounting files if running locally. Usernames are anonymized by default, and the default reporting threshold is 40,000 SUs.

[Accounting formats, metric definitions, and testing](REPORTING_DETAILS.md)
