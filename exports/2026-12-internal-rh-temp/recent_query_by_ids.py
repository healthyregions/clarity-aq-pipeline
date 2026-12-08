import json, sys, urllib.request, gzip
from datetime import datetime, timedelta, UTC
env = {}
for line in open(sys.argv[1]):
    line=line.strip()
    if line and not line.startswith('#') and '=' in line:
        k,v=line.split('=',1); env[k]=v.strip().strip('"\'')
ids=sys.argv[3].split(','); freq=sys.argv[4]; hours=int(sys.argv[5])
body={'org': env.get('CLARITY_ORG_NAME') or 'cityof58A9','datasourceIds': ids,'outputFrequency': freq,'format':'csv-wide',
      'startTime': (datetime.now(UTC)-timedelta(hours=hours)).strftime('%Y-%m-%dT%H:%M:%S.000Z')}
if len(sys.argv)>6: body['metricSelect']=sys.argv[6]
print('Query:', body, file=sys.stderr)
req=urllib.request.Request('https://clarity-data-api.clarity.io/v2/recent-datasource-measurements-query', data=json.dumps(body).encode(), method='POST',
    headers={'Content-Type':'application/json','Accept':'application/json','Accept-Encoding':'gzip','x-api-key':env['CLARITY_API_KEY']})
try: r=urllib.request.urlopen(req, timeout=300)
except urllib.error.HTTPError as e: print('HTTP',e.code,e.read()[:2000],file=sys.stderr); sys.exit(1)
raw=r.read()
if r.headers.get('Content-Encoding')=='gzip': raw=gzip.decompress(raw)
open(sys.argv[2],'wb').write(raw); print('wrote',len(raw),file=sys.stderr)
