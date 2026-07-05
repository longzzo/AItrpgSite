"""LLM 계층 공용 타입."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol


@dataclass
class ChatMessage:
    role: str  # system | user | assistant
    content: str

    def as_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass
class LLMResult:
    text: str
    model: str
    backend: str
    usage: dict[str, Any] = field(default_factory=dict)


class LLMError(Exception):
    """LLM 호출 실패(재시도 소진 포함)."""

    def __init__(self, message: str, *, status: Optional[int] = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class ChatBackend(Protocol):
    name: str

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResult: ...

    async def embed(self, texts: list[str], *, model: str) -> list[list[float]]: ...

    async def list_models(self) -> list[str]: ...

    async def close(self) -> None: ...


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def strip_thinking(text: str) -> str:
    """qwen3 등 reasoning 모델의 <think>...</think> 블록 제거."""
    return _THINK_RE.sub("", text).strip()


def extract_json(text: str) -> dict[str, Any]:
    """모델 응답에서 첫 JSON 객체를 관대하게 추출. 실패 시 ValueError.

    문자열 내부의 중괄호("내용 {예시}")에 속지 않도록 따옴표/이스케이프를 추적한다.
    """
    text = strip_thinking(text)
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1)
    start = text.find("{")
    if start == -1:
        raise ValueError(f"JSON 객체를 찾을 수 없음: {text[:200]!r}")
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = text[start : i + 1]
                obj = json.loads(candidate)
                if not isinstance(obj, dict):
                    raise ValueError("최상위가 JSON 객체가 아님")
                return obj
    raise ValueError(f"JSON 괄호가 닫히지 않음: {text[:200]!r}")
