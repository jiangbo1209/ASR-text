import asyncio
import json

import httpx
import pytest

from backend.app.services.llm import LLMError, SummaryClient
from backend.app.templates.prompts import SUMMARY_SYSTEM_PROMPT

pytestmark = pytest.mark.asyncio

VALID = {
    "summary": "团队确认周五发布录音接口。",
    "key_points": ["周五发布录音接口", "暂不做前端页面"],
    "todos": ["小林周四前补齐上传边界测试", "小周更新部署说明"],
}


def completion(content, *, finish_reason="stop"):
    return {
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content},
            }
        ]
    }


async def call_with(handler, *, timeout_seconds=1.0, **overrides):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = SummaryClient(
            base_url=overrides.get("base_url", "http://llm.test/v1"),
            model=overrides.get("model", "test-model"),
            api_key=overrides.get("api_key", "test-key"),
            timeout_seconds=timeout_seconds,
            client=http,
        )
        return await client.summarize(overrides.get("transcript", "会议转写原文"))


async def test_summary_request_and_normalization():
    captured = {}

    def handler(request):
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        payload = {
            "summary": "  团队确认周五发布录音接口。 ",
            "key_points": [" 周五发布录音接口 ", "暂不做前端页面"],
            "todos": [],
        }
        return httpx.Response(200, json=completion(json.dumps(payload, ensure_ascii=False)))

    result = await call_with(handler, transcript="今天确认周五发布录音接口。")
    assert result == {
        "summary": "团队确认周五发布录音接口。",
        "key_points": ["周五发布录音接口", "暂不做前端页面"],
        "todos": [],
    }
    assert captured["method"] == "POST"
    assert captured["url"] == "http://llm.test/v1/chat/completions"
    assert captured["authorization"] == "Bearer test-key"
    body = captured["body"]
    assert body["model"] == "test-model"
    assert body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0
    assert body["messages"][0] == {"role": "system", "content": SUMMARY_SYSTEM_PROMPT}
    assert body["messages"][1]["role"] == "user"
    assert "今天确认周五发布录音接口。" in body["messages"][1]["content"]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "LLM_AUTH_FAILED"),
        (403, "LLM_AUTH_FAILED"),
        (429, "LLM_RATE_LIMITED"),
        (500, "LLM_UPSTREAM_ERROR"),
        (503, "LLM_UPSTREAM_ERROR"),
        (400, "LLM_UPSTREAM_ERROR"),
    ],
)
async def test_http_error_classification(status, code):
    def handler(request):
        return httpx.Response(status, json={"error": {"message": "sensitive upstream detail"}})

    with pytest.raises(LLMError) as info:
        await call_with(handler)
    assert info.value.code == code
    assert info.value.http_status == status
    assert "sensitive upstream detail" not in str(info.value)
    assert "test-key" not in str(info.value)


async def test_connection_error():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(LLMError) as info:
        await call_with(handler)
    assert info.value.code == "LLM_CONNECT_FAILED"


async def test_total_timeout():
    async def handler(request):
        await asyncio.sleep(0.2)
        return httpx.Response(200, json=completion(json.dumps(VALID)))

    with pytest.raises(LLMError) as info:
        await call_with(handler, timeout_seconds=0.02)
    assert info.value.code == "LLM_TIMEOUT"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ([], "LLM_INVALID_RESPONSE"),
        ({}, "LLM_INVALID_RESPONSE"),
        ({"choices": []}, "LLM_INVALID_RESPONSE"),
        ({"choices": [{"finish_reason": "stop"}]}, "LLM_INVALID_RESPONSE"),
        ({"choices": [{"message": {"content": "{}"}}]}, "LLM_INVALID_RESPONSE"),
        ({"choices": [{"finish_reason": "stop", "message": {}}]}, "LLM_INVALID_RESPONSE"),
        (
            {"choices": [{"finish_reason": "stop", "message": {"content": None}}]},
            "LLM_INVALID_RESPONSE",
        ),
        (
            {"choices": [{"finish_reason": "content_filter", "message": {"content": "{}"}}]},
            "LLM_INVALID_RESPONSE",
        ),
        (completion("   "), "LLM_EMPTY_RESPONSE"),
        (completion(json.dumps(VALID), finish_reason="length"), "LLM_TRUNCATED"),
    ],
)
async def test_outer_response_validation(body, expected):
    def handler(request):
        return httpx.Response(200, json=body)

    with pytest.raises(LLMError) as info:
        await call_with(handler)
    assert info.value.code == expected


async def test_non_json_http_body():
    def handler(request):
        return httpx.Response(200, content=b"not-json", headers={"content-type": "application/json"})

    with pytest.raises(LLMError) as info:
        await call_with(handler)
    assert info.value.code == "LLM_INVALID_RESPONSE"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("not json", "LLM_INVALID_JSON"),
        ('```json\n{"summary":"s","key_points":[],"todos":[]}\n```', "LLM_INVALID_JSON"),
        ('["not", "object"]', "LLM_INVALID_JSON"),
        ('{"summary":"s","key_points":[],"todos":[],"extra":1}', "LLM_SCHEMA_INVALID"),
        ('{"summary":"s","key_points":[]}', "LLM_SCHEMA_INVALID"),
        ('{"summary":"  ","key_points":[],"todos":[]}', "LLM_SCHEMA_INVALID"),
        ('{"summary":123,"key_points":[],"todos":[]}', "LLM_SCHEMA_INVALID"),
        ('{"summary":"s","key_points":"no","todos":[]}', "LLM_SCHEMA_INVALID"),
        ('{"summary":"s","key_points":[1],"todos":[]}', "LLM_SCHEMA_INVALID"),
        ('{"summary":"s","key_points":[],"todos":[""]}', "LLM_SCHEMA_INVALID"),
    ],
)
async def test_inner_json_and_schema_validation(content, expected):
    def handler(request):
        return httpx.Response(200, json=completion(content))

    with pytest.raises(LLMError) as info:
        await call_with(handler)
    assert info.value.code == expected


async def test_missing_configuration_does_not_call_network():
    def handler(request):
        raise AssertionError("should not send request")

    with pytest.raises(LLMError) as info:
        await call_with(handler, base_url="", model="", api_key="")
    assert info.value.code == "LLM_NOT_CONFIGURED"
