import json, sys, urllib.request, gzip
env = {}
for line in open(sys.argv[1]):
    line=line.strip()
    if line and not line.startswith('#') and '=' in line:
        k,v=line.split('=',1); env[k]=v.strip().strip('"\'')
org = env.get('CLARITY_ORG_NAME') or 'cityof58A9'
req = urllib.request.Request(f'https://clarity-data-api.clarity.io/v2/datasources?org={org}',
    headers={'Accept':'application/json','Accept-Encoding':'gzip','x-api-key':env['CLARITY_API_KEY']})
r = urllib.request.urlopen(req, timeout=120); raw=r.read()
if r.headers.get('Content-Encoding')=='gzip': raw=gzip.decompress(raw)
open(sys.argv[2],'wb').write(raw)
