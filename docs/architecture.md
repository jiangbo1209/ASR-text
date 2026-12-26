# 架构与技术取舍

[返回首页](../README.md) · [部署与配置](./setup.md) · [接口参考](./reference.md#api) · [数据库约束](./reference.md#schema) · [已知限制](#limits)

## 请求与后台处理

上传请求只等待音频落盘和数据库事务提交。首次上传返回 HTTP 202，重复上传返回 HTTP 200 和已有任务状态。后台协程从任务表领取任务，先转写，再将转写文本发送给摘要服务。客户端重新连接后，可以按任务 ID 查询进度。

```mermaid
flowchart LR
    C["客户端 / CLI"] -->|上传、列表、详情、重试、删除| API["FastAPI 路由"]
    API --> S["录音与任务服务 · 上传/重试/删除"]
    S --> F["工作线程 · 校验分块写入 / 清理文件"]
    F -->|同目录重命名或删除| D[("本地音频目录")]
    S -->|内容去重、创建任务、标记和删除| DB[("PostgreSQL")]
    API -->|分页、详情、任务查询| DB
    DB -->|FOR UPDATE SKIP LOCKED 领取| W["后台 asyncio 消费者"]
    W -->|确认文件存在| D
    W --> A["ASR：默认 Mock 5～15 秒 / 20% 失败<br/>可选本地 Whisper 或百炼云端转写"]
    A -->|transcript 与 summarizing 一起提交| DB
    W -->|仅发送转写文本| L["真实 LLM HTTP API"]
    L -->|内容增量| B["进程内按任务广播"]
    B -->|SSE| C
    L --> V["解析 JSON 与校验三字段"]
    V -->|完整摘要与 done 一起提交| DB
    W -->|转写或摘要异常：1/2/4 秒退避，最多重试 3 次| DB
```

## 为什么选择 PostgreSQL 和 asyncio

音频和任务需要跨重启保留。将任务直接存入 PostgreSQL，可以在一次事务中写入录音和首个任务，避免数据库提交成功后还要向另一套队列投递消息。固定数量的 asyncio 协程负责等待模型调用，空闲时轮询任务表。这种方式便于单机部署，代价是存在轮询延迟，且启动恢复要求只有一个 API 进程。

| 设计决策 | 原因与边界 | 实现位置 |
|---|---|---|
| 路由与业务逻辑分开 | 路由负责输入和响应，服务协调磁盘与事务；错误处理集中维护 | [server.py](../backend/app/server.py)、[routers](../backend/app/routers)、[errors.py](../backend/app/errors.py) |
| 本地磁盘保存音频 | 不依赖对象存储；客户端文件名只用于展示，物理文件名由 UUID 生成 | [storage.py](../backend/app/services/storage.py) |
| 工作线程写文件 | 同步磁盘操作放入线程池，分块读写避免阻塞事件循环 | [recordings.py](../backend/app/services/recordings.py) |
| PostgreSQL 与 asyncpg | 文件落盘后才获取连接、开启短事务；等待 ASR 或模型响应期间不占事务 | [startup.py](../backend/app/startup.py)、[store.py](../backend/app/services/store.py) |
| 单进程 asyncio 消费者 | 用 `FOR UPDATE OF t SKIP LOCKED` 排他领取，数据库是唯一任务来源；仅适用于单实例部署 | [pipeline.py](../backend/app/services/pipeline.py) |
| 可切换 ASR 后端 | Mock 精确模拟 5～15 秒等待与 20% 失败；faster-whisper 在本地懒加载模型并缓存，百炼通过 WebSocket 接收音频并返回转写原文 | [asr.py](../backend/app/services/asr.py)、[bailian.py](../backend/app/services/bailian.py) |
| 真实摘要适配器 | 单个 HTTPX 客户端；总超时覆盖全过程；区分超时、连接、鉴权、限流、上游和格式异常 | [llm.py](../backend/app/services/llm.py)、[prompts.py](../backend/app/templates/prompts.py) |
| 条件写回与领取标识 | 每次领取生成新 `claim_id`；写回校验任务、领取标识、期望状态和录音未在删除中 | [pipeline.py](../backend/app/services/pipeline.py)、[store.py](../backend/app/services/store.py) |
| 自动退避重试 | 转写或摘要失败后保留阶段、释放领取并写入计数与 `next_retry_at`；按 1、2、4 秒指数退避，到期后才可重新领取，计数跨重启保留 | [pipeline.py](../backend/app/services/pipeline.py)、[store.py](../backend/app/services/store.py)、[003_auto_retry.sql](../sql/003_auto_retry.sql) |
| 分页与最新任务 | 只读事务内统计总数并分页；`LATERAL` 取每条录音最新任务，按时间与 ID 稳定排序 | [store.py](../backend/app/services/store.py)、[recordings.py](../backend/app/routers/recordings.py) |
| 失败重试防重 | 事务先锁录音行再锁父任务行，检查状态与后继；`retry_of` 唯一约束兜底 | [tasks.py](../backend/app/services/tasks.py)、[store.py](../backend/app/services/store.py) |
| 删除标记与补偿 | 先提交 `deleting_at`，再删除文件并级联删除任务；失败保留标记，下次删除或启动时继续清理 | [recordings.py](../backend/app/services/recordings.py)、[startup.py](../backend/app/startup.py) |

## 流式摘要如何与任务保持一致

[后台协程](../backend/app/services/pipeline.py)负责调用模型。每个任务在内存中共享一份[增量缓存](../backend/app/services/summary_stream.py)，每个订阅者单独记录已读位置。协程只追加内容并唤醒订阅者，不等待客户端读取。模型输出上限为 262,144 个字符，避免无限累积。最后一个生产者和订阅者释放引用后，缓存随之释放。

任务领取、阶段切换和结束时通知订阅者刷新数据库状态。连接空闲时每两秒检查一次，不持有长期数据库事务。摘要完整且校验成功、数据库写入提交后才发送 `done`。摘要失败并安排自动重试时，清空内存片段并递增 `generation`，向在线订阅者发送 `retry` 事件（含 `status`、`auto_retry_count`），让客户端丢弃旧草稿后再接收下一次尝试的 `delta`；不会把两次尝试的片段拼接。进程重启会丢弃预览，恢复任务时从已保存的原文重新生成摘要。该设计适用单实例，横向扩展时需要跨进程广播和独立的任务恢复协调机制。详见[事件协议](./reference.md#stream)。

<a id="data"></a>
## 录音、任务与重试

```mermaid
erDiagram
    RECORDINGS ||--|{ TASKS : contains
    TASKS o|--o| TASKS : retries
    RECORDINGS {
        uuid id PK
        text original_name
        text storage_key UK
        bigint size_bytes
        bytea content_sha256
        timestamptz created_at
        timestamptz deleting_at
    }
    TASKS {
        uuid id PK
        uuid recording_id FK
        int attempt_no
        uuid retry_of FK
        text status
        uuid claim_id
        int auto_retry_count
        timestamptz next_retry_at
        text transcript
        jsonb summary_json
    }
```

一份录音只有一个文件，可以有多次处理记录。第一次上传得到录音 R 和任务 T1。若 T1 失败，重试时创建 T2，沿用 R 的文件并记录 `retry_of = T1`。录音列表仍只显示一行，最新状态取 T2。再次请求重试 T1 会得到 HTTP 409，响应的 `error.details.task_id` 指向 T2。

自动重试不创建新任务，而是在同一任务上记录 `auto_retry_count` 与 `next_retry_at`，等待期间释放 `claim_id`。图中列出主要字段。[完整表结构](./reference.md#schema) 包含失败原因、时间戳和索引说明。应用启动时按顺序执行[初始化 SQL](../sql/001_init.sql)、[内容指纹迁移](../sql/002_upload_hash.sql)和[自动重试迁移](../sql/003_auto_retry.sql)。

## 上传幂等如何处理并发

1. [存储层](../backend/app/services/storage.py)在分块写入时计算文件内容的 SHA-256。文件名、路径、multipart 边界和上传时间不参与计算。
2. [数据库层](../backend/app/services/store.py)在事务内用指纹前 8 字节获取 PostgreSQL 事务级咨询锁。锁只用于让同一内容的检查按顺序执行，实际匹配比较全部 32 字节。相同前缀最多导致短暂等待。
3. 在 `READ COMMITTED` 下，拿到锁后单独发起查询，能看到前一个上传事务刚提交的记录。未命中时创建录音和首个任务，一起提交后释放锁。若前一事务回滚，等待者可以正常创建。
4. 命中时锁定录音行，再查询最新任务，避免与删除或重试交错。删除本次上传的多余文件，源文件丢失时用本次相同内容补回。没有新增任务，因此不会重新调用转写和摘要服务。

历史记录可能有相同内容，索引允许保留这些记录。首次升级时只给尚无指纹且可读取的文件补算，按创建时间和 ID 倒序选择最新的可用记录。去重由上传事务保证，直接绕过 API 写数据库不受此锁保护。

<a id="recovery"></a>
## 服务重启后会怎样

启动时先补做中断的删除，再释放上个进程留下的任务领取标记。任务 ID 保持不变，恢复位置取决于数据库中最后一次成功提交的状态。

| 重启前的状态 | 恢复行为 |
|---|---|
| `pending` | 留在队列中，等待消费者领取 |
| `transcribing` | 重新转写同一份文件；若处于自动重试等待期，保留计数和到期时间，到期前不领取 |
| `summarizing` | 复用已保存的转写文本，再次请求摘要。若上一次已发出请求，可能重复计费；自动重试等待期同样跨重启保留 |
| `done`、`failed` | 保留结果或错误信息，不自动重跑；失败后可手动重试创建新任务 |
| 录音正在删除 | 继续清理文件与关联数据，删除标记生效期间不再领取该录音的任务 |

磁盘操作与 PostgreSQL 无法共享一个事务。明确回滚时，上传服务尝试删除本次文件。如果提交时断线，会先回查数据库。无法确认是否已提交时保留文件，避免误删。详见[故障处理与日志](./reference.md#recovery)。

<a id="limits"></a>
## 已知限制与未完成项

- **默认转写为 Mock**：不解析真实音频内容，只模拟耗时、失败概率并返回固定会议文本，因此无转写语义准确率要求。
- **Whisper 本地转写**：需要安装 `.[asr]` 或 Compose `INSTALL_ASR=1`，首次加载模型需访问 Hugging Face 或提供本地模型目录；CPU 推理速度取决于模型大小与机器性能。
- **百炼转写**　音频按播放速度发送至云端，可能产生费用。连续发言跨越分段边界时可能切断词句。
- **文件校验边界**：只校验非空、大小和扩展名，不解析音频编码；内容完全相同才会复用。改变容器元数据或重新编码可能改变文件字节。
- **单实例假设**：启动恢复和删除补偿假设单实例执行，不要多副本共用同一数据库。
- **清理与增强能力**：不会扫描未关联的孤立文件或旧临时文件；鉴权尚未实现。
- **自动重试边界**：转写和摘要阶段的任何异常都会自动重试，包括未配置模型、鉴权失败、非法 JSON、源文件缺失等确定性错误，每阶段共尝试 4 次，退避合计 7 秒，另加处理与排队时间，耗尽后才进入 `failed`。退避固定为 1、2、4 秒，无抖动、不解析上游 `Retry-After`，常量只能改代码调整。转写和摘要各自最多重试 3 次（每阶段最多 4 次调用）；超时场景可能已经发出请求，重试将重复调用真实 ASR 或摘要模型并计费。
- **重试可观测性与等待操作**：公开接口不增加重试次数字段，等待期间只显示原阶段，手动重试返回 409 `TASK_NOT_FAILED`；仅日志 `task_retry_scheduled` / `task_retry_exhausted` 和 SSE `retry` 事件可观察。SSE 客户端需处理 `retry` 并丢弃旧草稿。
- **公网分享**　[独立分享页](./setup.md#share)使用单独的数据库和录音卷，访客通过随机链接使用服务。网关限制写请求并阻止列出全部录音。链接持有者仍能使用模型额度，相同文件会复用结果，请只分享给可信人员。
- **数据库写入中断**　连接中断、超时或事务冲突时，协程保留已有结果，只重试数据库写入，间隔从 0.2 秒倍增至最多 3 秒。数据库长时间不可用时，该协程会持续等待。若其他错误导致连失败状态也无法保存，日志会记录 `worker_process_error`，其他任务继续处理。修复故障后重启 API 可恢复该任务。
