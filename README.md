# ASR-text · 录音转写与智能摘要 API

上传一段录音，服务立即返回 `recording_id` 和 `task_id`，后台按 `pending → transcribing → summarizing → done` 异步处理；完成后可查询转写文本、一句话摘要、要点和待办。支持 `.wav`、`.mp3`、`.m4a`、`.aac`（≤ 50 MiB）。

## 实现状态

| 能力 | 状态 | 说明 |
|---|---|---|
| 转写 | 默认 Mock，可选真实 ASR | 题目 PDF 明确“不要求接入真实 ASR”。默认 `ASR_BACKEND=mock` 按要求等待 5～15 秒、约 20% 概率失败并返回固定会议文本；设置 `ASR_BACKEND=faster_whisper` 后启用开源 `faster-whisper` 本地真实识别 |
| 摘要 | 已实现真实 LLM | 调用 OpenAI 兼容 `/chat/completions` 并校验结构化 JSON，不是 Mock。未配置 `LLM_*` 时任务会在摘要阶段以 `LLM_NOT_CONFIGURED` 失败 |
| 接口与 CLI | 已完成 | 上传、任务查询、失败重试、列表分页、详情、删除 6 个接口；`asr` CLI 支持本地文件上传、轮询和结果查看 |
| 一键部署 | 已完成 | 推荐 `docker compose up -d --build` 一条命令启动 API 和 PostgreSQL，默认监听 `0.0.0.0:8000`，可供其他机器访问 |

> 默认保留 Mock 转写是为了贴合题目要求并保证离线测试稳定；真实转写是可选增强。接口字段、错误码、表结构、恢复机制和排错见 [详细参考](./docs/reference.md)。

