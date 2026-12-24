import asyncio
import json
from typing import Any

import httpx

from backend.app.templates.prompts import build_summary_messages


class LLMError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _extract_content(body: Any) -> str:
    if not isinstance(body, dict):
        raise LLMError("LLM_INVALID_RESPONSE", "摘要模型响应结构异常。")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMError("LLM_INVALID_RESPONSE", "摘要模型响应缺少 choices。")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise LLMError("LLM_INVALID_RESPONSE", "摘要模型响应结构异常。")
    finish_reason = choice.get("finish_reason")
    if not isinstance(finish_reason, str):
        raise LLMError("LLM_INVALID_RESPONSE", "摘要模型响应缺少结束原因。")
    if finish_reason == "length":
        raise LLMError("LLM_TRUNCATED", "摘要模型输出被截断，可重试。")
    if finish_reason != "stop":
        raise LLMError("LLM_INVALID_RESPONSE", "摘要模型未正常结束。")
    message = choice.get("message")
    if not isinstance(message, dict) or "content" not in message:
        raise LLMError("LLM_INVALID_RESPONSE", "摘要模型响应缺少消息内容。")
    content = message["content"]
    if not isinstance(content, str):
        raise LLMError("LLM_INVALID_RESPONSE", "摘要模型响应结构异常。")
    if not content.strip():
        raise LLMError("LLM_EMPTY_RESPONSE", "摘要模型返回空内容。")
    return content


def validate_summary(data: Any) -> dict[str, Any]:
    expected = {"summary", "key_points", "todos"}
    if not isinstance(data, dict) or set(data) != expected:
        raise LLMError("LLM_SCHEMA_INVALID", "摘要结果字段不符合要求。")
    summary = data["summary"]
    if not isinstance(summary, str) or not summary.strip():
        raise LLMError("LLM_SCHEMA_INVALID", "摘要结果字段不符合要求。")
    result: dict[str, Any] = {"summary": summary.strip()}
    for key in ("key_points", "todos"):
        items = data[key]
        if not isinstance(items, list) or any(
            not isinstance(item, str) or not item.strip() for item in items
        ):
            raise LLMError("LLM_SCHEMA_INVALID", "摘要结果字段不符合要求。")
        result[key] = [item.strip() for item in items]
    return result


class SummaryClient:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        timeout_seconds: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ):
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self._api_key = api_key.strip()
        self.timeout_seconds = timeout_seconds
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds))
        )

    @classmethod
    def from_settings(cls, settings: Any) -> "SummaryClient":
        return cls(
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            api_key=settings.llm_api_key.get_secret_value(),
            timeout_seconds=settings.llm_timeout_seconds,
        )

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model and self._api_key)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def summarize(self, transcript: str) -> dict[str, Any]:
        if not self.configured:
            raise LLMError(
                "LLM_NOT_CONFIGURED",
                "未配置摘要模型，请设置 LLM_BASE_URL、LLM_MODEL 和 LLM_API_KEY。",
            )
        payload = {
            "model": self.model,
            "messages": build_summary_messages(transcript),
            "response_format": {"type": "json_object"},
            "temperature": 0,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            async with asyncio.timeout(self.timeout_seconds):
                response = await self._client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise LLMError("LLM_TIMEOUT", "摘要生成超时，可重试。") from exc
        except httpx.HTTPError as exc:
            raise LLMError("LLM_CONNECT_FAILED", "无法连接摘要模型服务，可重试。") from exc

        status = response.status_code
        if status in (401, 403):
            raise LLMError(
                "LLM_AUTH_FAILED", "摘要模型鉴权失败，请检查服务配置。", http_status=status
            )
        if status == 429:
            raise LLMError(
                "LLM_RATE_LIMITED", "摘要模型请求过于频繁，可重试。", http_status=status
            )
        if status >= 500:
            raise LLMError(
                "LLM_UPSTREAM_ERROR", "摘要模型服务异常，可重试。", http_status=status
            )
        if not 200 <= status < 300:
            raise LLMError(
                "LLM_UPSTREAM_ERROR", "摘要模型请求未被接受。", http_status=status
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise LLMError(
                "LLM_INVALID_RESPONSE", "摘要模型返回了无法解析的响应。", http_status=status
            ) from exc
        content = _extract_content(body)
        try:
            data = json.loads(content)
        except (json.JSONDecodeError, TypeError) as exc:
            raise LLMError("LLM_INVALID_JSON", "摘要结果不是有效的 JSON。") from exc
        if not isinstance(data, dict):
            raise LLMError("LLM_INVALID_JSON", "摘要结果必须是一个 JSON 对象。")
        return validate_summary(data)
