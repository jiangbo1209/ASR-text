import os
import time

import pytest

from backend.app.config import Settings
from backend.app.services.asr import DEFAULT_TRANSCRIPT
from backend.app.services.llm import SummaryClient

pytestmark = pytest.mark.asyncio


@pytest.mark.skipif(
    os.getenv("RUN_REAL_LLM") != "1",
    reason="设置 RUN_REAL_LLM=1 后运行真实摘要冒烟测试",
)
async def test_real_summary_smoke():
    settings = Settings()
    assert settings.llm_configured, "需要配置 LLM_BASE_URL、LLM_MODEL 和 LLM_API_KEY"
    client = SummaryClient.from_settings(settings)
    started = time.perf_counter()
    try:
        result = await client.summarize(DEFAULT_TRANSCRIPT)
    finally:
        await client.aclose()
    duration_ms = int((time.perf_counter() - started) * 1000)
    print(f"model={settings.llm_model} duration_ms={duration_ms} result={result}")

    assert set(result) == {"summary", "key_points", "todos"}
    assert "周五" in result["summary"] and "录音接口" in result["summary"]
    assert result["key_points"]
    todos = "\n".join(result["todos"])
    assert "小林" in todos and "周四" in todos and ("测试" in todos or "边界" in todos)
    assert "小周" in todos and "部署说明" in todos
    assert not any("小周" in item and "周四" in item for item in result["todos"])
    assert not any("前端" in item for item in result["todos"])
