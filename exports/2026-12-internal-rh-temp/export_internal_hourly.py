"""One-time export: hourly internal temperature + RH for every Clarity node, Sep 1 2025 - Sep 1 2026 23:59 UTC.

Uses ONE historical report request (Clarity allows 30/day). The report ID is saved to a state file the moment it is
created, so re-running the script resumes polling that report instead of requesting a new one.

Outputs go to ./data/ next to this script (git-ignored).

Usage (with SSL_CERT_FILE=/etc/ssl/cert.pem on python.org Python builds):
  python export_internal_hourly.py --env PATH/.env --dry-run         # print the request body, send nothing
  python export_internal_hourly.py --env PATH/.env --submit          # create the report (uses 1 of 30/day), then poll
  python export_internal_hourly.py --env PATH/.env                   # resume: poll + download the saved report
  python export_internal_hourly.py --env PATH/.env --process-only F  # build the parquet from already-downloaded CSV(s)
"""
import argparse, glob, gzip, json, os, sys, time, urllib.error, urllib.request
from datetime import datetime, UTC

import pandas as pd

HOST = 'https://clarity-data-api.clarity.io/v2'
START, END = '2025-09-01T00:00:00.000Z', '2026-09-02T00:00:00.000Z'  # endTime is exclusive -> through Sep 1 23:59
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')  # git-ignored
STATE = os.path.join(HERE, 'export_state.json')
RAW_DIR = os.path.join(HERE, 'export_raw')
OUT = os.path.join(HERE, 'clarity_internal_hourly_2025-09-01_2026-09-01.parquet')
POLL_SECONDS, MAX_WAIT_SECONDS = 60, 3 * 3600


def load_env(path):
    env = {}
    for line in open(path):
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            env[k] = v.strip().strip('"\'')
    return env


def api(env, method, path, body=None):
    req = urllib.request.Request(HOST + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                                          'Accept-Encoding': 'gzip', 'x-api-key': env['CLARITY_API_KEY']})
    try:
        r = urllib.request.urlopen(req, timeout=300)
    except urllib.error.HTTPError as e:
        text = e.read()[:2000]
        if e.code == 429:
            sys.exit(f'HTTP 429: daily report limit reached. Not retrying. The limit resets at UTC midnight. {text!r}')
        sys.exit(f'HTTP {e.code} on {method} {path}: {text!r}')
    raw = r.read()
    if r.headers.get('Content-Encoding') == 'gzip':
        raw = gzip.decompress(raw)
    return json.loads(raw)


def request_body(org):
    return {'org': org, 'report': 'datasource-measurements', 'allDatasources': True, 'outputFrequency': 'hour',
            'format': 'csv-wide', 'startTime': START, 'endTime': END, 'metricSelect': 'only + :internal',
            'qcAssessment': True, 'qcFlags': True}


def save_state(state):
    with open(STATE, 'w') as f:
        json.dump(state, f, indent=2)


def poll(env, report_id):
    waited = 0
    while True:
        rep = api(env, 'GET', f'/report-request/{report_id}')
        status, msg = rep.get('reportStatus'), rep.get('message')
        print(f'[{datetime.now(UTC):%H:%M:%S}Z] {report_id}: {status} / {msg} (waited {waited // 60} min)', flush=True)
        if status == 'succeeded' and rep.get('urls'):
            return rep
        if status == 'failed':
            sys.exit(f'Report failed: {json.dumps(rep)[:2000]}')
        if waited >= MAX_WAIT_SECONDS:
            sys.exit(f'Still not ready after {waited // 60} min. Re-run without --submit later to keep polling the same report.')
        time.sleep(POLL_SECONDS)
        waited += POLL_SECONDS


def download(rep):
    os.makedirs(RAW_DIR, exist_ok=True)
    paths = []
    for i, url in enumerate(rep['urls']):
        path = os.path.join(RAW_DIR, f'{rep["reportId"]}_{i}.csv.gz')
        print(f'Downloading part {i + 1}/{len(rep["urls"])} -> {path}', flush=True)
        with urllib.request.urlopen(url, timeout=1800) as r, open(path, 'wb') as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        paths.append(path)
    return paths


