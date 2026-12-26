# 测试与验收

[首页](../README.md) · [调试请求](../requests.http) · [测试目录](../tests) · [提交历史](https://github.com/jiangbo1209/ASR-text/commits/main/)

<a id="tests"></a>

## 在隔离环境中复跑

2026-12-26 使用 Python 3.12、PostgreSQL 16 和 Docker Compose 复核。Ruff 检查通过，pytest **158 项通过，3 项跳过**。默认跳过真实摘要、Whisper 和百炼测试。

在仓库根目录执行下列命令。`asr-check` 是独立的测试项目名，首次构建和安装测试依赖需要联网。测试使用临时目录和单独的数据库 schema。

```bash
docker compose -p asr-check --env-file .env.example up -d --wait db
docker compose -p asr-check --env-file .env.example run --rm --no-deps --build \
  -v "$PWD/tests:/app/tests:ro" api sh -ec '
    python -m pip install -q --timeout 120 --target /tmp/dev ".[dev,bailian]"
    export PYTHONPATH=/tmp/dev
    /tmp/dev/bin/ruff check --no-cache backend tests
    python -m pytest -q -p no:cacheprovider
  '
docker compose -p asr-check --env-file .env.example down
```

如需单独调用真实服务，参见[摘要测试](../tests/test_real_llm.py)和[转写测试](../tests/test_real_asr.py)。在测试容器中按需设置 `RUN_REAL_LLM=1`、`RUN_REAL_ASR=1` 或 `RUN_REAL_BAILIAN=1`，并提供对应依赖和[模型配置](./setup.md#models)。转写测试还需把 `ASR_TEST_AUDIO` 指向容器可读取的录音。云端调用可能计费。

## 关键场景与测试入口

| 场景 | 核对结果 | 自动化测试 |
|---|---|---|
| 上传与存储 | 50 MiB 文件可上传，多 1 字节返回 413。慢转写不会阻塞上传响应 | [上传](../tests/test_api.py) · [流水线](../tests/test_pipeline.py) |
| 模拟与真实转写 | 检查 Mock 等待时间和失败概率边界，以及真实后端的加载、分段、鉴权和超时处理 | [转写](../tests/test_asr.py) · [百炼](../tests/test_bailian.py) |
| 摘要异常 | 区分超时、无效 JSON、字段类型错误和截断。失败后仍能处理下一条任务 | [模型适配](../tests/test_llm.py) · [流水线](../tests/test_pipeline.py) |
| 查询与分页 | 列表按创建时间倒序，同一录音只显示最新任务。未完成时详情不返回半成品 | [列表](../tests/test_recordings_list.py) · [详情](../tests/test_api.py) |
| 重试与恢复 | 自动退避跨重启保留，摘要恢复复用原文。并发手动重试只创建一个后继 | [自动重试](../tests/test_auto_retry.py) · [手动重试](../tests/test_retry.py) · [恢复](../tests/test_pipeline.py) |
| 上传幂等 | 12 份相同内容并发上传，1 次返回 202，11 次返回 200，仅保留一份文件和一个任务 | [去重](../tests/test_upload_idempotency.py) |
| 并发限制 | 并发数为 2 时，第三条任务等待前两条中的一条释放名额 | [排队](../tests/test_pipeline.py) |
| SSE 与命令行 | 两个订阅者均可在生成结束前收到片段，断开一方不影响另一方。重试时清空预览 | [事件流](../tests/test_summary_stream.py) · [终端](../tests/test_cli.py) |
| 删除与数据约束 | 清理文件和关联任务，丢弃迟到的模型结果，启动时补做中断的删除 | [删除](../tests/test_delete.py) · [数据库](../tests/test_store.py) |

<a id="demo"></a>

## 端到端联调记录

以下为独立联调样本，耗时仅代表单次请求。真实转写使用合成中文录音。

| 日期 | 环境 | 观察结果 |
|---|---|---|
| 2026-12-24 | Mock 转写与真实摘要 | 返回周五发布决定和两项待办。手动重试后旧任务仍可查询，重复重试返回 409 |
| 2026-12-24 | Whisper `small`，CPU / int8 | 完成转写与真实摘要，约 6 秒。转写存在同音字和繁简差异 |
| 2026-12-24 | 全新克隆与 Docker Compose | 空卷启动后自动建表，重启后仍能读取已完成的结果 |
| 2026-12-26 | 真实摘要与 SSE | 收到 13 个增量事件，拼接结果与最终事件及录音详情一致 |
| 2026-12-26 | 腾讯云 HTTPS，百炼转写与 DeepSeek 摘要 | 公网上传后约 14 秒返回原文、摘要、要点和待办。删除返回 204，再查详情返回 404 |

腾讯云演示由应用直接提供 HTTPS，公网 443 端口映射到容器的 8088 端口。完整链接随验收材料单独提供。演示环境限制录音列表访问，完整接口请在[本机按步骤验证](./reference.md#debug)。
