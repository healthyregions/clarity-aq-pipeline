# One-time export: internal temperature + RH, Sep 2025 – Sep 2026

Hourly internal relative humidity and internal temperature for every Clarity node, 2025-09-01 00:00 UTC through
2026-09-01 23:59 UTC. Requested by the research team in Dec 2026 and run on 2026-12-08 as a single historical report
(`JB98UJCXHG`). The nodes have no Wind Module, so ambient temperature/RH, pressure and wind are left out.

These scripts are standalone. They don't use `src/`, S3 or the R cleaning step.

## Outputs (`data/`, git-ignored)

| File | What it is | Produced by |
|---|---|---|
| `clarity_internal_hourly_2025-09-01_2026-09-01.parquet` | **The deliverable.** 2,450,875 rows, 308 nodes. | `export_internal_hourly.py` |
| `export_raw/JB98UJCXHG_0.csv.gz` | Raw csv-wide report as downloaded from Clarity (reference sites included). | `export_internal_hourly.py` |
| `export_state.json` | Report ID and the exact request body. | `export_internal_hourly.py --submit` |
| `export_run.log` | Log of the submit/poll/download/convert run. | `export_internal_hourly.py` |
| `clarity_export_questions.pdf` | Questions sent to the research team before the export. | `build_questions_pdf.py` |
| `datasources.json` | Org datasource list (names, groups, tags, assigned devices) as of 2026-12-07. | `get_datasources.py` |
| `clarity_internal_rh_temp_24h.csv` | 24-hour test: internal metrics, all nodes, hourly, no QC columns. | `recent_query_internal_24h.py` |
| `test_recent_1day_qc.csv` | Same 24-hour test, with QC columns, to check the format against the sample. | `recent_query_internal_24h_qc.py` |
| `wind_nodes_24h_all_metrics.csv`, `wind_nodes_14d_all_metrics.csv` | All metrics for the 5 Wind-tagged nodes. The 14-day request returned only 3 days, which is the recent endpoint's limit. | `recent_query_by_ids.py` |

## Deliverable format

- `datasourceId`, `sourceId`, `name` (current Clarity name), `isCollocation` (name contains "Collocation")
- `sourceType`, `outputFrequency`, `startOfPeriod`, `endOfPeriod` (UTC timestamps), `locationLatitude`, `locationLongitude`
- For each of `relHumidInternal1HourMean` and `temperatureInternal1HourMean`: `.qcAssessment`, `.qcFlags`, `.raw`, `.status`, `.value`

As the research team asked, every node with data in the period is included: hotswaps, test units, collocation units and retired nodes. Reference sites are dropped. Near North Side 4 keeps both of its IDs. For caveats (test units, device swaps, nodes that moved), run `checks.py`.

## Re-running

Setup: Python 3.11+ and `pip install -r requirements.txt`. On python.org builds of Python for macOS, prefix commands with
`SSL_CERT_FILE=/etc/ssl/cert.pem`. `ENV` is a `.env` file containing `CLARITY_API_KEY` (and optionally `CLARITY_ORG_NAME`).

```bash
# Year-long export. --submit uses 1 of the org's 30 historical reports per day. It refuses to run if data/export_state.json
# already holds a report. Without --submit, the script resumes polling and downloading that saved report.
python export_internal_hourly.py --env ENV --dry-run
python export_internal_hourly.py --env ENV --submit
python export_internal_hourly.py --env ENV --process-only data/export_raw/JB98UJCXHG_0.csv.gz   # rebuild the parquet only

# Recent-measurements queries. These don't count toward the report limit, but the endpoint only looks back about 3 days.
python get_datasources.py ENV data/datasources.json
python recent_query_internal_24h.py ENV data/clarity_internal_rh_temp_24h.csv
python recent_query_internal_24h_qc.py ENV data/test_recent_1day_qc.csv
python recent_query_by_ids.py ENV data/wind_nodes_24h_all_metrics.csv DUVHI0112,DXHCB5919,DFIBC1899,DJJWX4142,DSSQU9498 hour 24

# Local only
python checks.py                                   # re-derive the findings from the files in data/
python build_questions_pdf.py data/clarity_export_questions.pdf
```

Report download links from Clarity expire (see `urlsExpireAt` in the report status). Re-polling a saved report should
return fresh links, but Clarity's docs don't confirm this.
