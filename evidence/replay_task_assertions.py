from pathlib import Path
import shutil,json
from svaga_orch.gate import DockerGateRunner
r=Path.cwd(); out=r/'evidence/task-assertion-replay-inner-text'; app=out/'app'
shutil.copytree(r/'runs/c5d1cefe-6bd3-48ff-a66e-471d8e3cc64f/app',app,dirs_exist_ok=True)
p=app/'tests/test_ui_smoke.py';s=p.read_text(encoding='utf-8')
s=s.replace('expect(page.get_by_test_id("tasks-list").inner_text()).to_equal(baseline)','expect(page.get_by_test_id("tasks-list")).to_have_text(baseline, use_inner_text=True)')
p.write_text(s,encoding='utf-8')
result=DockerGateRunner().run(app)
(out/'result.json').write_text(json.dumps(result.summary(),indent=2),encoding='utf-8')
(out/'logs.json').write_text(json.dumps(result.logs,indent=2),encoding='utf-8')
print(json.dumps(result.summary(),indent=2),flush=True)
