"""Pause-after-epoch bookkeeping and the status table (no GPU needed)."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1] / "training"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


train = load("train_repair", ROOT / "train_repair.py")
status = load("kit_status", ROOT / "kit" / "status.py")


def test_latest_checkpoint_and_progress(tmp_path):
    ck = tmp_path / "checkpoints"
    for n in (200, 500, 1000):
        (ck / f"checkpoint-{n}").mkdir(parents=True)
    (ck / "checkpoint-tmp").mkdir()
    assert train.latest_checkpoint(ck).name == "checkpoint-1000"
    assert train.latest_checkpoint(tmp_path / "none") is None
    train.write_progress(tmp_path, {"status": "running"})
    assert train.read_progress(tmp_path) == {"status": "running"}


def test_epoch_callback_pauses_after_epoch_one(tmp_path):
    pytest.importorskip("transformers")
    progress = {"epochs_planned": 2, "epochs_completed": 0, "status": "running"}
    saved = []
    cb = train.epoch_callback(tmp_path, progress, 1, lambda folder: saved.append(folder.name))
    control = SimpleNamespace(should_save=False, should_training_stop=False)
    cb.on_epoch_begin(None, SimpleNamespace(epoch=0.0), control)
    cb.on_epoch_end(None, SimpleNamespace(epoch=1.0), control)
    assert control.should_save and control.should_training_stop
    assert saved == ["adapter-epoch1"] and progress["status"] == "paused after epoch 1"
    assert json.loads((tmp_path / "progress.json").read_text())["epochs_completed"] == 1
    # continuing: epoch 2 is the last planned one, so it does not pause
    control = SimpleNamespace(should_save=False, should_training_stop=False)
    cb2 = train.epoch_callback(tmp_path, progress, 2, lambda folder: saved.append(folder.name))
    cb2.on_epoch_begin(None, SimpleNamespace(epoch=1.0), control)
    cb2.on_epoch_end(None, SimpleNamespace(epoch=2.0), control)
    assert not control.should_training_stop and saved[-1] == "adapter-epoch2"


def test_status_table(tmp_path):
    d = tmp_path / "qwen2.5-coder-7b"
    d.mkdir()
    (d / "progress.json").write_text(json.dumps({"status": "paused after epoch 1", "epochs_completed": 1,
                                                 "epochs_planned": 2, "epoch_seconds": {"1": 19800},
                                                 "eval_loss": 0.4123, "gpu_hours": 5.6}))
    r = {x["model"]: x for x in status.rows(tmp_path)}
    assert r["qwen2.5-coder-7b"]["epoch1_h"] == 5.5 and r["qwen2.5-coder-7b"]["next_epoch_h"] == 5.5
    assert r["llama-3.1-8b"]["status"] == "not started"


def test_balanced_sample_evens_out_bug_types():
    rows = ([{"instance_id": f"b{i}", "strategy": "func_basic"} for i in range(600)]
            + [{"instance_id": f"c{i}", "strategy": "func_pm_remove_cond"} for i in range(150)]
            + [{"instance_id": f"o{i}", "strategy": "func_pm_op_swap"} for i in range(20)])
    out = train.balanced_sample(rows, 300, seed=17)
    from collections import Counter

    c = Counter(r["strategy"] for r in out)
    assert len(out) == 300 and c["func_pm_op_swap"] == 20 and c["func_pm_remove_cond"] == 140 and c["func_basic"] == 140
    assert train.balanced_sample(rows, 300, seed=17) == out  # same subset for every model