[快速开始](#quick-start) · [配置](#config) · [使用方式](#usage) · [架构与取舍](#design) · [测试](#tests) · [详细参考](./docs/reference.md)

<a id="quick-start"></a>
## 1. 快速开始

开发环境：Python 3.12、PostgreSQL 16。以下命令均在仓库根目录执行。

### 一条命令部署（Docker Compose，推荐）

在服务器上克隆仓库后直接执行：

```bash
docker compose up -d --build
```

Compose 会自动构建并启动 API 与 PostgreSQL 16、自动建表，并把数据库、音频和模型缓存保存到 `pgdata`、`audio`、`models` 卷。端口默认监听 `0.0.0.0:8000`，其他机器可直接访问：

- Swagger UI：`http://<服务器公网 IP>:8000/docs`
- API 地址：`http://<服务器公网 IP>:8000`
- 云服务器需在安全组/防火墙放行 TCP `8000`；仅本机访问可执行 `API_BIND=127.0.0.1 docker compose up -d --build`

需要真实摘要时，先执行 `cp .env.example .env`，填写 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`（可按需设置 `ASR_*`、`POSTGRES_PASSWORD` 等），再执行 `docker compose up -d --build`。本地已有 `.env` 时可直接复用；不配置 LLM 也能启动，但任务会在摘要阶段以 `LLM_NOT_CONFIGURED` 失败。

```bash
docker compose ps
docker compose logs -f api
docker compose down      # 停止并保留数据卷
docker compose down -v   # 停止并删除数据卷
```

若 `8000` 端口被占用，可用 `API_PORT=18000 docker compose up -d --build`。Compose 详情见 [详细参考 · Docker Compose](./docs/reference.md#docker)。

### 本地启动

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'     # 需要真实转写时改为 '.[dev,asr]'
cp .env.example .env

# 示例：用 Docker 启动本地 PostgreSQL（也可复用已有实例），密码需与 .env 一致
docker run -d --name asr-text-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_DB=asr_text -e POSTGRES_USER=asr_app -e POSTGRES_PASSWORD=your-password \
  -v asr-text-pgdata:/var/lib/postgresql/data postgres:16
```

编辑 `.env` 后启动 API：

```bash
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

看到 `Application startup complete` 即可使用。应用启动时自动创建音频目录，并按 [sql/001_init.sql](./sql/001_init.sql) 建表，无需手动初始化。

<a id="config"></a>
## 2. 配置

完整模板见 [.env.example](./.env.example)；本地 `.env` 不应提交。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `POSTGRES_PASSWORD` | Compose 默认开发密码 | 数据库密码；公网部署建议在 `.env` 自行设置随机密码 |
| `API_BIND`、`API_PORT` | `0.0.0.0`、`8000` | Compose 对外监听地址与宿主机端口；仅本机访问可设 `API_BIND=127.0.0.1` |
| `DB_HOST`、`DB_PORT`、`POSTGRES_DB`、`POSTGRES_USER` | `127.0.0.1`、`55432`、`asr_text`、`asr_app` | 本地 PostgreSQL 连接；Compose 内自动改为 `db:5432` |
| `AUDIO_DIR` | `./data/audio` | 音频磁盘目录；Compose 内为 `/data/audio` |
| `WORKER_CONCURRENCY` | `1` | 后台消费者协程数；单实例部署不要启动多个 API 进程共用同一数据库 |
| `ASR_BACKEND` | `mock` | `mock` 或 `faster_whisper` |
| `ASR_MODEL` | `small` | faster-whisper 模型名或本地模型目录 |
| `ASR_DEVICE`、`ASR_COMPUTE_TYPE` | `cpu`、`int8` | faster-whisper 推理设备与精度 |
| `ASR_LANGUAGE` | 空 | 留空自动识别语言；中文录音建议设为 `zh` |
| `ASR_DOWNLOAD_ROOT` | 空 | 模型缓存目录；Compose 默认使用 `/models` 卷 |
| `INSTALL_ASR` | `0` | Compose 构建参数；设为 `1` 时安装 `faster-whisper` 可选依赖 |
| `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` | 空 | OpenAI 兼容摘要模型；未填写时任务在摘要阶段以 `LLM_NOT_CONFIGURED` 失败 |
| `LLM_TIMEOUT_SECONDS` | `30` | 摘要请求总超时秒数 |

开启真实转写：

```bash
# 本地：安装可选依赖，并在 .env 设置 ASR_BACKEND=faster_whisper（建议 ASR_LANGUAGE=zh）
.venv/bin/python -m pip install -e '.[asr]'

# Docker Compose：在 .env 设置 INSTALL_ASR=1、ASR_BACKEND=faster_whisper 后重新构建
docker compose up -d --build
```

首次真实转写会从 Hugging Face 下载模型并缓存；网络受限时可配置代理，或把 `ASR_MODEL` 指向已下载的本地模型目录。实现细节见 [详细参考 · 转写与摘要](./docs/reference.md#asr)。

<a id="usage"></a>
## 3. 使用方式

### CLI

本地使用 CLI 时先激活虚拟环境，之后直接运行 `asr`：

```bash
source .venv/bin/activate
asr process ./meeting.wav        # 上传、等待完成并输出转写和摘要
asr upload ./meeting.wav         # 仅上传，返回 recording_id、task_id、status
asr task <task_id> --watch       # 查询任务，--watch 等到终态
asr show <recording_id>          # 查看录音详情与处理结果
asr list --page 1 --page-size 20 # 分页查看录音与最新任务
asr retry <task_id> --wait       # 重试失败任务
asr delete <recording_id>        # 删除录音、音频和关联任务
```

连接远程服务时加 `--base-url http://<服务器公网 IP>:8000`（或设置 `ASR_BASE_URL`）。所有子命令支持 `--base-url`、`--timeout` 和 `--json`；完整参数见 [详细参考 · CLI](./docs/reference.md#cli)。

### API 调试文件

打开仓库根目录的 [requests.http](./requests.http)。文件包含 **22 条请求**，覆盖 6 个业务接口。安装 VS Code 扩展 REST Client（`humao.rest-client`），启动服务后按需修改文件顶部的 `@baseUrl`，在每条请求上方点击 **Send Request**。

| 请求编号 | 操作 | 核对结果 |
|---|---|---|
| 1～4 | 上传、轮询任务、查列表和详情 | 上传返回 202。后续请求自动读取上传响应中的两个 ID。重复执行第 2 条直到终态，成功后第 4 条应包含原文和摘要 |
| 5～7 | 原任务失败时重试 | 第 5 条返回 202 后，用第 6 条查新任务。第 7 条重复请求原任务，预期 409。原任务已成功时可跳过本组 |
| 8～12 | 可选清理与复查 | **第 8 条会删除最近一次成功上传所引用的文件、录音和全部任务。** 确认后再执行。删除后查询应返回 404，第 11 条仅在重试成功创建新任务后使用 |
| 13～22 | 独立的异常请求 | 检查非法扩展名、缺文件、分页越界参数、资源不存在和 UUID 格式错误 |

默认 Mock 转写可直接使用内置测试字节。真实转写时，将第 1 条请求里的 `upload-test-payload` 整行替换为 `< ./meeting.wav`，把音频放在调试文件旁。若服务未配置真实 LLM，转写成功后会得到 `LLM_NOT_CONFIGURED`，可用来验证失败重试。请逐条执行，避免轮询结束前误触清理操作。

### HTTP API

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/v1/recordings` | 上传录音（`multipart/form-data`，字段 `file`），返回 202 和录音、任务 ID |
| `GET` | `/v1/tasks/{task_id}` | 查询任务状态和失败原因 |
| `POST` | `/v1/tasks/{task_id}/retry` | 重试最新且无后继的失败任务，创建新任务并保留历史 |
| `GET` | `/v1/recordings?page=1&page_size=20` | 录音列表，按创建时间倒序并附带最新任务 |
| `GET` | `/v1/recordings/{recording_id}` | 录音详情；最新任务成功时返回 `transcript` 和 `result` |
| `DELETE` | `/v1/recordings/{recording_id}` | 删除录音、磁盘音频和全部关联任务，返回 204 |

```bash
curl -F 'file=@./meeting.wav' http://127.0.0.1:8000/v1/recordings
curl 'http://127.0.0.1:8000/v1/tasks/<task_id>'
curl 'http://127.0.0.1:8000/v1/recordings/<recording_id>'
```

状态流转为 `pending → transcribing → summarizing → done`，任一阶段异常进入 `failed`。统一错误结构为 `{"error": {"code", "message", "request_id", "details"}}`；完整字段、错误码和响应示例见 [详细参考 · API](./docs/reference.md#api)。

<a id="design"></a>
## 4. 架构与技术取舍

```mermaid
flowchart LR
    C["客户端 / CLI"] -->|上传、列表、详情、重试、删除| API["FastAPI 路由"]
    API --> S["录音与任务服务 · 上传/重试/删除"]
    S --> F["工作线程 · 校验分块写入 / 清理文件"]
    F -->|同目录重命名或删除| D[("本地音频目录")]
    S -->|事务创建、锁定、标记和删除| DB[("PostgreSQL")]
    API -->|分页、详情、任务查询| DB
    DB -->|FOR UPDATE SKIP LOCKED 领取| W["后台 asyncio 消费者"]
    W -->|确认文件存在| D
    W --> A["ASR：默认 Mock 5～15 秒 / 20% 失败<br/>可选 faster-whisper 本地真实转写"]
    A -->|transcript 与 summarizing 一起提交| DB
    W -->|仅发送转写文本| L["真实 LLM HTTP API"]
    L --> V["解析 JSON 与校验三字段"]
    V -->|完整摘要与 done 一起提交| DB
    W -->|转写或摘要异常| DB
```

| 设计决策 | 原因与边界 | 实现位置 |
|---|---|---|
| 路由与业务逻辑分开 | 路由负责输入和响应，服务协调磁盘与事务；错误处理集中维护 | [server.py](./backend/app/server.py)、[routers](./backend/app/routers)、[errors.py](./backend/app/errors.py) |
| 本地磁盘保存音频 | 不依赖对象存储；客户端文件名只用于展示，物理文件名由 UUID 生成 | [storage.py](./backend/app/services/storage.py) |
| 工作线程写文件 | 同步磁盘操作放入线程池，分块读写避免阻塞事件循环 | [recordings.py](./backend/app/services/recordings.py) |
| PostgreSQL 与 asyncpg | 文件落盘后才获取连接、开启短事务；等待 ASR 或模型响应期间不占事务 | [startup.py](./backend/app/startup.py)、[store.py](./backend/app/services/store.py) |
| 单进程 asyncio 消费者 | 用 `FOR UPDATE OF t SKIP LOCKED` 排他领取，数据库是唯一任务来源；仅适用于单实例部署 | [pipeline.py](./backend/app/services/pipeline.py) |
| 可切换 ASR 后端 | Mock 精确模拟 5～15 秒等待与 20% 失败；faster-whisper 在工作线程懒加载模型并缓存，异常映射为 `ASR_*` 错误码 | [asr.py](./backend/app/services/asr.py)、[config.py](./backend/app/config.py) |
| 真实摘要适配器 | 单个 HTTPX 客户端；总超时覆盖全过程；区分超时、连接、鉴权、限流、上游和格式异常 | [llm.py](./backend/app/services/llm.py)、[prompts.py](./backend/app/templates/prompts.py) |
| 条件写回与领取标识 | 每次领取生成新 `claim_id`；写回校验任务、领取标识、期望状态和录音未在删除中 | [pipeline.py](./backend/app/services/pipeline.py)、[store.py](./backend/app/services/store.py) |
| 分页与最新任务 | 只读事务内统计总数并分页；`LATERAL` 取每条录音最新任务，按时间与 ID 稳定排序 | [store.py](./backend/app/services/store.py)、[recordings.py](./backend/app/routers/recordings.py) |
| 失败重试防重 | 事务先锁录音行再锁父任务行，检查状态与后继；`retry_of` 唯一约束兜底 | [tasks.py](./backend/app/services/tasks.py)、[store.py](./backend/app/services/store.py) |
| 删除标记与补偿 | 先提交 `deleting_at`，再删除文件并级联删除任务；失败保留标记，下次删除或启动时继续清理 | [recordings.py](./backend/app/services/recordings.py)、[startup.py](./backend/app/startup.py) |

### 表结构设计

建表脚本见 [sql/001_init.sql](./sql/001_init.sql)，应用启动时自动执行。

| 表 | 关键字段 | 约束与设计要点 |
|---|---|---|
| `recordings` | `id`、`original_name`、`storage_key`、`size_bytes`、`created_at`、`deleting_at` | 主键 UUID；`storage_key` 唯一；`original_name` 仅用于展示，物理文件名为 UUID；`deleting_at` 标记删除中并在查询中隐藏，启动时补偿清理；`ix_recordings_recent` 支持按创建时间倒序分页 |
| `tasks` | `id`、`recording_id`、`attempt_no`、`retry_of`、`status`、`claim_id`、`transcript`、`summary_json`、`failed_stage`、`error_code`、`error_message`、`created_at`、`started_at`、`updated_at`、`finished_at` | 外键关联录音并级联删除；`(recording_id, attempt_no)` 唯一；`retry_of` 唯一防止重复重试；部分唯一索引 `uq_tasks_active` 保证每条录音最多一条活动任务；检查约束保证状态、领取标识、转写、摘要和失败字段一致；`ix_tasks_ready` 供消费者按入队顺序领取 |

数据表完整字段、约束和重启恢复规则见 [详细参考 · 表结构](./docs/reference.md#schema) 与 [详细参考 · 状态与恢复](./docs/reference.md#recovery)。

<a id="tests"></a>
## 5. 测试与验证

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check backend tests

# 可选真实后端冒烟测试（默认跳过）
RUN_REAL_LLM=1 .venv/bin/python -m pytest -q -s tests/test_real_llm.py
RUN_REAL_ASR=1 ASR_TEST_AUDIO=./meeting.wav ASR_MODEL=tiny ASR_LANGUAGE=zh \
  .venv/bin/python -m pytest -q -s tests/test_real_asr.py
```

当前结果：**106 passed, 2 skipped**（真实 LLM 与真实 ASR 冒烟测试默认跳过），另已分别显式运行通过。离线测试需要数据库账号在开发库中创建 schema 的权限，每个用例使用独立临时 schema。

联调记录：[docs/day2-acceptance.md](./docs/day2-acceptance.md)、[docs/day3-acceptance.md](./docs/day3-acceptance.md)、[docs/day4-acceptance.md](./docs/day4-acceptance.md)、[docs/asr-acceptance.md](./docs/asr-acceptance.md)。测试覆盖明细和排错表见 [详细参考 · 测试与排错](./docs/reference.md#tests)。

<a id="roadmap"></a>
## 6. 已知限制

- **默认转写为 Mock**：不解析真实音频内容，只模拟耗时、失败概率并返回固定会议文本，因此无转写语义准确率要求。
- **真实转写为可选依赖**：需要安装 `.[asr]` 或 Compose `INSTALL_ASR=1`，首次加载模型需访问 Hugging Face 或提供本地模型目录；CPU 推理速度取决于模型大小与机器性能。
- **文件校验边界**：只校验非空、大小和扩展名，不解析音频编码；重复上传相同内容会创建独立文件和任务。
- **单实例假设**：启动恢复和删除补偿假设单实例执行，不要多副本共用同一数据库。
- **清理与增强能力**：不会扫描未关联的孤立文件或旧临时文件；上传幂等、自动退避重试、LLM 流式输出和鉴权尚未实现。
- **公网部署**：已支持一条命令对外监听，但仓库不包含预置的公网实例地址；需在自有服务器执行启动命令并放行 `8000` 端口。按题目要求未实现鉴权，公网部署时请通过安全组或防火墙控制访问来源。

提交历史见 [GitHub 提交记录](https://github.com/jiangbo1209/ASR-text/commits/main/)。
