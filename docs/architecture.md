# 架构与数据表

[首页流程图](../README.md) · [表结构](#schema) · [并发上传](#upload) · [重试](#retry) · [重启恢复](#recovery) · [已知限制](#limits)

[FastAPI 路由](../backend/app/routers)负责接收请求和返回结果。[录音服务](../backend/app/services/recordings.py)完成文件落盘和数据库提交后就返回 ID，模型调用由[后台协程](../backend/app/services/pipeline.py)异步执行。客户端可以轮询任务，也可以[订阅摘要](./reference.md#stream)。

<a id="schema"></a>
<a id="data"></a>

## 一份录音与多次处理

例如，录音 R 的首次任务 T1 失败，用户手动重试后得到 T2。两条任务都指向 R，T2 的 `retry_of` 指向 T1。列表只展示一份录音和序号最大的任务，T1 仍可单独查询。

| 表 | 主要字段 | 作用 |
|---|---|---|
| `recordings` | `id`、`original_name`、`storage_key`、`size_bytes` | 录音主键、展示名、唯一的相对路径、文件字节数 |
| `recordings` | `content_sha256`、`created_at`、`deleting_at` | 内容指纹、列表排序时间、删除标记 |
| `tasks` | `id`、`recording_id`、`attempt_no`、`retry_of` | 任务主键、所属录音、处理序号、手动重试的父任务 |
| `tasks` | `status`、`claim_id`、`auto_retry_count`、`next_retry_at` | 当前阶段、领取标识、当前阶段重试次数、下次可执行时间 |
| `tasks` | `transcript`、`summary_json` | 转写文本与结构化摘要，只有 `done` 任务有完整摘要 |
| `tasks` | `failed_stage`、`error_code`、`error_message` | 最后失败的阶段、错误码和原因 |
| `tasks` | `created_at`、`started_at`、`updated_at`、`finished_at` | 创建、首次领取、更新和结束时间 |

[初始化脚本](../sql/001_init.sql)限制同一录音的处理序号唯一，部分唯一索引 `uq_tasks_active` 保证每份录音最多有一个未结束任务。`retry_of` 唯一，复合外键要求父任务属于同一录音。启动时还会依次执行[上传指纹迁移](../sql/002_upload_hash.sql)和[自动重试迁移](../sql/003_auto_retry.sql)。

<a id="upload"></a>

## 并发上传如何去重

1. [存储层](../backend/app/services/storage.py)在工作线程中分块写入临时文件，同时计算 SHA-256。文件校验通过后，在同一目录重命名为 UUID 加扩展名。
2. [数据库层](../backend/app/services/store.py)用指纹前 8 字节获取 PostgreSQL 事务级咨询锁。拿到锁后再查询完整的 32 字节指纹，因此并发上传能看到前一事务刚提交的记录。
3. 首次上传在一个事务里创建录音和任务。命中已有录音时锁定该行，读取最新任务并清理本次多余文件。原文件丢失时用相同内容补回。
4. 旧库允许保留重复录音。启动时为可读取的旧文件补算指纹，查询优先选择最新且未标记删除的记录。

磁盘和数据库无法共同提交。明确回滚时会尝试删除本次文件。提交途中断线时，服务按录音 ID 回查，无法确认结果时保留文件，避免误删。

<a id="retry"></a>

## 任务领取、写回与重试

后台协程通过 `FOR UPDATE OF t SKIP LOCKED` 跳过其他协程正在领取的任务。每次领取生成新的 `claim_id`，短事务提交后才调用模型。写回时同时检查任务 ID、领取标识、预期阶段和录音删除标记，丢弃已过期的结果。

| 情况 | 处理方式 |
|---|---|
| 转写成功 | 在一次提交中保存原文并切换到 `summarizing`，重置当前阶段的重试计数 |
| 摘要成功 | 完整结果通过校验后，与 `done` 状态一起提交 |
| 转写或摘要失败 | 沿用任务 ID，释放领取标识，分别等待 1、2、4 秒后重试当前阶段。每阶段最多尝试 4 次，耗尽后保存最后一次错误并置为 `failed` |
| [手动重试](../backend/app/services/tasks.py) | 依次锁定录音和父任务，确认最新任务已失败且没有后继，再新建 `pending` 任务，从转写开始执行 |
| 写入数据库时短暂断连 | 保留模型结果，仅重试写入。等待间隔从 0.2 秒倍增到最多 3 秒，数据库长时间不可用时该协程会持续等待 |

<a id="asr"></a>

## 转写与流式摘要

[转写适配器](../backend/app/services/asr.py)按[模型配置](./setup.md#models)选择后端。Whisper 首次使用时在线程中加载并缓存模型。[百炼适配器](../backend/app/services/bailian.py)把录音转为 16 kHz 单声道 PCM，分段通过 WebSocket 发送，仅拼接每段最终的转写结果。

[摘要客户端](../backend/app/services/llm.py)将[提示词](../backend/app/templates/prompts.py)和原文发给模型。它只接受包含 `summary`、`key_points` 和 `todos` 的 JSON 对象。摘要必须是非空字符串，两组列表允许为空，每项必须是非空字符串。

[流式缓存](../backend/app/services/summary_stream.py)按任务共享模型片段，每个订阅者独立记录读取位置。慢客户端不会阻塞生成，也不会触发额外模型请求。摘要重试会清空旧片段，完成事件在数据库提交之后发出。

<a id="recovery"></a>

## 重启与删除

[启动流程](../backend/app/startup.py)先补做未完成的删除，补算历史文件指纹，再释放旧进程的领取标识。任务 ID、自动重试次数和下次执行时间保持不变。

| 上次提交的状态 | 重启后的行为 |
|---|---|
| `pending` | 继续排队 |
| `transcribing` | 重新转写原文件 |
| `summarizing` | 读取已保存的原文，重新生成摘要。内存中的预览片段会丢失 |
| `done` 或 `failed` | 保留结果或错误，停止自动处理 |

删除录音时先提交 `deleting_at` 标记，停止展示和领取任务，再清理音频文件，最后删除录音并通过外键级联清理任务。清理失败时保留已提交的标记，可再次请求删除或等待服务重启后继续清理。

<a id="limits"></a>

## 已知限制

- 启动恢复和摘要广播依赖单进程。调整并发请使用 `WORKER_CONCURRENCY`，避免多个 API 实例共用同一数据库。
- 所有客户端共享录音和去重范围，服务没有用户级访问隔离。
- 上传阶段只检查扩展名、非空和大小，真实解码可能失败。百炼分段可能切断连续语句。
- 配置错误也会触发自动重试。外部请求超时、进程中断或删除录音时，模型服务可能已处理请求并计费。
- 服务不会自动扫描和删除无法关联到数据库记录的孤立文件。
