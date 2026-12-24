# Day 2 验收记录（2026-12-24 UTC）

验证环境：Python 3.12、PostgreSQL 16、FastAPI，使用本地开发库和独立音频目录。Mock ASR 使用真实随机等待与 20% 失败概率；摘要使用真实模型服务。以下记录已脱敏，不包含 API Key、完整模型响应体或用户音频。

## 1. 真实模型配置与冒烟测试

- `LLM_BASE_URL`：`https://dashscope.aliyuncs.com/compatible-mode/v1`
- `LLM_MODEL`：`deepseek-v4.1-flash-1214`
- `LLM_TIMEOUT_SECONDS`：`30`
- 输入为自拟会议转写文本（与 Mock ASR 固定样本一致），不涉及用户音频。

执行命令与结果：

```text
$ RUN_REAL_LLM=1 .venv/bin/python -m pytest -q -s tests/test_real_llm.py
model=deepseek-v4.1-flash-1214 duration_ms=831 result={'summary': '会议确认周五发布录音接口，暂不做前端页面。', 'key_points': ['确认周五发布录音接口', '暂不做前端页面'], 'todos': ['小林周四前补齐上传边界测试', '小周负责更新部署说明']}
.
1 passed in 0.87s
```

摘要覆盖周五发布录音接口；待办保留小林的“周四前”期限，小周没有虚构期限，“暂不做前端页面”未进入待办。

## 2. 真实服务端到端成功链路

启动命令：`.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8001`（单进程、单消费者，验证后已优雅关闭）。

2026-12-24T02:24:38Z 上传 `day2-check.wav`，立即返回 HTTP 202：

```json
{
  "recording_id": "4ceaa36d-0ee5-484d-9140-abada3dae3b4",
  "task_id": "23f94338-5041-4a8e-9289-cbacfcbd5191",
  "status": "pending"
}
```

以 0.2 秒间隔轮询任务接口观察到的状态变化：

```text
0.01s status=pending error=None
0.45s status=transcribing error=None
7.05s status=summarizing error=None
9.47s status=done error=None
```

对应服务日志（按 `task_id=23f94338-5041-4a8e-9289-cbacfcbd5191` 串联，时间为事件字段）：

```text
event=task_claimed ... from=pending to=transcribing claim_id=db270afa-3343-43a6-b09b-2d38405a4835
event=asr_started ...
event=asr_finished ... duration_ms=6425 chars=46
event=task_status_changed ... from=transcribing to=summarizing duration_ms=6425
event=llm_request_started ... model=deepseek-v4.1-flash-1214 transcript_chars=46
event=llm_request_succeeded ... model=deepseek-v4.1-flash-1214 duration_ms=2553
event=task_done ... status=done duration_ms=8990
```

任务完成后查询录音详情，HTTP 200：

```json
{
  "recording_id": "4ceaa36d-0ee5-484d-9140-abada3dae3b4",
  "original_name": "day2-check.wav",
  "size_bytes": 29,
  "created_at": "2026-12-24T02:24:38.417058Z",
  "latest_task": {
    "task_id": "23f94338-5041-4a8e-9289-cbacfcbd5191",
    "attempt_no": 1,
    "status": "done"
  },
  "transcript": "今天确认周五发布录音接口。小林周四前补齐上传边界测试，小周负责更新部署说明。暂不做前端页面。",
  "result": {
    "summary": "会议确认周五发布录音接口，暂不做前端页面，并明确小林和小周的相关任务。",
    "key_points": ["确认周五发布录音接口", "暂不做前端页面"],
    "todos": ["小林周四前补齐上传边界测试", "小周负责更新部署说明"]
  }
}
```

## 3. 旧 pending 任务在重启后续跑

启动新版本服务时，开发库中保留了 Day 1 遗留的 `pending` 任务 `6cbf83f1-d6d3-4a37-a7e3-1b1f2ad3df0c`（录音 `19c976a4-94ae-49cc-a66a-8d960afcad8b`）。启动日志显示无需重新上传即被领取并完成：

```text
event=task_claimed ... from=pending to=transcribing claim_id=31b19f77-7f2b-4b7f-ae1a-f45f0b27cbde
event=asr_started ...
event=asr_finished ... duration_ms=5933 chars=46
event=task_status_changed ... from=transcribing to=summarizing duration_ms=5933
event=llm_request_succeeded ... duration_ms=968
event=task_done ... status=done duration_ms=6918
```

## 4. 超时和非法 JSON 失败后无需手工重启

自动化用例 `tests/test_pipeline.py::test_real_adapter_timeout_and_invalid_json_then_next_task_succeeds` 使用真实 `SummaryClient` 与可控 HTTP 传输、真实 PostgreSQL 和后台消费者协程，连续处理三条上传：

1. 第一条：模型总超时 → `failed`，`failed_stage=summarizing`，`error_code=LLM_TIMEOUT`，转写文本保留，`summary_json` 为空。
2. 第二条：模型返回非法 JSON → `failed`，`failed_stage=summarizing`，`error_code=LLM_INVALID_JSON`；任务查询接口返回：
   ```json
   {
     "stage": "summarizing",
     "code": "LLM_INVALID_JSON",
     "message": "摘要结果不是有效的 JSON。"
   }
   ```
3. 第三条：同一服务进程、同一消费者无需重启，继续处理为 `done` 并保存完整摘要。

同一测试套件还覆盖外层响应缺字段、截断、空正文、字段类型错误、鉴权/限流/上游异常分类，以及断言失败不调用 LLM 等路径。完整命令：

```text
$ .venv/bin/python -m pytest -q
70 passed, 1 skipped in 1.58s
$ .venv/bin/ruff check backend tests
All checks passed!
```

默认跳过的 1 个用例是 `tests/test_real_llm.py`；设置 `RUN_REAL_LLM=1` 后已验证通过（见第 1 节）。正常关闭服务时日志出现 `worker_stopped`、`workers_stopped` 和 `Application shutdown complete`。
