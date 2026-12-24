# Day 3 验收记录（2026-12-24 UTC）

验证环境：Python 3.12、PostgreSQL 16、FastAPI，真实模型配置为 `deepseek-v4.1-flash-1214`（`https://dashscope.aliyuncs.com/compatible-mode/v1`）。以下记录已脱敏，不包含 API Key、完整模型响应体或用户音频。

## 1. 自动化回归

```text
$ .venv/bin/python -m pytest -q
89 passed, 1 skipped in 2.39s
$ .venv/bin/ruff check backend tests
All checks passed!
```

默认跳过的 1 个用例是 `tests/test_real_llm.py`（未设置 `RUN_REAL_LLM=1`）。Day 3 新增测试覆盖：

- `tests/test_recordings_list.py`：倒序稳定排序、相同时间按 UUID 倒序、分页与越界页、总数与页数据一致、最新任务只取一条、重试不增加录音总数、删除中记录隐藏、默认参数与 `400 INVALID_PAGE`。
- `tests/test_retry.py`：失败任务重试成功返回 202 且旧失败记录保留；四种非失败状态返回 `409 TASK_NOT_FAILED`；不存在/删除中返回 `404 TASK_NOT_FOUND`；非法 ID 返回 `400 INVALID_ID`；源文件缺失返回 `409 SOURCE_FILE_MISSING`；旧失败任务指向已有后继；最新失败任务可继续生成后继；并发两次重试只有一次 202、一次 409，且只有一条后继。
- `tests/test_delete.py`：含多次重试的录音删除后文件、录音和全部历史任务消失；五种任务状态均可删除；摘要中删除录音后放行迟到的 LLM 结果不会写回；文件删除失败返回 `500 FILE_DELETE_FAILED` 并保留标记，重复删除可继续；数据库不可用返回 `503 DB_UNAVAILABLE` 并保留标记；启动补偿清理遇到失败保留标记并在修复后继续完成。
- 全量测试继续覆盖 Day 1～Day 2 的上传、Mock ASR、真实摘要适配器错误分类、重启领取恢复与条件写回。

## 2. 真实服务端到端：失败 → 重试 → 详情/列表 → 删除

本地服务地址 `http://127.0.0.1:8000`，使用真实开发库和 `data/audio` 目录。Mock ASR 正常执行；本次首个任务在摘要阶段遇到模型请求超时（约 5 秒触发连接超时），因此以 `failed` 进入重试流程。自动化测试已单独覆盖 `ASR_MOCK_FAILED` 转写失败任务的重试。

1. 上传 `day3-smoke.wav`，返回 HTTP 202：录音 `e215675a-5f54-437c-89f8-60a0e4b20238`、首任务 `44c847e9-3c19-42ef-baa0-4c204c09c7c4`。
2. 轮询首任务，状态为 `failed`，`attempt_no=1`，错误为 `stage=summarizing`、`code=LLM_TIMEOUT`。此时列表总数 3，该录音最新任务指向首任务。
3. 调用 `POST /v1/tasks/44c847e9-3c19-42ef-baa0-4c204c09c7c4/retry`，返回 HTTP 202：

```json
{
  "recording_id": "e215675a-5f54-437c-89f8-60a0e4b20238",
  "task_id": "34418861-3a06-4cee-bdad-e2e0475e7c39",
  "retry_of": "44c847e9-3c19-42ef-baa0-4c204c09c7c4",
  "status": "pending"
}
```

4. 再次对同一旧任务发起重试，返回 HTTP 409：

```json
{
  "error": {
    "code": "TASK_ALREADY_RETRIED",
    "message": "该失败任务已有后续任务，请查询新的任务。",
    "details": {"task_id": "34418861-3a06-4cee-bdad-e2e0475e7c39"}
  }
}
```

5. 第二个任务仍因模型请求超时失败（`attempt_no=2`）。对首任务再次重试仍返回 409，`details.task_id` 指向直接后继 `34418861-3a06-4cee-bdad-e2e0475e7c39`；对最新失败任务重试返回 202，创建第三个任务 `5fbbc770-d622-4d4e-b560-aef1147c0173`（`attempt_no=3`）。
6. 第三个任务最终 `done`：日志记录 ASR 6324 ms、LLM 1532 ms、整任务 7868 ms。旧任务查询仍为 `failed`，首任务失败原因未被覆盖。
7. 重试完成后查询列表，总数仍为 3，该录音的 `latest_task` 变为第三任务的 `attempt_no=3`、`status=done`；录音详情同样返回最新任务 `attempt_no=3`、`status=done`，并包含 46 字符转写文本和 `summary`、`key_points`、`todos` 三个字段。
8. 分页校验：`GET /v1/recordings?page=0` 返回 `400 INVALID_PAGE`；`GET /v1/recordings?page=999&page_size=20` 返回 200、空 `items` 和正确的 `total=3`。
9. 删除该录音返回 HTTP 204 且响应体为空；`data/audio/e215675a-5f54-437c-89f8-60a0e4b20238.wav` 已移除；数据库中该录音行与任务行均为 0。
10. 删除后查询录音详情返回 `404 RECORDING_NOT_FOUND`，查询首任务和最终任务均返回 `404 TASK_NOT_FOUND`；再次删除同一录音返回 `404 RECORDING_NOT_FOUND`。

对应服务日志事件按请求串联，包含：

```text
event=retry_requested request_id=68984c315d254dc9aa83ca653f6c37c2 parent_task_id=44c847e9-...
event=retry_rejected request_id=68984c315d254dc9aa83ca653f6c37c2 parent_task_id=44c847e9-... code=TASK_ALREADY_RETRIED
event=retry_created request_id=61dcc7940d794c6380d4960ba91f94ae parent_task_id=34418861-... task_id=5fbbc770-... attempt_no=3
event=delete_requested request_id=eee4453b4a1441eba966cd53fa73f75f recording_id=e215675a-...
event=recording_marked_deleting request_id=eee4453b4a1441eba966cd53fa73f75f recording_id=e215675a-...
event=audio_deleted recording_id=e215675a-...
event=recording_deleted request_id=eee4453b4a1441eba966cd53fa73f75f recording_id=e215675a-...
```

## 3. 故障与并发补偿（自动化证据）

- 两个并发重试请求由录音行锁与父任务行锁串行化，测试断言一个 202、一个 409，数据库仅两条任务记录，父任务仍保留失败状态；`retry_of` 唯一约束作为兜底。
- 处理中删除录音的测试在 LLM 阻塞期间调用 DELETE，释放模型响应后确认录音和任务均未重新出现。
- 模拟文件删除失败时接口返回 `500 FILE_DELETE_FAILED`，删除标记保留，列表已隐藏该录音；修复后再次 DELETE 返回 204 并完成清理。
- 模拟数据库删除不可用时返回 `503 DB_UNAVAILABLE`，标记保留，恢复后再次 DELETE 完成清理。
- `cleanup_pending_deletions` 测试包含带删除标记的多条录音：其中一条文件删除失败时另一条仍被清理，失败记录保留标记；修复后再次清理完成，未标记删除的录音不受影响。启动流程会在 `recover_claims` 和消费者启动前调用该补偿逻辑。
