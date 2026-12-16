# clarity-aq-pipeline

Data pipeline for the [Open Air Chicago](https://www.chicago.gov/city/en/depts/cdph/supp_info/Environment/open-air-chicago.html) air quality sensor network.

The pipeline fetches measurements from the [Clarity](https://www.clarity.io/) REST API v2, runs quality-control and time-averaging with R scripts, and merges the results into public Parquet datasets in Amazon S3. It can also fetch the same metrics from US EPA regulatory monitors through the [AirNow API](https://docs.airnowapi.org/), so the two networks can be compared. These datasets power the [Our Air](https://github.com/healthyregions/chi-air) Chicago community dashboard.

- [How it works](#how-it-works)
- [Getting started](#getting-started)
- [Running the pipeline](#running-the-pipeline)
- [Command-line reference](#command-line-reference)
- [Operations](#operations)
- [Output datasets](#output-datasets)
- [Local testing with MinIO](#local-testing-with-minio)
- [Production (GitHub Actions)](#production-github-actions)
- [Repository layout](#repository-layout)
- [Resources](#resources)

## How it works

```mermaid
flowchart LR
    A[Clarity API v2] -->|fetch| B["{metric}-raw-measurements.csv"]
    A2[EPA AirNow API] -->|"fetch (airnow_* operations)"| B
    B -->|drop rows with qcAssessment = invalid| C[R cleaning script]
    C -->|hourly, daily, weekly, monthly, seasonal, yearly averages| D["{metric}-measurements.csv"]
    D -->|pivot + merge| E[("S3: chicago-aq/current/")]
    E --> F[Our Air dashboard]
```

For each requested operation (metric), the pipeline always runs three stages in order:

1. **Fetch** new measurements from the operation's source: the Clarity API (default) or the AirNow API (operations with `source: airnow`; see [AirNow operations](#airnow-operations)).
   - `--recent` uses Clarity's Recent Measurements endpoint (a fast cache holding roughly the past 24 hours).
   - `--historical` requests a Historical Measurements report and polls until it is ready. These requests are expensive for Clarity and limited to about 30 every 24 hours, so use them sparingly.
   - Sensor locations are returned alongside the measurements. The pipeline also queries the Datasources API for each sensor's name, group and tags, and merges all of it into `locations.parquet.brotli`.
   - Writes `{metric}-raw-measurements.csv` to `LOCAL_OUTPUT_DIR`.
2. **Clean** the fetched measurements.
   - If the operation sets `qc: true`, rows whose `qcAssessment` is `invalid` are dropped first.
   - The operation's R script (`cleaningScript`) then computes hourly averages plus any daily, weekly, monthly, seasonal or yearly averages covered by the date range. Averages that don't meet these validity thresholds are discarded:

     | Average  | Valid when                 |
     | -------- | -------------------------- |
     | hourly   | ≥ `minObsPerHour` valid observations (set per operation in `operations.yml`) |
     | daily    | > 20 valid hours           |
     | weekly   | > 5 valid days             |
     | monthly  | > 21 valid days            |
     | seasonal | > 60 valid days            |
     | yearly   | > 220 valid days           |

   - Daily, weekly, monthly, seasonal and yearly averages are then kept only if their whole period is inside the date range this run fetched. For example, a monthly run for September 2026 doesn't write week 2026-W36 (Aug 31 – Sep 6), because it only fetched 6 of that week's days. Without this, a partial average could pass the validity threshold and overwrite the complete one already stored. Hourly rows are always kept.
   - Writes `{metric}-measurements.csv` to `LOCAL_OUTPUT_DIR`.
3. **Merge** the cleaned measurements into the existing Parquet dataset in S3 (or MinIO), and update the matching `{metric}.index.json`.

## Getting started

### Prerequisites

- **Recommended:** Docker Engine (Linux) or Docker Desktop (macOS / Windows)
- **For local development without Docker:** Conda (or Mamba) and R with the `dplyr`, `slider`, `jsonlite` and `arrow` packages
- A Clarity API key, and S3 credentials with write access to the target bucket (or a local MinIO instance; see [below](#local-testing-with-minio))
- Optional: a free [AirNow API key](https://docs.airnowapi.org/) for the `airnow_*` operations

### Clone and configure

```bash
git clone https://github.com/healthyregions/clarity-aq-pipeline
cd clarity-aq-pipeline/
cp .env.example .env
```

Edit `.env` and set at least `CLARITY_API_KEY`, `S3_ACCESS_KEY` and `S3_SECRET_KEY` (and `AIRNOW_API_KEY` for the AirNow operations). Never commit `.env`.

| Variable | Default | Description |
| --- | --- | --- |
| `LOGLEVEL` | `info` | Python log level (`debug`, `info`, `error`, ...) |
| `CLARITY_API_KEY` | | **Required.** Clarity API key |
| `CLARITY_ORG_NAME` | `cityof58A9` | Clarity organization to query |
| `CLARITY_USE_CONTINUATION_TOKEN` | `false` | Use [continuation tokens](https://api-guide.clarity.io/v2/measurements/recent-datasource-measurements/#continuations) for recent measurements |
| `CLARITY_REPORT_ID` | | Resume polling an in-progress historical report instead of requesting a new one |
| `AIRNOW_API_KEY` | | AirNow API key. Required only for `airnow_*` operations |
| `AIRNOW_BBOX` | `-87.95,41.64,-87.52,42.03` | Bounding box (`minLon,minLat,maxLon,maxLat`) to search for EPA monitors |
| `AIRNOW_CITY_ONLY` | `true` | Keep only monitors inside a City of Chicago community area |
| `AIRNOW_MAX_HOURS_PER_REQUEST` | `72` | Longer date ranges are split into AirNow requests of this many hours |
| `AIRNOW_HOSTNAME` | `https://www.airnowapi.org` | AirNow API base URL |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | | **Required.** S3 (or MinIO) credentials |
| `S3_BUCKET_NAME` | `chicago-aq` | Destination bucket |
| `S3_REGION` | `us-east-2` | AWS region (ignored when `S3_ENDPOINT_URL` is set) |
| `S3_ENDPOINT_URL` | AWS S3 | Custom S3 endpoint, such as `http://localhost:9000` for MinIO |
| `S3_STORAGE_CLASS` | `STANDARD` in `.env.example` | S3 storage class for uploaded objects |
| `LOCAL_OUTPUT_DIR` | `/home/rstudio/data` | Where intermediate CSV files are written |
| `HISTORICAL_START_TIME` / `HISTORICAL_END_TIME` | previous full month | Default date range for `--historical` |
| `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` | | Only needed for the local MinIO service |

## Running the pipeline

### With Docker Compose (recommended)

Build the image:

```bash
docker compose build aq
```

The `src/` and `scripts/` folders and `operations.yml` are mounted into the container, so changes to them take effect without a rebuild. If you change `environment.yml` or the `Dockerfile`, rebuild the image (or add `--build` to any `docker compose run` command).

Each of these commands runs all three stages for the `nowcast_aqi`, `clarity_pm25` and `clarity_no2` operations:

```bash
# Recent measurements (start of the current hour minus 3 hours, to now)
docker compose run --rm -it aq --recent --op nowcast_aqi clarity_pm25 clarity_no2

# Historical measurements (default: previous full month)
docker compose run --rm -it aq --historical --fetch --op nowcast_aqi clarity_pm25 clarity_no2

# Previous full day / week / month / season / year
docker compose run --rm -it aq --historical --daily    --fetch --op nowcast_aqi clarity_pm25 clarity_no2
docker compose run --rm -it aq --historical --weekly   --fetch --op nowcast_aqi clarity_pm25 clarity_no2
docker compose run --rm -it aq --historical --monthly  --fetch --op nowcast_aqi clarity_pm25 clarity_no2
docker compose run --rm -it aq --historical --seasonal --fetch --op nowcast_aqi clarity_pm25 clarity_no2
docker compose run --rm -it aq --historical --yearly   --fetch --op nowcast_aqi clarity_pm25 clarity_no2

# Custom range: 2026-01-01T00:00:00Z to now
docker compose run --rm -it aq --recent '2026-01-01T00:00:00Z' --op nowcast_aqi clarity_pm25 clarity_no2

# Custom range: 2026-01-01T00:00:00Z to 2026-02-01T00:00:00Z
docker compose run --rm -it aq --historical --fetch '2026-01-01T00:00:00Z' '2026-02-01T00:00:00Z' --op nowcast_aqi clarity_pm25 clarity_no2
```

The same commands work for the AirNow operations:

```bash
docker compose run --rm -it aq --recent --op airnow_aqi airnow_pm25 airnow_no2
docker compose run --rm -it aq --historical --daily --fetch --op airnow_aqi airnow_pm25 airnow_no2
```

Intermediate CSV files are written to `./data/` on the host.

### With Conda (local development)

Run these commands from the repository root, since the pipeline reads `./operations.yml` and `./scripts/` relative to the current directory. The Python code doesn't read `.env` on its own, so export it into your shell first:

```bash
conda env create -n clarity -f environment.yml
conda activate clarity

set -a; source .env; set +a
export LOCAL_OUTPUT_DIR=./data
mkdir -p "$LOCAL_OUTPUT_DIR"

python ./src/main.py --recent --op nowcast_aqi clarity_pm25 clarity_no2
python ./src/main.py --historical --daily --fetch --op nowcast_aqi clarity_pm25 clarity_no2
```

Every Docker Compose example above works the same way with `python ./src/main.py` in place of `docker compose run --rm -it aq`.

## Command-line reference

```
python ./src/main.py [--recent | --historical] [startTime] [endTime] [options] --op <operation> [<operation> ...]
```

**Measurement type** (choose one)

| Flag | Description |
| --- | --- |
| `-r`, `--recent` | Fetch recent measurements from `startTime` (default: start of the current hour minus 3 hours) to now. Recent runs always fetch. |
| `-H`, `--historical` | Request a historical report from `startTime` to `endTime` (default: previous full month). |

**Date range**

| Argument | Description |
| --- | --- |
| `startTime` | Optional ISO 8601 start time, e.g. `2026-01-01T00:00:00Z` |
| `endTime` | Optional ISO 8601 end time (`--historical` only) |
| `--daily` | Previous full day |
| `--weekly` | Previous full week (Monday to Sunday) |
| `--monthly` | Previous full month |
| `--seasonal` | Previous full season (see [seasons](#production-github-actions)) |
| `--yearly` | Previous full calendar year |
| `--hourly` | Last 3 full hours. For repair and debugging only; scheduled runs use `--recent`. |

Don't combine `startTime` / `endTime` with the `--daily` … `--yearly` shortcuts.

**Operations and options**

| Flag | Description |
| --- | --- |
| `-o`, `--op`, `--ops` | **Required.** One or more operations from [`operations.yml`](./operations.yml) |
| `-f`, `--fetch` | Fetch new data for `--historical` runs. Without it, the most recently fetched `{metric}-raw-measurements.csv` is reused, which is handy for debugging the clean and merge stages without spending a historical request. |
| `-c`, `--clean`, `-m`, `--merge` | Reserved. All stages currently run on every invocation. |

**Maintenance**

| Flag | Description |
| --- | --- |
| `-b`, `--backup` | Copy the current Parquet datasets to `chicago-aq/backups/<UTC timestamp>/` and exit |
| `-L`, `--locations <path>` | Merge extra columns (e.g. `community`, `zip`, `ward`) from a local `locations.parquet` into the locations dataset and exit |

## Operations

Operations are defined in [`operations.yml`](./operations.yml). The key of each entry is the metric name and determines the output file name (`{metric}.parquet.brotli`). The comment block at the top of that file documents every field.

| Operation | Source metric | Cleaning script | Status |
| --- | --- | --- | --- |
| `nowcast_aqi` | `pm2_5ConcMassNowcastUsEpaAqi` (hourly PM2.5 NowCast AQI) | `scripts/clarity_qa_qc.R` | Active |
| `clarity_pm25` | `pm2_5ConcMass1HourMean` (hourly PM2.5, cleaned by Clarity) | `scripts/clarity_qa_qc.R` | Active |
| `clarity_no2` | `no2Conc1HourMean` (hourly NO2, cleaned by Clarity) | `scripts/clarity_qa_qc.R` | Active |
| `mean_pm25` | Per-minute PM2.5 with internal temperature/humidity | `scripts/pm25_qa_qc.R` | Inactive, pending an updated cleaning script from UIC |
| `airnow_aqi` | AirNow PM2.5 `AQI` (NowCast), comparable to `nowcast_aqi` | `scripts/clarity_qa_qc.R` | Active once `AIRNOW_API_KEY` is set |
| `airnow_pm25` | AirNow PM2.5 `RawConcentration` (1-hour average, μg/m³), comparable to `clarity_pm25` | `scripts/clarity_qa_qc.R` | Active once `AIRNOW_API_KEY` is set |
| `airnow_no2` | AirNow NO2 `RawConcentration`, falling back to `Value` (ppb), comparable to `clarity_no2` | `scripts/clarity_qa_qc.R` | Active once `AIRNOW_API_KEY` is set |

`scripts/clarity_qa_qc.R` does no additional cleaning. It aggregates hourly values (from Clarity or AirNow) into daily, weekly, monthly, seasonal and yearly averages using the thresholds above. `scripts/pm25_qa_qc.R` expects `pm2_5ConcMassIndividual`, `relHumidInternalIndividual` and `temperatureInternalIndividual`.

### AirNow operations

The `airnow_*` operations fetch hourly data from US EPA regulatory monitors in Chicago. They're defined with `source: airnow`, `airnowParameter` (`PM25` or `NO2`) and `airnowFields` (the AirNow value fields to use, in order of preference). They go through the same fetch, clean and merge stages as the Clarity operations and produce files in exactly the same format, so the dashboard can switch networks by swapping the metric name.

- One AirNow request per 72 hours of data is shared by all `airnow_*` operations in a run.
- Each EPA site becomes one column, keyed as `datasourceId = AIRNOW_{AQS site code}`.
- EPA sites are merged into `locations.parquet.brotli` with `sourceType = 'AIRNOW'`. Clarity sensors use `CLARITY_NODE`.
- Only sites inside a City of Chicago community area are kept (`AIRNOW_CITY_ONLY`), searched within `AIRNOW_BBOX`.
- AirNow labels an hour by its start. The pipeline relabels it by its end, to match Clarity's `endOfPeriod`.
- AirNow has no `qcAssessment`, so missing or invalid values (negative sentinels such as `-999`) are discarded instead.
- If AirNow returns no values for a metric in the date range (for example, when no Chicago monitor reports NO2), that operation is skipped and its dataset is left unchanged. Slow or failed AirNow requests are retried.

### Adding an operation

Add an entry to `operations.yml`, add its name to `all_operations` in [`src/main.py`](./src/main.py), and add it to the `--op` list in each workflow under [`.github/workflows/`](./.github/workflows/).

## Output datasets

All datasets live under `s3://chicago-aq/current/` and are publicly downloadable:

| File | Contents |
| --- | --- |
| [`nowcast_aqi.parquet.brotli`](https://s3.us-east-2.amazonaws.com/chicago-aq/current/nowcast_aqi.parquet.brotli) | NowCast AQI values |
| [`clarity_pm25.parquet.brotli`](https://s3.us-east-2.amazonaws.com/chicago-aq/current/clarity_pm25.parquet.brotli) | PM2.5 values |
| [`clarity_no2.parquet.brotli`](https://s3.us-east-2.amazonaws.com/chicago-aq/current/clarity_no2.parquet.brotli) | NO2 values |
| `airnow_aqi.parquet.brotli`, `airnow_pm25.parquet.brotli`, `airnow_no2.parquet.brotli` | AirNow equivalents of the three metrics above. Published once the `AIRNOW_API_KEY` secret is configured. |
| [`locations.parquet.brotli`](https://s3.us-east-2.amazonaws.com/chicago-aq/current/locations.parquet.brotli) | Sensor and monitor metadata |
| `{metric}.index.json` (e.g. [`nowcast_aqi.index.json`](https://s3.us-east-2.amazonaws.com/chicago-aq/current/nowcast_aqi.index.json)) | First row index of each `type` in that metric's dataset |

Parquet files use [Brotli compression](https://parquet.apache.org/docs/file-format/data-pages/compression/) to keep downloads small for the dashboard. When a dataset already exists, new rows are merged into it rather than replacing it.

### Metric datasets (`{metric}.parquet.brotli`)

One row per time period, one column per sensor (`datasourceId`). The `type` column is one of `hour`, `day`, `week`, `month`, `season` or `year`, and `date` labels the period (e.g. `2026-01-01 04:00:00`, `2026-01-01`, `2026-W06`, `2026-01`, `2026-summer`, `2026`). Rows are grouped by `type` (hourly rows first, then daily, weekly, monthly, seasonal and yearly), and sorted newest first within each type, which makes the dashboard's initial load fast. Sorting compares the `date` text, so season rows are in alphabetical rather than chronological order within a year (`winter`, `summer`, `spring`, `autumn`). Sort them by date range before displaying them in order.

```
datasourceId   type                 date  DACZY2913  ...  DZLAV7766  DZTFU6199  DZUWB2477
0             month              2026-01  13.263748  ...  14.957234  17.036295  23.073780
5              week             2026-W06  22.814504  ...  28.335486  31.677738  33.831081
...
46             hour  2026-01-01 01:00:00  14.027500  ...  19.863333  19.992500  22.990000
```

### Index files (`{metric}.index.json`)

A JSON map of `type` to the first row index where that type occurs, so clients can read just the slice they need. Indexes can differ between metrics, because not every metric has the same number of rows.

### Locations (`locations.parquet.brotli`)

One row per Clarity sensor or EPA monitor (`sourceType` is `CLARITY_NODE` or `AIRNOW`): `datasourceId`, `sourceId`, `currentSourceId`, `sourceType`, `locationLatitude`, `locationLongitude`, `name`, `group` and `tags` from Clarity, plus `community`, `comarea` (community area number), `ward` and `zip` columns that the pipeline adds through spatial joins against Chicago boundary files (Clarity doesn't provide them).

```
    datasourceId  sourceId currentSourceId  ...               name  group     tags
0      DACZY2913  A3KT6T74        A3KT6T74  ...      Rogers Park 2   None       []
276    DZKWB0839  ANNVFLYT        ANNVFLYT  ...        East Side 2   None  [ComEd]
```

### Other objects

- `chicago-aq/.lock`: a temporary lock file that exists while a run is writing to the bucket, so concurrent runs don't collide. If a run crashes and leaves it behind, delete it manually.
- `chicago-aq/backups/<timestamp>/`: snapshots created by `--backup`.

## Local testing with MinIO

You can test the full pipeline for free against a local [MinIO](https://min.io/) server instead of AWS S3.

1. In `.env`, uncomment `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` and point the pipeline at MinIO using the same values:

   ```
   MINIO_ROOT_USER=minioadmin
   MINIO_ROOT_PASSWORD=minioadmin
   S3_ACCESS_KEY=minioadmin
   S3_SECRET_KEY=minioadmin
   S3_ENDPOINT_URL=http://localhost:9000
   ```

2. Start MinIO. This also creates the bucket and makes it publicly downloadable:

   ```bash
   docker compose up -d
   ```

3. Run any pipeline command from [Running the pipeline](#running-the-pipeline).

The S3 API is served on port 9000. To browse your data, open the MinIO console at http://localhost:9001 and log in with `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD`.

To point a local copy of the [dashboard](https://github.com/healthyregions/chi-air) at MinIO, set `REACT_APP_S3_ENDPOINT_URL=http://localhost:9000` there.

## Production (GitHub Actions)

In production, the pipeline runs on a schedule with GitHub Actions. Each workflow pulls the published Docker image and runs it with the `CLARITY_API_TOKEN`, `S3_ACCESS_KEY` and `S3_SECRET_KEY` repository secrets.

Each workflow also runs the same command for `airnow_aqi airnow_pm25 airnow_no2` in a second step. That step is skipped unless an `AIRNOW_API_KEY` repository secret is configured.

| Workflow | File | Schedule (UTC) | Command |
| --- | --- | --- | --- |
| `recent-hourly` | [`recent.yml`](.github/workflows/recent.yml) | Every 20 minutes, starting at :45 | `--recent` |
| `historical-daily` | [`daily.yml`](.github/workflows/daily.yml) | Daily at 01:30 | `--historical --daily --fetch` |
| `historical-weekly` | [`weekly.yml`](.github/workflows/weekly.yml) | Mondays at 01:30 | `--historical --weekly --fetch` |
| `historical-monthly` | [`monthly.yml`](.github/workflows/monthly.yml) | 1st of each month at 01:30 | `--historical --monthly --fetch` |
| `historical-seasonal` | [`seasonal.yml`](.github/workflows/seasonal.yml) | 1st of March, June, September and December at 01:30 | `--historical --seasonal --fetch` |
| `historical-yearly` | [`yearly.yml`](.github/workflows/yearly.yml) | January 1st at 01:30 | `--historical --yearly --fetch` |

Seasons follow meteorological seasons (by UTC date), and are labeled `YYYY-<season>`:

| Label | Months |
| --- | --- |
| `YYYY-spring` | March – May |
| `YYYY-summer` | June – August |
| `YYYY-autumn` | September – November |
| `YYYY-winter` | December (of the previous year) – February |

December counts toward the following year's winter. For example, December 2026 – February 2027 is `2027-winter`.

### Running a workflow manually

1. Open the [Actions tab](https://github.com/healthyregions/clarity-aq-pipeline/actions).
2. Select a workflow from the list on the left.
3. Click **Run workflow**, choose a branch (usually `main`), then click the green **Run workflow** button.
4. Refresh the page to see the new run, and click it to follow its progress and logs.

### Docker image

The [`docker-build`](.github/workflows/docker.yml) workflow builds the pipeline image (`linux/amd64`):

- On pull requests, it builds and pushes to GHCR (tagged `pr-<number>`) to make sure the image still builds.
- On pushes to `main` that change the image (`Dockerfile`, `environment.yml`, `operations.yml`, `src/`, R scripts), it pushes `ghcr.io/healthyregions/clarity-aq-pipeline:latest` and the same image to AWS ECR (`our-air/clarity-aq-pipeline`).
- On published releases, it adds semantic version tags (e.g. `1.0.0` and `1.0`) in both registries.

## Repository layout

```
.
├── src/                    # Python pipeline (entry point: main.py)
│   ├── clarity.py          #   Clarity API client
│   ├── airnow.py           #   US EPA AirNow API client
│   ├── recent.py           #   Recent Measurements
│   ├── historical.py       #   Historical Measurements reports
│   ├── s3.py               #   S3/MinIO dataset reads, merges, locking, backups
│   ├── utils.py            #   Date ranges, R invocation, dataset merging
│   └── config.py           #   Environment configuration
├── scripts/                # R cleaning and time-averaging scripts
├── operations.yml          # Operation (metric) definitions
├── data-gathering/         # One-off helper for sensor siting spreadsheets (see below)
├── sample-data/            # Sample Clarity export and location GeoJSON
├── .github/workflows/      # Scheduled pipeline runs and Docker image builds
├── Dockerfile              # rocker/tidyverse + micromamba image
├── docker-compose.yml      # `aq` pipeline service + local MinIO
└── environment.yml         # Pinned Python dependencies
```

### `data-gathering/`

A standalone helper used during sensor deployment planning. It fills in the CDOT light pole IDs, addresses and coordinates for priority 1–5 candidate sites in a spreadsheet of EPA grid points, using a light pole master list. It isn't part of the scheduled pipeline.

```bash
cd data-gathering/
cp .env.example .env    # adjust input/output paths under ./data/ if needed
docker compose run --rm gatherdata
```

## Resources

- [Clarity API guide](https://api-guide.clarity.io/)
- [AirNow API documentation](https://docs.airnowapi.org/)
- [Open Air Chicago](https://www.chicago.gov/city/en/depts/cdph/supp_info/Environment/open-air-chicago.html) (Chicago Department of Public Health)
- [Our Air dashboard source](https://github.com/healthyregions/chi-air)
- `sample-data/Clarity_sample_data-40k.csv`: a sample Clarity export in the [csv-wide](https://api-guide.clarity.io/v2/measurements/recent-datasource-measurements/#csv-wide) format, truncated to about 40k rows
