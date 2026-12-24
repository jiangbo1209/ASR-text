# ASR-text · 录音转写与智能摘要 API

客户端上传录音后，服务将音频保存到本地磁盘，在 PostgreSQL 中创建录音和任务并立即返回两个 ID。后台协程领取任务，先用 Mock ASR 模拟 5～15 秒转写（约 20% 概率失败），再用真实 LLM 生成一句话摘要、要点和待办。客户端轮询任务状态，完成后读取录音详情。

> **当前版本 · Day 3**　六个接口（上传、任务状态、重试、列表、详情、删除）和按本地路径上传处理的 `asr` CLI 均已实现。接口字段、错误码、表结构、恢复机制、测试明细和排错说明见 [详细参考](./docs/reference.md)。

[启动服务](#start) · [使用方式](#usage) · [架构设计](#design) · [测试](#tests) · [详细参考](./docs/reference.md)

<a id="start"></a>
## 1. 启动服务

开发环境：Python 3.12、PostgreSQL 16。以下命令在仓库根目录执行。

### 方式 A：Docker Compose（首次启动推荐）

需要已启动的 Docker。复制配置模板并填写 `POSTGRES_PASSWORD`（必填），要生成摘要时再填写 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`：

```bash
cp .env.example .env
docker compose up --build -d
```

容器会启动 PostgreSQL 16 和 API，自动创建数据库表，API 默认监听 `http://127.0.0.1:8000`。Compose 会自动把容器内数据库地址设为 `db:5432`，无需修改 `.env` 里的 `DB_HOST`、`DB_PORT`；音频保存在 `/data/audio` 卷，数据库保存在 `pgdata` 卷。常用命令：

```bash
docker compose ps
docker compose logs -f api
docker compose down      # 停止并保留数据卷
docker compose down -v   # 停止并删除数据库与音频数据
```

若 `8000` 端口被占用，可用 `API_PORT=18000 docker compose up --build -d` 启动。详细说明见 [详细参考 · Docker Compose](./docs/reference.md#docker)。

### 方式 B：已有 `.venv`、数据库和 `.env`

```bash
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

看到 `Application startup complete` 后，打开 [Swagger UI](http://127.0.0.1:8000/docs) 或直接使用 CLI / API。按 Ctrl+C 停止；下次启动会继续使用原数据库和音频目录，尚未结束的任务会继续处理。

### 方式 C：首次本地启动（不使用 Compose）

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
cp .env.example .env

# 示例：用 Docker 启动本地 PostgreSQL（也可复用已有 PostgreSQL）；请在 .env 填入相同密码
docker run -d --name asr-text-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_DB=asr_text -e POSTGRES_USER=asr_app -e POSTGRES_PASSWORD=your-password \
  -v asr-text-pgdata:/var/lib/postgresql/data postgres:16
```

编辑 `.env` 填写数据库连接和模型配置，然后按方式 B 启动 API。应用会自动创建音频目录，并按 [sql/001_init.sql](./sql/001_init.sql) 建表，无需手动初始化。

常用配置项（完整模板见 [.env.example](./.env.example)）：

| 配置项 | 说明 |
|---|---|
| `POSTGRES_PASSWORD` | 必填，数据库密码；Docker Compose 启动前必须填写 |
| `DB_HOST`、`DB_PORT`、`POSTGRES_DB`、`POSTGRES_USER` | PostgreSQL 连接信息，本地默认端口 `55432`；Compose 中自动使用 `db:5432` |
| `AUDIO_DIR` | 音频保存目录，默认 `./data/audio`；Compose 中固定为 `/data/audio` |
| `WORKER_CONCURRENCY` | 后台消费者协程数，默认 `1`；单实例部署不要启动多个 API 进程共用同一数据库 |
| `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` | OpenAI 兼容摘要模型；未填写时上传和查询仍可用，任务会在摘要阶段以 `LLM_NOT_CONFIGURED` 失败 |
| `LLM_TIMEOUT_SECONDS` | 摘要请求总超时秒数，默认 `30` |

<a id="usage"></a>
## 2. 使用方式

### CLI（按本地路径上传）

`.venv/bin/asr` 读取本地文件并以 `multipart/form-data` 上传给运行中的服务；也可用 `.venv/bin/python -m backend.app.cli` 调用。

```bash
# 上传并等待完成，输出转写、摘要、要点和待办（进度输出到 stderr）
.venv/bin/asr process ./meeting.wav

# 仅上传并返回 ID；随后可轮询任务或查看详情
.venv/bin/asr upload ./meeting.wav
.venv/bin/asr task <task_id> --watch
.venv/bin/asr show <recording_id>
```

| 子命令 | 作用 |
|---|---|
| `upload PATH` | 上传文件，立即返回 `recording_id`、`task_id`、`status` |
| `process PATH` | 上传并等待任务到终态，输出转写和摘要；失败退出码为 1 |
| `task TASK_ID [--watch]` | 查询任务状态，`--watch` 等待到 `done` 或 `failed` |
| `retry TASK_ID [--wait]` | 重试失败任务，`--wait` 等待新任务完成 |
| `list [--page --page-size]` | 分页查看录音及最新任务 |
| `show RECORDING_ID` | 查看录音详情和结果 |
| `delete RECORDING_ID` | 删除录音、音频文件及全部历史任务 |

所有子命令支持 `--base-url`（或环境变量 `ASR_BASE_URL`，默认 `http://127.0.0.1:8000`）、`--timeout`（默认 30 秒）和 `--json`；等待命令支持 `--poll-interval`、`--wait-timeout`。成功退出码为 0，失败为 1，错误信息输出到 stderr。完整参数与输出格式见 [详细参考 · CLI](./docs/reference.md#cli)。

### HTTP API

支持 `.wav`、`.mp3`、`.m4a`、`.aac`，文件不能为空且不超过 50 MiB。完整请求/响应示例和错误码见 [详细参考 · API](./docs/reference.md#api)、[requests.http](./requests.http) 和 Swagger UI。

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/v1/recordings` | 上传录音（`multipart/form-data`，字段 `file`），返回 202 和 `recording_id`、`task_id` |
| `GET` | `/v1/tasks/{task_id}` | 查询任务；状态为 `pending`、`transcribing`、`summarizing`、`done` 或 `failed` |
| `POST` | `/v1/tasks/{task_id}/retry` | 重试最新且无后继的 `failed` 任务，创建新任务并保留旧失败记录 |
| `GET` | `/v1/recordings?page=1&page_size=20` | 录音列表，按创建时间倒序并带最新任务；`page_size` 为 1～100 |
| `GET` | `/v1/recordings/{recording_id}` | 录音详情；最新任务成功时返回 `transcript` 和 `result`（`summary`、`key_points`、`todos`） |
| `DELETE` | `/v1/recordings/{recording_id}` | 删除录音、磁盘音频和全部关联任务，返回 204 |

请求失败时返回统一错误结构，`request_id` 与响应头 `X-Request-ID` 一致：

```json
{"error": {"code": "...", "message": "...", "request_id": "...", "details": {}}}
```

### 使用 curl 快速验证

```bash
# 上传（可把 ./meeting.wav 换成真实文件路径）
curl -F 'file=@./meeting.wav' http://127.0.0.1:8000/v1/recordings
# 用上传响应里的 ID 查询任务和详情
curl http://127.0.0.1:8000/v1/tasks/<task_id>
curl http://127.0.0.1:8000/v1/recordings/<recording_id>
```

<a id="design"></a>
## 3. 架构与技术取舍

```mermaid
flowchart LR
    C["客户端 / CLI / requests.http"] -->|上传、列表、详情、重试、删除| API["FastAPI 路由"]
    API --> S["录音与任务服务 · 上传/重试/删除"]
    S --> F["工作线程 · 校验分块写入 / 清理文件"]
    F -->|同目录重命名或删除| D[("本地音频目录")]
    S -->|事务创建、锁定、标记和删除| DB[("PostgreSQL")]
    S -->|提交后返回响应| C
    DB -->|FOR UPDATE SKIP LOCKED 领取| W["后台 asyncio 消费者"]
    W -->|确认文件存在| D
    W --> A["Mock ASR · 5～15 秒 / 20% 失败"]
    A -->|transcript 与 summarizing 一起提交| DB
    W -->|仅发送转写文本| L["真实 LLM HTTP API"]
    L --> V["解析 JSON 与校验三字段"]
    V -->|完整摘要与 done 一起提交| DB
    W -->|转写或摘要异常| DB
    API -->|分页、详情、任务查询| DB
```

| 设计决策 | 原因与边界 | 实现位置 |
|---|---|---|
| FastAPI 路由与业务逻辑分开 | 路由负责输入和响应，上传服务协调磁盘与事务。异常处理集中维护，便于所有接口复用 | [server.py](./backend/app/server.py)、[routers](./backend/app/routers)、[errors.py](./backend/app/errors.py) |
| 本地磁盘保存音频 | 不依赖对象存储。客户端文件名只用于展示，目录由配置决定，物理文件名由 UUID 与小写后缀组成。迁移服务时需一并迁移音频目录 | [storage.py](./backend/app/services/storage.py) |
| 工作线程写文件 | 同步文件操作放入线程池，每次读取 1 MiB，避免在事件循环中做大文件复制 | [recordings.py](./backend/app/services/recordings.py) |
| PostgreSQL 与 asyncpg | 连接池设置为 1～5 个连接。文件落盘后才获取连接、开启短事务；等待 ASR 或模型响应期间不占用事务 | [startup.py](./backend/app/startup.py)、[store.py](./backend/app/services/store.py) |
| 单进程 asyncio 消费者 | 启动 `WORKER_CONCURRENCY` 个常驻协程，用 `FOR UPDATE OF t SKIP LOCKED` 排他领取最早任务；数据库是唯一任务来源。**仅适用于单实例部署**，Uvicorn 固定单 worker | [pipeline.py](./backend/app/services/pipeline.py) |
| 可测试的 Mock ASR | 随机源和等待函数可注入；每次独立抽取 5～15 秒等待，再按 20% 概率失败，失败也模拟耗时 | [asr.py](./backend/app/services/asr.py) |
| 真实摘要适配器 | 复用单个 HTTPX 客户端；总超时覆盖请求全过程；区分超时、连接、鉴权、限流、上游异常和格式异常；只接受单个 JSON 对象及三个严格字段 | [llm.py](./backend/app/services/llm.py)、[prompts.py](./backend/app/templates/prompts.py) |
| 条件写回与领取标识 | 每次领取生成新 `claim_id`；写回同时检查任务 ID、领取标识、期望状态和录音未处于删除标记，受影响行数为 0 时丢弃过期结果 | [pipeline.py](./backend/app/services/pipeline.py)、[store.py](./backend/app/services/store.py) |
| 分页与最新任务查询 | 只读可重复读事务内同时统计总数和取页；`LATERAL` 按任务序号取最新一条，`created_at DESC, id DESC` 稳定排序，执行中删除通过 `deleting_at IS NULL` 过滤 | [store.py](./backend/app/services/store.py)、[recordings.py](./backend/app/routers/recordings.py) |
| 失败重试防重 | 事务先锁录音行再锁父任务行，检查状态、直接后继和最新任务；`retry_of` 唯一约束兜底，冲突返回 409 和 `details.task_id` | [tasks.py](./backend/app/services/tasks.py)、[store.py](./backend/app/services/store.py) |
| 删除标记与补偿 | 先提交 `deleting_at`，再删除根目录内目标文件，最后删除录音行并级联任务；文件或数据库失败保留标记，启动时先补偿再领取任务 | [recordings.py](./backend/app/services/recordings.py)、[startup.py](./backend/app/startup.py) |

**数据与一致性**　`recordings` 与 `tasks` 为一对多关系，完整表结构和约束见 [001_init.sql](./sql/001_init.sql) 与 [详细参考 · 表结构](./docs/reference.md#schema)。消费者按 `claim_id` 条件写回，过期结果或已删除录音的迟到结果会被丢弃；删除先写入 `deleting_at` 标记，再清理文件并删除录音记录，中途失败由下次删除或启动补偿继续；重启会释放处理中任务的领取标记并按原阶段续跑，详见 [详细参考 · 状态与恢复](./docs/reference.md#recovery)。

<a id="tests"></a>
## 4. 测试与排错

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check backend tests
RUN_REAL_LLM=1 .venv/bin/python -m pytest -q -s tests/test_real_llm.py
```

离线测试需要数据库账号在开发库中创建 schema 的权限，每个用例使用独立临时 schema。当前验证结果：**95 passed, 1 skipped**（真实模型测试默认跳过）。联调记录见 [docs/day2-acceptance.md](./docs/day2-acceptance.md)、[docs/day3-acceptance.md](./docs/day3-acceptance.md) 和 [docs/day4-acceptance.md](./docs/day4-acceptance.md)，测试覆盖明细和完整排错表见 [详细参考 · 测试与排错](./docs/reference.md#tests)。

常见排查：

- `LLM_NOT_CONFIGURED`：在 `.env` 填写模型配置并重启服务，然后用 retry 接口重试失败任务。
- 本地访问超时：如终端设置了代理，用 `curl --noproxy 127.0.0.1 ...` 验证直连。
- 数据库拒绝连接或测试提示 schema 权限不足：检查数据库状态、`.env` 凭据及账号建 schema 权限。
- 找不到 `.venv/bin/asr`：执行 `.venv/bin/python -m pip install -e .`，或改用 `.venv/bin/python -m backend.app.cli`。

<a id="roadmap"></a>
## 5. 已知限制

- **转写为 Mock**　按题目要求随机等待 5～15 秒、约 20% 失败并返回固定会议文本，不解析真实音频编码；真实摘要只接收该 Mock 转写文本。
- **文件校验**　只检查非空、大小和扩展名，不解析音频编码；重复上传相同内容会创建独立文件和任务。
- **单实例假设**　PostgreSQL 领取与条件写回可防止同一实例内多个消费者重复处理，但启动恢复和删除补偿假设单实例执行；不要多副本共用同一数据库。
- **清理边界**　不会扫描未关联的孤立文件或旧临时文件；上传幂等、自动退避重试、LLM 流式输出和公网部署尚未实现。

Day 3（API 与 CLI）已完成，Day 4（完整回归、一键启动与 Compose、全新克隆验收及交付检查）待执行；阶段计划见[开发计划](./阶段性的工作.md)，提交历史见[提交记录](https://github.com/jiangbo1209/ASR-text/commits/main/)。
