# 真实转写与摘要验收记录（2026-12-24 UTC）

本次验证真实转写链路：在隔离的临时 PostgreSQL 16 上启动 API，使用开源 `faster-whisper 1.2.1`（`ctranslate2 4.9.4`、`av 15.1.0`）与默认模型 `small`，在 CPU / `int8` 上识别中文音频；摘要继续调用真实 OpenAI 兼容 LLM（`deepseek-v4.1-flash-1214`）。全程未使用外部 ASR API，也未使用 Mock 转写或 Mock 摘要。以下记录已脱敏，不包含 API Key、完整模型响应体或真实用户录音。

## 1. 自动化测试

```text
$ .venv/bin/python -m pytest -q
106 passed, 2 skipped
$ .venv/bin/ruff check backend tests
All checks passed!
$ RUN_REAL_ASR=1 ASR_TEST_AUDIO=<中文测试音频> ASR_MODEL=tiny ASR_LANGUAGE=zh \
    .venv/bin/python -m pytest -q -s tests/test_real_asr.py
1 passed
```

默认跳过的 2 个用例为真实 LLM 与真实 ASR 冒烟测试；两者已分别显式设置环境变量运行通过。另在开发 `.venv` 中分别用 `tiny` 与默认 `small` 模型验证过真实加载与转写。

## 2. 隔离启动与配置

- 使用临时 PostgreSQL 16 容器（独立端口与空数据卷），验证完成后已删除。
- API 启动环境：`ASR_BACKEND=faster_whisper`、`ASR_MODEL=small`、`ASR_DEVICE=cpu`、`ASR_COMPUTE_TYPE=int8`、`ASR_LANGUAGE=zh`；模型已缓存，使用 `HF_HUB_OFFLINE=1` 加载。
- 启动日志包含：

```text
event=llm_configured model=deepseek-v4.1-flash-1214 timeout_seconds=30.0
event=asr_configured backend=faster_whisper model=small device=cpu compute_type=int8 language=zh
event=workers_started concurrency=1
```

## 3. 真实端到端调用

使用 macOS `say` 与 `afconvert` 生成中文 WAV 测试音频（合成语音），对临时 API 执行完整流程：

1. **上传**：`POST /v1/recordings` 返回 HTTP 202，创建 `recording_id`、`task_id`，初始状态 `pending`。
2. **状态流转**：轮询任务依次观察到 `pending → transcribing → summarizing → done`，总耗时约 6 秒。
3. **真实转写**：日志记录 `asr_finished ... duration_ms=2323 chars=50`，音频由本地 `faster-whisper` 实际识别，产出非空中文转写文本。
4. **真实摘要**：日志记录 `llm_request_succeeded ... model=deepseek-v4.1-flash-1214 duration_ms=3642`，随后 `task_done status=done duration_ms=5980`。
5. **结果读取**：`GET /v1/recordings/{recording_id}` 返回 HTTP 200，包含 `transcript` 与 `result`（`summary`、`key_points`、`todos`）；CLI `asr show <recording_id> --json` 输出与详情接口一致。
6. **清理**：停止临时 API 并删除临时数据库容器、音频目录与日志目录；未写入仓库或开发库。

说明：测试音频为合成语音，转写文本存在同音字和繁简差异，摘要依据实际转写生成并保留可读语义；本次验收证明真实识别与结构化摘要链路可用，不作为识别准确率评测。
