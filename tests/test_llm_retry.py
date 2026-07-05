"""LLM 재시도/폴백 검증 — 429 모의, 타임아웃, 모델 폴백, mock 라우팅."""

import json

import httpx
import pytest

from app.config import LLMConfig, RoleConfig
from app.llm.client import OpenAICompatClient
from app.llm.router import LLMRouter, ResolvedRole
from app.llm.types import ChatMessage, LLMError, extract_json, strip_thinking


def _ok_body(text="응답", model="test-model"):
    return {"choices": [{"message": {"role": "assistant", "content": text}}], "model": model, "usage": {}}


def make_client(handler, **kw):
    kw.setdefault("max_retries", 3)
    kw.setdefault("backoff_base_s", 0.01)  # 테스트에서는 백오프를 짧게
    return OpenAICompatClient(
        "test", "http://fake/v1", transport=httpx.MockTransport(handler), **kw
    )


async def test_429_then_success():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(429, headers={"retry-after": "0"})
        return httpx.Response(200, json=_ok_body("성공"))

    client = make_client(handler)
    result = await client.chat([ChatMessage("user", "hi")], model="m")
    assert result.text == "성공"
    assert calls["n"] == 3  # 429 두 번 후 성공


async def test_retries_exhausted():
    def handler(request):
        return httpx.Response(429)

    client = make_client(handler, max_retries=2)
    with pytest.raises(LLMError) as ei:
        await client.chat([ChatMessage("user", "hi")], model="m")
    assert ei.value.retryable


async def test_timeout_retried_then_success():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectTimeout("timeout")
        return httpx.Response(200, json=_ok_body("복구"))

    client = make_client(handler)
    result = await client.chat([ChatMessage("user", "hi")], model="m")
    assert result.text == "복구" and calls["n"] == 2


async def test_non_retryable_fails_fast():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(404, text="model not found")

    client = make_client(handler)
    with pytest.raises(LLMError) as ei:
        await client.chat([ChatMessage("user", "hi")], model="없는모델")
    assert calls["n"] == 1 and not ei.value.retryable


async def test_router_model_fallback():
    """1순위 모델이 404 → 라우터가 2순위 모델로 폴백."""

    def handler(request):
        body = json.loads(request.content)
        if body["model"] == "model-a":
            return httpx.Response(404, text="not found")
        return httpx.Response(200, json=_ok_body("폴백 성공", model="model-b"))

    cfg = LLMConfig(mode="mock", roles={"narrative": RoleConfig(backend="nvidia"), "util": RoleConfig(backend="mock")})
    router = LLMRouter(cfg)
    await router.initialize()
    router.backends["nvidia"] = make_client(handler)
    router.resolved["narrative"] = ResolvedRole("nvidia", "model-a", ["model-b"])

    result = await router.chat("narrative", [ChatMessage("user", "hi")])
    assert result.text == "폴백 성공"
    await router.close()


async def test_router_backend_fallback_at_call_time():
    """주 백엔드(nvidia)가 살아 있어도 모든 모델이 실패하면 → 대체 백엔드(ollama)로 폴백."""

    def nvidia_handler(request):
        return httpx.Response(500, text="congested")

    def ollama_handler(request):
        return httpx.Response(200, json=_ok_body("로컬 폴백 성공", model="qwen2.5:7b-instruct"))

    cfg = LLMConfig(mode="mock", roles={"narrative": RoleConfig(backend="nvidia"), "util": RoleConfig(backend="mock")})
    router = LLMRouter(cfg)
    await router.initialize()
    router.backends["nvidia"] = make_client(nvidia_handler, max_retries=0)
    router.backends["ollama"] = make_client(ollama_handler)
    router.available["ollama"] = ["qwen2.5:7b-instruct"]
    router.resolved["narrative"] = ResolvedRole(
        "nvidia", "model-a", fallback_models=[], fallback_backend="ollama"
    )

    result = await router.chat("narrative", [ChatMessage("user", "hi")])
    assert result.text == "로컬 폴백 성공"
    await router.close()


async def test_mock_mode_routes_everything_to_mock(mock_router):
    status = mock_router.status()
    assert status["roles"]["narrative"]["backend"] == "mock"
    assert status["roles"]["util"]["backend"] == "mock"
    r = await mock_router.chat("narrative", [ChatMessage("user", "TASK: narration\n서술해줘")])
    assert r.backend == "mock" and r.text


def test_rate_limit_interval_computed():
    client = OpenAICompatClient("nv", "http://x/v1", rpm_limit=40)
    assert abs(client.min_interval_s - 1.5) < 1e-9  # 40 RPM → 1.5초 간격


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('설명 텍스트\n```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('<think>고민중...</think>{"a": {"b": 2}}') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        extract_json("JSON 없음")
    assert strip_thinking("<think>x</think>결과") == "결과"
