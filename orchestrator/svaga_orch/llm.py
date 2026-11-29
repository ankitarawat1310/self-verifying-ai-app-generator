"""LLM clients.

OpenAICompatLLM talks to any OpenAI-compatible chat endpoint. The default is Ollama on this machine
(http://localhost:11434/v1) with qwen3-coder:30b, the base model for every agent in the MVP.

ScriptedLLM replays recorded responses per agent. It is for tests only: it proves the pipeline
mechanics, not model quality.
"""

from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

import httpx


@dataclass
class LLMResult:
    text: str
    model: str
    tokens: int | None = None
    finish_reason: str | None = None  # "length" means the answer was cut off at the output limit


class LLM(Protocol):
    def chat(self, system: str, user: str, *, agent: str) -> LLMResult: ...


class LLMError(RuntimeError):
    pass


def provider_api_key(base_url: str) -> str:
    if urlparse(base_url).hostname == "api.openai.com":
        key = (os.environ.get("OPENAI_API_KEY") or os.environ.get("SVAGA_LLM_API_KEY") or "").strip().strip("'\"").strip()
        if not key or key == "ollama":
            raise LLMError("Set OPENAI_API_KEY in the server environment before using OpenAI.")
        return key
    return os.environ.get("SVAGA_LLM_API_KEY", "ollama")


def explain_http_error(base_url: str, e: Exception) -> str:
    """A model-server error in words a user can act on (shown in the UI and in failed runs)."""
    openai = urlparse(base_url).hostname == "api.openai.com"
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if openai and code == 401:
            return ("OpenAI rejected OPENAI_API_KEY (HTTP 401). Create a new key at "
                    "https://platform.openai.com/api-keys, put it in .env and restart the API.")
        if openai and code == 429:
            return "OpenAI quota or rate limit reached (HTTP 429). Check billing at https://platform.openai.com/settings/organization/billing."
        if openai and code == 404:
            return "OpenAI does not offer this model to your account (HTTP 404). Check SVAGA_LLM_MODEL / SVAGA_PLANNER_MODEL."
        return f"{base_url} returned HTTP {code}."
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return f"Cannot reach {base_url}." + (" Is Ollama running?" if ":11434" in base_url else "")
    return str(e)


class OpenAICompatLLM:
    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.2,
        timeout: float = 900.0,
        max_tokens: int = 8192,
    ):
        self.base_url = (base_url or os.environ.get("SVAGA_LLM_BASE_URL", "http://localhost:11434/v1")).rstrip("/")
        self.model = model or os.environ.get("SVAGA_LLM_MODEL", "qwen3-coder:30b")
        self.api_key = api_key or provider_api_key(self.base_url)
        self.temperature = temperature
        self.timeout = timeout
        self.max_tokens = max_tokens

    def chat(self, system: str, user: str, *, agent: str) -> LLMResult:
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if urlparse(self.base_url).hostname == "api.openai.com" and self.model.startswith("gpt-5"):
            body.pop("temperature")
            body["max_completion_tokens"] = body.pop("max_tokens")
            body["reasoning_effort"] = os.environ.get("SVAGA_LLM_REASONING_EFFORT", "low")
        try:
            r = httpx.post(
                f"{self.base_url}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=self.timeout,
            )
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise LLMError(f"{agent}: model call to {self.base_url} failed: {explain_http_error(self.base_url, e)}") from e
        data = r.json()
        choice = data["choices"][0]
        text = choice["message"]["content"] or ""
        tokens = (data.get("usage") or {}).get("total_tokens")
        return LLMResult(text=text, model=data.get("model", self.model), tokens=tokens,
                         finish_reason=choice.get("finish_reason"))


PLANNER_AGENTS = ("architect", "test_writer", "failure_judge")


class AgentRoutedLLM:
    """Sends some agents to another model. The architect, test writer and failure judge decide what is frozen
    (contract, tests) or how a failure is routed, and repair can never undo their mistakes, so they may use a
    stronger model than the code writers (planning notes after batch 10)."""

    def __init__(self, default: LLM, routes: dict[str, LLM]):
        self.default = default
        self.routes = routes
        self.model = getattr(default, "model", None)

    def chat(self, system: str, user: str, *, agent: str) -> LLMResult:
        return self.routes.get(agent, self.default).chat(system, user, agent=agent)


HYBRID_PREFIX = "hybrid:"


