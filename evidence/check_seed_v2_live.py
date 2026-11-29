"""Live Seed v2 smoke checks. Calls the repair API; no generation/fallback model."""
import ast
import os
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for sub in ('contracts', 'orchestrator', 'ml/repair_api'):
    sys.path.insert(0, str(ROOT / sub))
from fastapi import APIRouter, FastAPI, status
from fastapi.testclient import TestClient
from svaga_contracts import RepairRequest, FailureEvidence
from svaga_orch.repair_client import HttpRepairClient
from svaga_orch import agents, pregate_repair, localize
from svaga_orch.parsing import parse_files
from svaga_orch.fixtures.inventory import RESPONSES

OUT = ROOT / 'evidence/seed-v2-live-check'
OUT.mkdir(parents=True, exist_ok=True)
class RecordingClient(HttpRepairClient):
    def repair(self, req):
        name = req.run_id.replace('/', '_')
        (OUT / (name + '-request.json')).write_text(req.model_dump_json(indent=2), encoding='utf-8')
        resp = super().repair(req)
        (OUT / (name + '-response.json')).write_text(resp.model_dump_json(indent=2), encoding='utf-8')
        assert resp.model.removesuffix(':latest') == 'svaga-repair-seed-v2', resp.model
        assert not resp.check_permitted(req)
        return resp
client = RecordingClient(os.environ.get('SVAGA_V2_CHECK_URL', 'http://127.0.0.1:8100'), model='svaga-repair-seed-v2')
results = []

def check_status():
    key = 'backend/app/routes.py (function create_items)'
    source = '@router.post("/api/items", status_code=200)\ndef create_items(body: dict) -> dict:\n    return repository.create_item(body)\n'
    req = RepairRequest(run_id='status-code', contract_sha256='smoke', snapshot_hash='smoke', language='python', permitted_paths=[key, 'backend/app/routes.py'], files={key:source}, context_files={'backend/app/routes.py (imports)': 'from fastapi import APIRouter, status\nfrom . import repository\nrouter = APIRouter()'}, failure=FailureEvidence(check='api_tests', failing_tests=['test_create_item_returns_201'], log_excerpt='Issue report:\nPOST /api/items with valid name and quantity must create an item and return HTTP 201. It returns HTTP 200. AssertionError: assert 200 == 201'), remaining_budget=1)
    response = client.repair(req)
    patched = localize.apply_repair(lambda _:source, response.files, [key])['backend/app/routes.py']
    assert patched != source
    def app_for(code):
        scope = {'router': APIRouter(), 'repository':SimpleNamespace(create_item=lambda body:{'id':1, **body}), 'status':status}
        exec(compile(code, '<repaired-route>', 'exec'), scope)
        app = FastAPI(); app.include_router(scope['router'])
        return TestClient(app)
    assert app_for(source).post('/api/items', json={'name':'Monitor','quantity':5}).status_code == 200
    result = app_for(patched).post('/api/items', json={'name':'Monitor','quantity':5})
    assert result.status_code == 201, result.status_code
    assert result.json() == {'id':1, 'name':'Monitor', 'quantity':5}
    return {'before_status':200,'after_status':201,'model':response.model}

def check_sql():
    files = parse_files(RESPONSES['database_agent'][0])
    source = files['backend/app/repository.py']
    _, a, b = localize.function_source(source, 'update_item')
    broken = 'def update_item(id: int, data: dict) -> dict | None:\n    with get_conn() as conn:\n        return conn.execute("UPDATE items SET name = %(name)s, quantity = %(quantity)s WHERE id = %s RETURNING *", (id,) + tuple(data.values())).fetchone()\n'
    files['backend/app/repository.py'] = '\n'.join(source.splitlines()[:a-1] + broken.rstrip().splitlines() + source.splitlines()[b:]) + '\n'
    text = 'RATIONALE: SQL regression.\n\n' + '\n\n'.join(f'### FILE: {p}\n```\n{s.rstrip()}\n```' for p,s in files.items())
    try:
        agents.check_repository(files['backend/app/repository.py'])
    except ValueError as e:
        reason = str(e)
    else:
        raise AssertionError('Broken SQL unexpectedly passed')
    attempt = pregate_repair.attempt(client, 'database_agent', text, reason, run_id='sql-placeholders', contract_sha256='smoke')
    assert attempt.text, attempt.error
    patched = parse_files(attempt.text)
    agents.check_repository(patched['backend/app/repository.py'])
    assert patched['backend/migrations/002_seed.sql'] == files['backend/migrations/002_seed.sql']
    ast.parse(patched['backend/app/repository.py'])
    import psycopg
    from psycopg.rows import dict_row
    from dotenv import dotenv_values
    from contextlib import contextmanager
    # A connection-local temporary table; no application tables or saved runs are modified.
    with psycopg.connect(dotenv_values(ROOT/'.env')['SVAGA_DATABASE_URL'], row_factory=dict_row) as conn:
        conn.execute('CREATE TEMP TABLE items (id integer PRIMARY KEY, name text, quantity integer)')
        conn.execute('INSERT INTO items VALUES (7, %s, %s)', ('Before', 1))
        @contextmanager
        def get_conn():
            yield conn
        scope = {'get_conn':get_conn}
        function = localize.function_source(patched['backend/app/repository.py'], 'update_item')[0]
        exec(compile(function, '<repaired-sql>', 'exec'), scope)
        result = scope['update_item'](7, {'name':'After', 'quantity':19})
        assert result == {'id':7, 'name':'After', 'quantity':19}, result
        assert conn.execute('SELECT * FROM items WHERE id=7').fetchone() == result
        conn.rollback()
    return {'before':'pre-gate rejected', 'after':'pre-gate and PostgreSQL update passed', 'model':attempt.model}

for name, fn in [('status-code', check_status), ('sql-placeholders', check_sql)]:
    start = time.time()
    try:
        row = {'case':name,'passed':True,**fn()}
    except Exception as exc:
        row = {'case':name,'passed':False,'error':str(exc)}
    row['seconds'] = round(time.time()-start,1)
    results.append(row)
    print(json.dumps(row), flush=True)
    (OUT / 'summary.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
sys.exit(0 if all(r['passed'] for r in results) else 1)