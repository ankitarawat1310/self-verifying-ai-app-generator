"""Seed v2 training set (ml/training/build_svaga_set.py) and its metric (repair_eval.svaga_check)."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "training"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "orchestrator"))

import build_svaga_set as b  # noqa: E402

from svaga_ml.repair_eval import reference_function, svaga_check  # noqa: E402
from svaga_orch.fixtures.inventory import RESPONSES  # noqa: E402
from svaga_orch.parsing import parse_files  # noqa: E402

GOOD = parse_files(RESPONSES["database_agent"][0])


def _broken_answer() -> str:
    """The recorded answer the generator gave in batch 10: an UPDATE mixing %(name)s and %s."""
    import re

    repo = GOOD["backend/app/repository.py"]
    sql = next(m.group(1) for m in re.finditer(r'"(UPDATE [^"]+)"', repo))
    broken = repo.replace(sql, b.mix_placeholders(sql), 1)
    files = {**GOOD, "backend/app/repository.py": broken}
    return "RATIONALE: r.\n\n" + "\n\n".join(f"### FILE: {k}\n```\n{v.rstrip()}\n```" for k, v in files.items())


def _run(root: Path, batch: str, name: str, *, with_rejection: bool) -> None:
    run = root / batch / "fsb-1" / name
    (run / "app/backend/app").mkdir(parents=True)
    (run / "llm").mkdir()
    (run / "app/backend/app/repository.py").write_text(GOOD["backend/app/repository.py"])
    gate = {"stage": "gate", "status": "succeeded", "detail": {"checks": [{"name": "contract", "passed": True}]}}
    (run / "events.jsonl").write_text(json.dumps(gate) + "\n" + json.dumps({"stage": "done", "status": "succeeded"}) + "\n")
    if with_rejection:
        (run / "llm/004-database_agent.json").write_text(json.dumps({"answer": _broken_answer()}))


def _swe(root: Path) -> Path:
    gold = root / "swe"
    gold.mkdir()
    row = {"instance_id": "x.func_basic__1", "repo": "r", "strategy": "func_basic", "split": "train", "system": "s",
           "prompt": "p", "target": "RATIONALE: r\n\n### FILE: a.py (function f)\n```python\ndef f():\n    return 1\n```\n"}
    for split in ("train", "val"):
        (gold / f"gold_{split}.jsonl").write_text("".join(json.dumps({**row, "instance_id": f"x{i}"}) + "\n"
                                                          for i in range(30)))
    return gold


def test_placeholder_bug_is_made_like_the_generator_does():
    assert b.mix_placeholders("UPDATE t SET a = %s, b = %s WHERE id = %s") == \
        "UPDATE t SET a = %(a)s, b = %(b)s WHERE id = %s"
    assert b.mix_placeholders("INSERT INTO t (a, b) VALUES (%s, %s) RETURNING *") == \
        "INSERT INTO t (a, b) VALUES (%(a)s, %s) RETURNING *"
    assert b.mix_placeholders("SELECT * FROM t WHERE id = %s") is None


def test_build_splits_by_batch_and_uses_gate_passed_answers(tmp_path):
    runs = tmp_path / "runs"
    _run(runs, "batch-10-local", "run-1", with_rejection=True)
    _run(runs, "batch-12-A", "run-1", with_rejection=True)
    m = b.build(runs, _swe(tmp_path), tmp_path / "out", {"batch-12-A"}, 0.3, 0.0, 4, 17)
    rows = {s: [json.loads(x) for x in (tmp_path / f"out/gold_{s}.jsonl").read_text().splitlines()]
            for s in ("train", "val", "test_natural", "test_sql")}
    assert {r["repo"].split("/")[0] for r in rows["test_natural"] + rows["test_sql"]} == {"batch-12-A"}
    assert all(not r["repo"].startswith("batch-12-A") for r in rows["train"] + rows["val"])
    natural = [r for r in rows["train"] if r["strategy"] == "svaga_pregate_natural"]
    assert natural and "## Failed check: pre_gate" in natural[0]["prompt"]
    assert "= %(name)s" in natural[0]["prompt"] and "%(" not in reference_function(natural[0])
    assert svaga_check(reference_function(natural[0]))
    assert any(r["strategy"] == "swe:func_basic" for r in rows["train"])
    assert m["splits"]["test_sql"]["examples"] >= 1 and m["manifest_sha256"]


def test_metric_rejects_v1_style_answers():
    """Seed v1 reordered the arguments and left the mixed placeholders (pregate-replay, batch 10)."""
    v1 = ('def update_stock(id, data):\n    with get_conn() as conn:\n        return conn.execute(\n'
          '            "UPDATE stocks SET code=%(code)s, name=%(name)s WHERE id=%s RETURNING *",\n'
          '            (data["code"], data["name"], id)).fetchone()\n')
    fixed = v1.replace("%(code)s", "%s").replace("%(name)s", "%s")
    short = fixed.replace('(data["code"], data["name"], id)', '(data["code"], id)')
    assert not svaga_check(v1) and svaga_check(fixed) and not svaga_check(short)


def test_promote_registers_the_run_and_keeps_the_previous_winner(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "training" / "kit"))
    import promote_model as pm

    ad = tmp_path / "adapters/seed-coder-8b-v2"
    ad.mkdir(parents=True)
    (ad / "run.json").write_text(json.dumps({"candidate": "seed-coder-8b", "mlflow_run_id": "r2",
                                             "init_adapter": "adapters/seed-coder-8b/adapter-epoch1"}))
    ev = tmp_path / "results/seed-v2/summary.json"
    ev.parent.mkdir(parents=True)
    ev.write_text(json.dumps({"label": "seed-v2", "n": 15, "check_pass_rate": 1.0}))
    winner = tmp_path / "winner.json"
    winner.write_text(json.dumps({"winner": "seed-coder-8b", "served_as": "svaga-repair-seed"}))

    class Client:
        def __init__(self):
            self.calls = []

        def __getattr__(self, name):
            def call(*a, **k):
                self.calls.append((name, a, k))
                return type("MV", (), {"version": "2"})() if name == "create_model_version" else None
            return call

    c = Client()
    rec = pm.promote(c, ad, "svaga-repair-seed-v2", [ev])
    pm.update_winner(winner, rec, [ev], ad)
    names = [n for n, _, _ in c.calls]
    assert ("set_registered_model_alias", ("svaga-repair", "champion", "2"), {}) in c.calls
    assert "log_artifact" in names and ("log_metric", ("r2", "seed-v2__check_pass_rate", 1.0), {}) in c.calls
    w = json.loads(winner.read_text())
    assert w["served_as"] == "svaga-repair-seed-v2" and w["previous"]["served_as"] == "svaga-repair-seed"
    assert w["registered"]["version"] == "2"
