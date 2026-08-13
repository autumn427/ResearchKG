from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass
class LLMConfig:
    model: str
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    api_key_env: str = "OPENAI_API_KEY"
    api_mode: str = "chat_completions"
    json_mode: str = "response_format"
    temperature: float = 0.0
    max_tokens: int = 0
    timeout_seconds: int = 120
    reasoning_effort: str = ""
    reasoning_mode: str = ""
    text_verbosity: str = ""


@dataclass
class LLMResult:
    task: str
    model: str
    prompt: str
    output: dict[str, Any]
    raw_text: str

    def to_record(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "model": self.model,
            "prompt": self.prompt,
            "output": self.output,
            "raw_text": self.raw_text,
        }


class JSONLLMClient(Protocol):
    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        ...


class OpenAICompatibleJSONClient:
    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self.api_key = (config.api_key or os.environ.get(config.api_key_env, "")).strip()
        if not self.api_key:
            raise RuntimeError(f"Missing LLM API key env: {config.api_key_env}")
        if not config.model:
            raise RuntimeError("Missing LLM model.")
        if config.api_mode not in {"chat_completions", "responses"}:
            raise ValueError("LLM api_mode must be chat_completions or responses.")
        if config.json_mode not in {"response_format", "prompt_only"}:
            raise ValueError("LLM json_mode must be response_format or prompt_only.")

    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        if self.config.api_mode == "responses":
            return self._complete_responses(task=task, prompt=prompt)
        return self._complete_chat_completions(task=task, prompt=prompt)

    def _complete_chat_completions(self, *, task: str, prompt: str) -> LLMResult:
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": "Return only valid JSON."},
                {"role": "user", "content": prompt},
            ],
        }
        if self.config.json_mode == "response_format":
            payload["response_format"] = {"type": "json_object"}
        if self.config.reasoning_effort:
            payload["reasoning_effort"] = self.config.reasoning_effort
        else:
            payload["temperature"] = self.config.temperature
        if self.config.max_tokens > 0:
            payload["max_tokens"] = self.config.max_tokens
        raw = self._request_json(url, payload)
        content = _completion_content(raw)
        output = parse_json_object(content)
        return LLMResult(task=task, model=self.config.model, prompt=prompt, output=output, raw_text=content)

    def _complete_responses(self, *, task: str, prompt: str) -> LLMResult:
        url = self.config.base_url.rstrip("/") + "/responses"
        payload: dict[str, Any] = {
            "model": self.config.model,
            "instructions": "Return only valid JSON.",
            "input": prompt,
            "text": {"format": {"type": "json_object"}},
        }
        reasoning: dict[str, str] = {}
        if self.config.reasoning_effort:
            reasoning["effort"] = self.config.reasoning_effort
        if self.config.reasoning_mode:
            reasoning["mode"] = self.config.reasoning_mode
        if reasoning:
            payload["reasoning"] = reasoning
        if self.config.text_verbosity:
            payload["text"]["verbosity"] = self.config.text_verbosity
        if self.config.max_tokens > 0:
            payload["max_output_tokens"] = self.config.max_tokens
        raw = self._request_json(url, payload)
        content = _responses_content(raw)
        output = parse_json_object(content)
        return LLMResult(task=task, model=self.config.model, prompt=prompt, output=output, raw_text=content)

    def _request_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LLM HTTP {exc.code}: {body[:1200]}") from exc
        if not isinstance(raw, dict):
            raise RuntimeError("LLM response must be a JSON object.")
        return raw


def load_json_llm_client(
    env_path: str | Path,
    *,
    prefix: str = "RESEARCHKG_LLM_",
) -> OpenAICompatibleJSONClient:
    """Load a JSON-only OpenAI-compatible client without exposing credentials."""

    values: dict[str, str] = {}
    for raw_line in Path(env_path).read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        values[name.strip()] = value.strip().strip('"').strip("'")

    def setting(name: str, default: str = "") -> str:
        key = prefix + name
        return values.get(key, "") or os.environ.get(key, "") or default

    return OpenAICompatibleJSONClient(
        LLMConfig(
            model=setting("MODEL"),
            base_url=setting("BASE_URL", "https://api.openai.com/v1"),
            api_key=setting("API_KEY"),
            api_key_env=prefix + "API_KEY",
            api_mode=setting("API_MODE", "chat_completions"),
            json_mode=setting("JSON_MODE", "prompt_only"),
            temperature=float(setting("TEMPERATURE", "0") or "0"),
            max_tokens=int(setting("MAX_TOKENS", "2400") or "2400"),
            timeout_seconds=int(setting("TIMEOUT_SECONDS", "120") or "120"),
            reasoning_effort=setting("REASONING_EFFORT"),
            reasoning_mode=setting("REASONING_MODE"),
            text_verbosity=setting("TEXT_VERBOSITY"),
        )
    )


def parse_json_object(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise
        value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("LLM output must be a JSON object.")
    return value


def _completion_content(raw: dict[str, Any]) -> str:
    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError("LLM response missing choices.")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise RuntimeError("LLM response missing message.")
    content = message.get("content")
    if not isinstance(content, str):
        raise RuntimeError("LLM response missing string content.")
    return content


def _responses_content(raw: dict[str, Any]) -> str:
    output_text = raw.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text
    chunks: list[str] = []
    for item in raw.get("output", []):
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if not isinstance(content, dict) or content.get("type") != "output_text":
                continue
            text = content.get("text")
            if isinstance(text, str):
                chunks.append(text)
    if not chunks:
        status = raw.get("status", "unknown")
        error = raw.get("error") or raw.get("incomplete_details")
        raise RuntimeError(f"Responses API returned no output text (status={status}, detail={error}).")
    return "".join(chunks)

