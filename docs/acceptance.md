# 需求核对与验收记录

[返回首页](../README.md) · [启动与配置](./setup.md) · [接口样例](../requests.http) · [自动化测试](../tests)

2026-12-26 在 Python 3.12、PostgreSQL 16 和 Docker Compose 环境复核。**P0 功能和工程要求均有对应实现，7 项选做均有实现，公网访问使用临时链接。** 本轮在隔离数据库和音频卷上验证接口，使用固定演示文本测试摘要，另用合成中文录音验证公网分享页的真实转写和摘要。未向云端发送用户的私人录音。

## 提交材料

| 要求 | 仓库入口与核对结果 |
|---|---|
| 第 1 页 · 仓库与完整历史 | [GitHub 仓库](https://github.com/jiangbo1209/ASR-text)可匿名读取。[提交历史](https://github.com/jiangbo1209/ASR-text/commits/main/)保留了初始化、建表、上传、后台处理、摘要、查询、重试、删除和部署等独立提交 |
| 第 1 页 · 运行与设计说明 | [README](../README.md)包括启动、流程图、表关系、取舍、重试、重启行为与限制，详细设计见[架构文档](./architecture.md) |
| 第 1 页 · 一键启动 | 使用模板在隔离项目执行 `docker compose up -d --build --wait`，API 和数据库均通过健康检查，无需手动建表 |
| 第 1 页 · 接口调试文件 | [requests.http](../requests.http)提供 24 条请求，覆盖 7 个业务接口和异常场景。用 VS Code REST Client 打开，按注释逐条执行 |
| 第 1 页 · 交付时间 | 期限从实际收到题目起算。Git 历史可以证明开发顺序，无法单独证明收题时间和对外提交时间 |

## 必做项

| 要求 | 验证内容 | 证据 |
|---|---|---|
| 第 1 页 · 上传与落盘 | `POST /v1/recordings` 接收 multipart 的 `file`，校验非空、后缀及大小。上限按 50 MiB 即 52,428,800 字节处理，超出 1 字节返回 413。文件落盘后同事务创建录音和任务，立即返回 202、两个 ID 和 `pending` | [上传测试](../tests/test_api.py) · [存储代码](../backend/app/services/storage.py) |
| 第 1～2 页 · 异步状态与模拟转写 | `pending → transcribing → summarizing → done`，异常在自动重试 3 次耗尽后进入 `failed`。默认 Mock 每次尝试等待 5～15 秒，单次失败概率 20%，成功返回固定原文。使用可控随机数验证时间与失败概率边界 | [转写测试](../tests/test_asr.py) · [自动重试测试](../tests/test_auto_retry.py) · [状态流转](../tests/test_pipeline.py) |
| 第 2 页 · 真实摘要 | 调用真实 LLM，校验 `summary`、`key_points`、`todos`。对超时、无效 JSON、字段类型错误及截断分别记录失败原因，自动重试耗尽后下一条任务仍可运行 | [模型测试](../tests/test_llm.py) · [流水线测试](../tests/test_pipeline.py) |
| 第 2 页 · 查询状态、列表、详情 | `GET /v1/tasks/{task_id}` 返回当前阶段。录音列表支持分页，按创建时间倒序并显示最新任务。详情在完成后返回 `transcript` 和 `result` | [查询测试](../tests/test_api.py) · [分页测试](../tests/test_recordings_list.py) |
| 第 2 页 · 失败重试 | `POST /v1/tasks/{task_id}/retry` 仅接受失败任务，保留旧任务。并发重试只创建一个后继，重复请求返回 409 并指向已有后继 | [重试测试](../tests/test_retry.py) |
| 第 2 页 · 删除 | `DELETE /v1/recordings/{id}` 清理文件、录音和关联任务。处理中删除后，迟到的结果不会重新写入 | [删除测试](../tests/test_delete.py) |
| 第 2 页 · 错误、日志与建表 | 错误响应的 `error` 对象包含 `code`、`message` 和 `request_id`。区分 400、404、409、413 等状态。日志可按 `task_id` 追踪任务，启动时按顺序执行三份迁移 SQL | [异常处理](../backend/app/errors.py) · [日志](./reference.md#recovery) · [SQL](../sql/001_init.sql) |

## 选做项

| 题号 | 内容 | 结论 |
|---|---|---|
| 1 | 失败指数退避重试 | 已完成。转写或摘要失败后保持原阶段并释放领取，按 1、2、4 秒退避最多重试 3 次，耗尽才置为 `failed`。计数与下次时间持久化，重启后继续等待；进入摘要阶段时重新计数。[测试](../tests/test_auto_retry.py) |
| 2 | 重启恢复 | 已验证。排队、转写和摘要阶段均有恢复路径，详见[恢复规则](./architecture.md#recovery) |
| 3 | SSE 摘要 | 已验证。[订阅接口](./reference.md#stream)推送模型生成片段，完成后返回已保存结果 |
| 4 | 上传幂等 | 已验证。[按文件哈希去重](./reference.md#idempotency)，同内容并发上传只产生一个录音和一个任务 |
| 5 | 并发限制 | 已验证。`WORKER_CONCURRENCY` 默认 1，测试设为 2 时，第三个任务保持排队，前两个任务释放名额后继续完成 |
| 6 | 单元及集成测试 | 已验证。覆盖状态流转、数据库约束、接口、CLI 和模型异常 |
| 7 | 可访问的公网服务 | [临时公网分享](./setup.md#share)已实测。通过 HTTPS 上传约 10 秒的合成中文录音，百炼转写和真实摘要返回会议时间、主题与待办，点击删除返回 204。当前链接随演示单独提供 |

<a id="tests"></a>
## 如何复核

**自动化测试**　隔离容器中运行 Ruff 和 pytest，静态检查通过，158 个测试通过，3 个真实后端测试默认跳过。单独开启真实摘要测试后通过，本轮未重跑 Whisper，百炼通过公网端到端联调验证。可在独立的测试项目中复跑，测试命令会下载开发依赖。以下项目名仅用于测试，请勿与已有部署共用。

```bash
docker compose -p asr-check --env-file .env.example up -d --wait db
docker compose -p asr-check --env-file .env.example run --rm --no-deps --build \\
  -v "$PWD/tests:/app/tests:ro" api sh -ec '
    python -m pip install -q --timeout 120 --target /tmp/dev ".[dev,bailian]"
    export PYTHONPATH=/tmp/dev
    /tmp/dev/bin/ruff check --no-cache backend tests
    python -m pytest -q -p no:cacheprovider
  '
docker compose -p asr-check --env-file .env.example down
```

**接口与重启恢复**　隔离环境覆盖 7 个接口。上传演示文件约 10 毫秒返回 202 和 `pending`，改名重传返回 200 和同一任务 ID。在 `transcribing` 阶段强制停止 API 容器，重启日志出现 `claims_recovered count=1`，原任务继续执行。非法页码返回 400，超出范围的正整数页码返回空列表。

**自动与手动重试**　不配置模型密钥时，转写成功后日志记录摘要重试间隔 1、2、4 秒，SSE 依次收到三次 `retry`，随后任务进入 `failed / LLM_NOT_CONFIGURED`。手动重试返回 202，重复请求返回 409。列表和详情指向新任务。删除返回 204，磁盘文件已清理，原录音和两条任务再查均为 404。

**数据库写入中断**　[故障注入测试](../tests/test_auto_retry.py)模拟转写提交成功后连接中断，以及安排重试、保存失败状态、写入最终摘要时连续三次断连。恢复后模型调用次数没有增加，后续任务仍能完成。不同原文或已失效的领取标记无法覆盖当前进度。

**真实摘要与 SSE**　用 Mock 的固定会议原文调用真实摘要模型。本次收到 13 条 `delta`，拼接解析后与 `done.result` 和录音详情一致，重连仅返回最终结果。[受控测试](../tests/test_summary_stream.py)在首个片段后暂停上游，确认两名订阅者在生成完成前已收到内容，其中一人断开不影响另一人。摘要重试会清除上次草稿。

**已有数据与真实转写**　本机 Docker 升级前后对录音表与任务表的原有字段进行校验，内容一致，6 条已完成录音的原文和结构化摘要均可读取。此前百炼 `qwen-audio-3.1-realtime-flash` 与真实摘要的联调已通过，单条样本不用于估算识别准确率或平均耗时。

**上传幂等实测**　[自动化测试](../tests/test_upload_idempotency.py)同时上传 12 份改名后的相同文件，得到 1 次 202 和 11 次 200。数据库中只有一条录音、一个任务，磁盘中只有一个文件。另验证同名不同内容、五种任务状态、手动重试、删除后重传、源文件缺失以及旧库已有重复录音时的升级行为。
