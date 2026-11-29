"""The model list shows both servers and a hybrid option; one failing server does not empty the list."""

import httpx
import pytest
from fastapi import HTTPException

from svaga_platform import runs

LOCAL = "http://localhost:11434/v1"
OPENAI = "https://api.openai.com/v1"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("SVAGA_LLM_BASE_URL", LOCAL)
    monkeypatch.setenv("SVAGA_LLM_MODEL", "svaga-qwen3-coder:30b")
    monkeypatch.setenv("SVAGA_PLANNER_MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("SVAGA_PLANNER_BASE_URL", OPENAI)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("SVAGA_ENABLED_GENERATION_MODELS", raising=False)


def servers(monkeypatch, listing):
    def fake(base):
        value = listing[base]
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(runs, "_server_models", fake)


def rejected():
    req = httpx.Request("GET", OPENAI + "/models")
    return httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))


def test_hybrid_listed_first_and_default(env, monkeypatch):
    servers(monkeypatch, {LOCAL: ["qwen3-coder:30b", "svaga-qwen3-coder:30b"], OPENAI: ["gpt-4o", "gpt-5.4-mini"]})
    default, models, labels, error = runs._generation_catalog()
    hybrid = "hybrid:gpt-5.4-mini+svaga-qwen3-coder:30b"
    assert models == [hybrid, "qwen3-coder:30b", "svaga-qwen3-coder:30b", "gpt-5.4-mini"]  # gpt-4o not offered
    assert default == hybrid and "plans and judges" in labels[hybrid] and error is None


def test_rejected_openai_key_keeps_local_models(env, monkeypatch):
    servers(monkeypatch, {LOCAL: ["svaga-qwen3-coder:30b"], OPENAI: rejected()})
    default, models, labels, error = runs._generation_catalog()
    assert models == ["svaga-qwen3-coder:30b"] and default == "svaga-qwen3-coder:30b" and labels == {}
    assert "rejected OPENAI_API_KEY" in error


def test_gpt_only_setup_unchanged(monkeypatch):
    monkeypatch.setenv("SVAGA_LLM_BASE_URL", OPENAI)
    monkeypatch.setenv("SVAGA_LLM_MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("SVAGA_ENABLED_GENERATION_MODELS", "gpt-5.4-mini")
    monkeypatch.delenv("SVAGA_PLANNER_MODEL", raising=False)
    servers(monkeypatch, {OPENAI: ["gpt-4o", "gpt-5.4-mini"]})
    assert runs._generation_catalog() == ("gpt-5.4-mini", ["gpt-5.4-mini"], {}, None)


def test_only_server_rejected_gives_readable_503(monkeypatch):
    monkeypatch.setenv("SVAGA_LLM_BASE_URL", OPENAI)
    monkeypatch.delenv("SVAGA_PLANNER_MODEL", raising=False)
    servers(monkeypatch, {OPENAI: rejected()})
    with pytest.raises(HTTPException) as e:
        runs._generation_catalog()
    assert e.value.status_code == 503 and "rejected OPENAI_API_KEY" in e.value.detail


def test_enabled_filter_does_not_hide_hybrid(env, monkeypatch):
    monkeypatch.setenv("SVAGA_ENABLED_GENERATION_MODELS", "gpt-5.4-mini")
    servers(monkeypatch, {LOCAL: ["svaga-qwen3-coder:30b"], OPENAI: ["gpt-5.4-mini"]})
    _, models, _, _ = runs._generation_catalog()
    assert models == ["hybrid:gpt-5.4-mini+svaga-qwen3-coder:30b", "gpt-5.4-mini"]
