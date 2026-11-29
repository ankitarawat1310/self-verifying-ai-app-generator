import time,json
from pathlib import Path
import httpx
from dotenv import dotenv_values
cfg=dotenv_values('.env')
base='http://127.0.0.1:8000'
run='cb153a84-5bc1-4cbd-89fb-3e4f84df18eb'
with httpx.Client(base_url=base,timeout=30) as c:
    for _ in range(20):
        try:
            if c.get('/health').is_success: break
        except httpx.HTTPError: pass
        time.sleep(1)
    a=c.post('/auth/login',json={'email':cfg['SVAGA_ADMIN_EMAIL'],'password':cfg['SVAGA_ADMIN_PASSWORD']})
    a.raise_for_status()
    p=c.post(f'/runs/{run}/preview');p.raise_for_status(); print(p.json(),flush=True)
    for _ in range(90):
        p=c.get(f'/runs/{run}/preview');p.raise_for_status();data=p.json()
        if data['status'] != 'starting': break
        time.sleep(2)
    print(json.dumps(data),flush=True)
    if data['status']=='running':
        page=httpx.get(data['url'],timeout=20)
        print('Page HTTP',page.status_code, 'Equipment' in page.text,flush=True)
        print('API health',httpx.get(data['url']+'api/health',timeout=20).json(),flush=True)
    Path('evidence/preview-smoke.json').write_text(json.dumps(data,indent=2),encoding='utf-8')
