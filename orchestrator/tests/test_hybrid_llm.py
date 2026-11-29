"""Hybrid model routing used by the UI: planning agents on one model, builders on another."""

import httpx
import pytest

from svaga_orch import llm as L


@pytest.fixture
def hybrid_env(monkeypatch):
    monkeypatch.setenv("SVAGA_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("SVAGA_LLM_MODEL", "svaga-qwen3-coder:30b")
    monkeypatch.setenv("SVAGA_PLANNER_MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("SVAGA_PLANNER_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("SVAGA_PLANNER_AGENTS", raising=False)


def test_parse_hybrid():
    assert L.parse_hybrid("hybrid:gpt-5.4-mini+svaga-qwen3-coder:30b") == ("gpt-5.4-mini", "svaga-qwen3-coder:30b")
    assert L.parse_hybrid(L.hybrid_name("a", "b")) == ("a", "b")
    for name in (None, "", "gpt-5.4-mini", "hybrid:", "hybrid:a+", "hybrid:+b"):
        assert L.parse_hybrid(name) is None


def test_hybrid_routes_planners_to_gpt_and_builders_to_local(hybrid_env):
    client = L.llm_for_model("hybrid:gpt-5.4-mini+svaga-qwen3-coder:30b")
    assert isinstance(client, L.AgentRoutedLLM)
    assert (client.default.model, client.default.base_url) == ("svaga-qwen3-coder:30b", "http://localhost:11434/v1")
    for agent in ("architect", "test_writer", "failure_judge"):
        r = client.routes[agent]
        assert (r.model, r.base_url, r.api_key) == ("gpt-5.4-mini", "https://api.openai.com/v1", "sk-test")
    assert "backend" not in client.routes and "frontend" not in client.routes


def test_plain_models_go_to_their_own_server(hybrid_env):
    gpt = L.llm_for_model("gpt-5.4-mini")
    assert gpt.base_url == "https://api.openai.com/v1"
    local = L.llm_for_model("svaga-qwen3-coder:30b")
    assert local.base_url == "http://localhost:11434/v1"


def test_llm_from_env_unchanged(hybrid_env):
    client = L.llm_from_env()
    assert client.default.model == "svaga-qwen3-coder:30b"
    assert client.routes["architect"].model == "gpt-5.4-mini"


def test_key_quotes_and_spaces_are_ignored(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "  'sk-abc'  ")
    assert L.provider_api_key("https://api.openai.com/v1") == "sk-abc"


def test_rejected_key_is_explained():
    req = httpx.Request("GET", "https://api.openai.com/v1/models")
    e = httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))
    assert "rejected OPENAI_API_KEY" in L.explain_http_error("https://api.openai.com/v1", e)
    e = httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, request=req))
    assert "quota" in L.explain_http_error("https://api.openai.com/v1", e)
    assert "Ollama" in L.explain_http_error("http://localhost:11434/v1", httpx.ConnectError("refused"))
