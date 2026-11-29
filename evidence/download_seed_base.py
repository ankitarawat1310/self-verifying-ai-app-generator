import concurrent.futures, hashlib, json, time
from pathlib import Path
import requests
repo = 'ByteDance-Seed/Seed-Coder-8B-Instruct'
rev = '1c5af72afa21c22c9272a0b60a3a404195e88fcd'
root = Path.home()/'.cache/huggingface/hub/models--ByteDance-Seed--Seed-Coder-8B-Instruct/snapshots'/rev
root.mkdir(parents=True, exist_ok=True)
r = requests.get(f'https://huggingface.co/api/models/{repo}/revision/{rev}',params={'blobs':'true'},timeout=30); r.raise_for_status()
info = r.json()
files = [x for x in info['siblings'] if x['rfilename'].endswith(('.safetensors','.json','.jinja')) and '/' not in x['rfilename']]
def download(meta):
    name=meta['rfilename']; path=root/name
    if path.exists() and path.stat().st_size == meta.get('size'): return name
    part=path.with_suffix(path.suffix+'.part')
    for attempt in range(4):
        try:
            start=part.stat().st_size if part.exists() else 0
            headers={'Range':f'bytes={start}-'} if start else {}
            with requests.get(f'https://huggingface.co/{repo}/resolve/{rev}/{name}',headers=headers,stream=True,timeout=(20,60)) as r:
                r.raise_for_status()
                if start and r.status_code != 206: start=0
                last=time.time()
                with part.open('ab' if start else 'wb') as out:
                    for chunk in r.iter_content(1024*1024):
                        out.write(chunk); start+=len(chunk)
                        if time.time()-last>25:
                            print(f'{name}: {start/1e9:.2f}/{meta.get("size",0)/1e9:.2f} GB',flush=True);last=time.time()
            assert part.stat().st_size==meta['size'], 'size mismatch'
            if meta.get('lfs',{}).get('sha256'):
                with part.open('rb') as f: digest=hashlib.file_digest(f,'sha256').hexdigest()
                assert digest==meta['lfs']['sha256'], 'SHA256 mismatch'
            part.replace(path)
            print(f'{name}: verified',flush=True)
            return name
        except Exception as e:
            print(f'{name}: attempt {attempt+1} {type(e).__name__}',flush=True)
            if attempt==3: raise
            time.sleep(2)
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    list(pool.map(download,files))
Path('evidence/seed-v2-base-manifest.json').write_text(json.dumps({'repo':repo,'revision':rev,'files':files},indent=2),encoding='utf-8')
print('Base snapshot verified',flush=True)