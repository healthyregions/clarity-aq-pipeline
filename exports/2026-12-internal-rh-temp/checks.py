"""Re-runs the checks behind the findings in the research-team questions PDF and the export summary.

Reads only local files in ./data (no API calls). Usage: python checks.py
"""
import collections, csv, json, os

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
SNAPSHOT = os.path.join(HERE, '..', '..', 'sample-data', 'static.geojson')  # Nov 2025 network snapshot
R, T = 'relHumidInternal1HourMean', 'temperatureInternal1HourMean'


def rows(name):
    return list(csv.DictReader(open(os.path.join(DATA, name))))


ds = {x['datasourceId']: x for x in json.load(open(os.path.join(DATA, 'datasources.json')))['datasources']}
name = lambda i: ds[i]['orgAnnotations']['name'] if i in ds else '?'

print('== 1. 24-hour recent query (internal RH + temperature) ==')
r24 = rows('clarity_internal_rh_temp_24h.csv')
active = {r['datasourceId'] for r in r24}
hours = collections.Counter(r['datasourceId'] for r in r24)
print(f'rows {len(r24)}, nodes {len(active)}, source types {dict(collections.Counter(r["sourceType"] for r in r24))}')
print('nodes with gaps:', {name(i): h for i, h in hours.items() if h < max(hours.values())})

print('\n== 2. Datasource list vs. nodes reporting ==')
print('datasources:', len(ds), dict(collections.Counter(x['sourceType'] for x in ds.values())))
print('nodes with a device assigned:', sum(1 for x in ds.values() if x['sourceType'] == 'CLARITY_NODE' and x['currentSourceId']))
print('device assigned but silent:', sorted(name(i) for i, x in ds.items() if x['currentSourceId'] and i not in active))

snap = {f['properties']['datasourceId'] for f in json.load(open(SNAPSHOT))['features']}
print(f'\nNov 2025 snapshot: {len(snap)} datasources')
print('in snapshot, not reporting now:', sorted(name(i) for i in snap - active))
print('reporting now, not in snapshot:', sorted(name(i) for i in active - snap))

print('\n== 3. Wind-tagged nodes, all metrics ==')
for f in ('wind_nodes_24h_all_metrics.csv', 'wind_nodes_14d_all_metrics.csv'):
    w = rows(f)
    cols = sorted({c.rsplit('.', 1)[0] for c in w[0] if c.endswith('.value')})
    filled = [c for c in cols if any(r[c + '.raw'] or r[c + '.value'] for r in w)]
    print(f'{f}: {len(w)} rows from {sorted(name(i) for i in {r["datasourceId"] for r in w})}')
    print('  metrics with any data:', filled)

print('\n== 4. Year-long export ==')
d = pd.read_parquet(os.path.join(DATA, 'clarity_internal_hourly_2025-09-01_2026-09-01.parquet'))
print(f'rows {len(d):,}, nodes {d.datasourceId.nunique()}, period {d.startOfPeriod.min()} -> {d.startOfPeriod.max()}')
print('duplicate node-hours:', d.duplicated(['datasourceId', 'startOfPeriod']).sum())
print('status:', d[R + '.status'].value_counts(dropna=False).to_dict())
print('RH range:', d[R + '.value'].agg(['min', 'median', 'max']).round(2).to_dict())
print('temperature range:', d[T + '.value'].agg(['min', 'median', 'max']).round(2).to_dict())
print('nodes with >1 sourceId:', (d.groupby('datasourceId').sourceId.nunique() > 1).sum(),
      '| with >1 location:', (d.groupby('datasourceId')[['locationLatitude', 'locationLongitude']].nunique().max(axis=1) > 1).sum())
print('nodes per month:', d.groupby(d.startOfPeriod.dt.strftime('%Y-%m')).datasourceId.nunique().to_dict())
test_like = d[d.name.str.contains('Bench|TEST|Unnamed|Hotswap', case=False, na=False)]
print('test/spare-like nodes:', test_like.groupby('name').startOfPeriod.agg(['size', 'min', 'max']).to_string())
