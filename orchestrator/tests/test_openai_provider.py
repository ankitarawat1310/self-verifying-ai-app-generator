import httpx
import pytest

from svaga_orch.llm import LLMError, OpenAICompatLLM, provider_api_key


def test_openai_gpt5_request(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    monkeypatch.setenv("SVAGA_LLM_API_KEY", "ollama")
    monkeypatch.setenv("SVAGA_LLM_REASONING_EFFORT", "low")
    def post(url, *, json, headers, timeout):
        assert url == "https://api.openai.com/v1/chat/completions"
        assert headers["Authorization"] == "Bearer test-secret"
        assert json["model"] == "gpt-5.4-mini"
        assert json["max_completion_tokens"] == 8192
        assert json["reasoning_effort"] == "low"
        assert "max_tokens" not in json and "temperature" not in json
        return httpx.Response(200, request=httpx.Request("POST", url), json={"model":"gpt-5.4-mini","choices":[{"message":{"content":"code"},"finish_reason":"stop"}],"usage":{"total_tokens":12}})
    monkeypatch.setattr(httpx, "post", post)
    result = OpenAICompatLLM(base_url="https://api.openai.com/v1", model="gpt-5.4-mini").chat("system", "user", agent="architect")
    assert result.text == "code" and result.tokens == 12


def test_local_provider_does_not_use_openai_secret(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    monkeypatch.setenv("SVAGA_LLM_API_KEY", "ollama")
    assert provider_api_key("http://localhost:11434/v1") == "ollama"


def test_missing_openai_key_fails_before_network(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("SVAGA_LLM_API_KEY", "ollama")
    with pytest.raises(LLMError, match="Set OPENAI_API_KEY"):
        OpenAICompatLLM(base_url="https://api.openai.com/v1", model="gpt-5.4-mini")