def process(env, csv_paths):
    org = env.get('CLARITY_ORG_NAME') or 'cityof58A9'
    datasources = api(env, 'GET', f'/datasources?org={org}')['datasources']
    names = pd.json_normalize(datasources)[['datasourceId', 'orgAnnotations.name']].rename(
        columns={'orgAnnotations.name': 'name'})

    df = pd.concat([pd.read_csv(p, dtype={c: 'string' for c in ('datasourceId', 'sourceId', 'sourceType',
                                                               'outputFrequency')},
                                low_memory=False) for p in csv_paths], ignore_index=True)
    n_all, ref = len(df), df.loc[df['sourceType'] != 'CLARITY_NODE', 'datasourceId'].nunique()
    df = df[df['sourceType'] == 'CLARITY_NODE'].copy()  # reference sites have no internal metrics

    time_cols = [c for c in ('startOfPeriod', 'endOfPeriod', 'time') if c in df.columns]
    print(f'Time columns in report: {time_cols}')
    for c in time_cols:
        df[c] = pd.to_datetime(df[c], utc=True)
    for c in df.columns:
        if c.endswith(('.qcAssessment', '.qcFlags', '.status')):
            df[c] = df[c].astype('string')
        elif c.endswith(('.raw', '.value')):
            df[c] = pd.to_numeric(df[c], errors='coerce')

    df = df.merge(names, on='datasourceId', how='left')
    df['isCollocation'] = df['name'].fillna('').str.contains('Collocation', case=False)
    front = ['datasourceId', 'sourceId', 'name', 'isCollocation', 'sourceType', 'outputFrequency',
             'startOfPeriod', 'endOfPeriod', 'time', 'locationLatitude', 'locationLongitude']
    front = [c for c in front if c in df.columns]
    df = df[front + [c for c in df.columns if c not in front]].sort_values(['datasourceId', time_cols[0]])
    df.to_parquet(OUT, index=False)

    hours = df.groupby('datasourceId').size()
    print(f'\nRows downloaded: {n_all:,}; reference-site datasources dropped: {ref}')
    print(f'Wrote {OUT}\n  rows: {len(df):,}  nodes: {df["datasourceId"].nunique()}  '
          f'collocation nodes: {df.loc[df.isCollocation, "datasourceId"].nunique()}  '
          f'hotswap nodes: {df.loc[df["name"].fillna("").str.startswith("Hotswap"), "datasourceId"].nunique()}')
    print(f'  period: {df[time_cols[0]].min()} -> {df[time_cols[0]].max()}')
    print(f'  hours per node: min {hours.min()}, median {int(hours.median())}, max {hours.max()}')
    print(f'  nodes missing a name: {df.loc[df.name.isna(), "datasourceId"].nunique()}')
    for c in [c for c in df.columns if c.endswith('.value')]:
        print(f'  {c}: {df[c].notna().sum():,} non-empty')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--env', required=True)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--submit', action='store_true', help='create a NEW report (uses 1 of 30/day)')
    ap.add_argument('--process-only', nargs='+')
    a = ap.parse_args()
    env = load_env(a.env)
    body = request_body(env.get('CLARITY_ORG_NAME') or 'cityof58A9')

    if a.dry_run:
        print(json.dumps(body, indent=2))
        return
    if a.process_only:
        return process(env, a.process_only)

    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    if a.submit:
        if state.get('reportId'):
            sys.exit(f'A report already exists ({state["reportId"]}); not creating another. Re-run without --submit.')
        rep = api(env, 'POST', '/report-requests', body)
        state = {'reportId': rep['reportId'], 'createdAt': datetime.now(UTC).isoformat(), 'request': body}
        save_state(state)
        print(f'Created report {rep["reportId"]} (saved to {STATE})')
    elif not state.get('reportId'):
        sys.exit('No saved report. Use --dry-run to inspect, or --submit to create one.')

    rep = poll(env, state['reportId'])
    paths = download(rep)
    process(env, paths)


if __name__ == '__main__':
    main()
