from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class LLMConfig:
    model: str
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    api_key_env: str = "OPENAI_API_KEY"
    temperature: float = 0.0
    max_tokens: int = 0
    timeout_seconds: int = 120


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
        self.api_key = config.api_key or os.environ.get(config.api_key_env, "")
        if not self.api_key:
            raise RuntimeError(f"Missing LLM API key env: {config.api_key_env}")
        if not config.model:
            raise RuntimeError("Missing LLM model.")

    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        payload: dict[str, Any] = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "messages": [
                {"role": "system", "content": "Return only valid JSON."},
                {"role": "user", "content": prompt},
            ],
            "response_format": {"type": "json_object"},
        }
        if self.config.max_tokens > 0:
            payload["max_tokens"] = self.config.max_tokens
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
        content = _completion_content(raw)
        output = parse_json_object(content)
        return LLMResult(task=task, model=self.config.model, prompt=prompt, output=output, raw_text=content)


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