def main_base_url() -> str:
    return os.environ.get("SVAGA_LLM_BASE_URL", "http://localhost:11434/v1").rstrip("/")


def planner_settings() -> tuple[str, str] | None:
    """(model, base URL) of the planning model, when SVAGA_PLANNER_MODEL is set."""
    model = os.environ.get("SVAGA_PLANNER_MODEL", "").strip()
    if not model:
        return None
    return model, (os.environ.get("SVAGA_PLANNER_BASE_URL") or main_base_url()).rstrip("/")


def planner_agents() -> list[str]:
    return [a.strip() for a in os.environ.get("SVAGA_PLANNER_AGENTS", ",".join(PLANNER_AGENTS)).split(",") if a.strip()]


def hybrid_name(planner: str, builder: str) -> str:
    return f"{HYBRID_PREFIX}{planner}+{builder}"


def parse_hybrid(name: str | None) -> tuple[str, str] | None:
    """'hybrid:<planner>+<builder>' -> (planner, builder); anything else -> None."""
    if not name or not name.startswith(HYBRID_PREFIX) or "+" not in name:
        return None
    planner, builder = name[len(HYBRID_PREFIX):].split("+", 1)
    return (planner, builder) if planner and builder else None


def base_url_for(model: str | None) -> str:
    """The planner model lives at SVAGA_PLANNER_BASE_URL; every other model at SVAGA_LLM_BASE_URL."""
    planner = planner_settings()
    if planner and model == planner[0]:
        return planner[1]
    return main_base_url()


def llm_for_model(name: str | None) -> LLM:
    """The client for one model chosen in the UI. A hybrid name sends the planning agents (architect, test writer,
    failure judge) to the planner model and every other agent to the builder model."""
    hybrid = parse_hybrid(name)
    if hybrid:
        planner_model, builder = hybrid
        planner = OpenAICompatLLM(base_url=base_url_for(planner_model), model=planner_model)
        return AgentRoutedLLM(OpenAICompatLLM(base_url=base_url_for(builder), model=builder),
                              {a: planner for a in planner_agents()})
    return OpenAICompatLLM(base_url=base_url_for(name) if name else None, model=name)


def llm_from_env() -> LLM:
    """SVAGA_LLM_BASE_URL / SVAGA_LLM_MODEL for every agent, unless SVAGA_PLANNER_MODEL is set: then the agents in
    SVAGA_PLANNER_AGENTS (default architect, test_writer, failure_judge) use that model, at SVAGA_PLANNER_BASE_URL
    (default SVAGA_LLM_BASE_URL)."""
    default = OpenAICompatLLM()
    planner = planner_settings()
    if not planner:
        return default
    model, base_url = planner
    return AgentRoutedLLM(default, {a: OpenAICompatLLM(base_url=base_url, model=model) for a in planner_agents()})


class ScriptedLLM:
    """Returns recorded responses in order, per agent. Raises if an agent asks for more than recorded."""

    def __init__(self, responses: dict[str, list[str]], model: str = "scripted-fixture"):
        self._responses = {k: list(v) for k, v in responses.items()}
        self.model = model
        self.calls: dict[str, int] = defaultdict(int)
        self.prompts: dict[str, list[str]] = defaultdict(list)

    def chat(self, system: str, user: str, *, agent: str) -> LLMResult:
        self.prompts[agent].append(user)
        queue = self._responses.get(agent) or []
        if not queue:
            raise LLMError(f"ScriptedLLM has no more responses for agent {agent!r}")
        self.calls[agent] += 1
        return LLMResult(text=queue.pop(0), model=self.model, tokens=0, finish_reason="stop")


class RecordingLLM:
    """Wraps any LLM and saves every call (prompt, answer, finish reason) under <run>/llm/.

    Without this, a rejected answer leaves only the rejection message behind."""

    def __init__(self, inner: LLM, folder):
        from pathlib import Path

        self.inner = inner
        self.folder = Path(folder)
        self.count = 0
        self.model = getattr(inner, "model", None)

    def chat(self, system: str, user: str, *, agent: str) -> LLMResult:
        import json

        self.count += 1
        res = self.inner.chat(system, user, agent=agent)
        self.folder.mkdir(parents=True, exist_ok=True)
        record = {"agent": agent, "model": res.model, "tokens": res.tokens, "finish_reason": res.finish_reason,
                  "system": system, "user": user, "answer": res.text}
        (self.folder / f"{self.count:03d}-{agent}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        return res
