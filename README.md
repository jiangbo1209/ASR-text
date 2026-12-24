# ASR-text · 录音转写与智能摘要 API

客户端上传录音后，服务将音频保存到本地磁盘，在 PostgreSQL 中创建录音和任务，并返回两个 ID。客户端用 `task_id` 查询处理进度，用 `recording_id` 标识原始录音。

> **当前版本 · Day 1**　可验证上传、落盘、任务创建、状态查询和重启后数据保留。当前没有后台消费者，上传成功后任务会保持 `pending`。无需填写模型密钥，也无需等待转写结果。

[启动服务](#start) · [验证上传与查询](#demo) · [接口与错误码](#api) · [架构与技术取舍](#design) · [表结构](#schema) · [重启与失败处理](#recovery) · [测试与排错](#tests) · [未完成项](#roadmap)

<a id="start"></a>
## 1. 启动服务

以下命令适用于 macOS / Linux，在仓库根目录执行。开发验证环境为 Python 3.12、PostgreSQL 16。**已有本地环境直接用 A，首次克隆选 B 或 C。**

### A. 已有虚拟环境、数据库和 `.env`

确认 PostgreSQL 正在运行，执行下面这一条命令。若数据库容器已停止，先用 `docker ps -a` 查名称，再执行 `docker start 容器名`。

```bash
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

看到 `Application startup complete` 后，打开 [Swagger UI](http://127.0.0.1:8000/docs) 或直接[验证上传](#demo)。按 Ctrl+C 停止 API。下次启动继续使用原数据库和音频目录。

### B. 首次克隆，使用独立的 Docker 开发库

需要 Git、Python 3.12 和已启动的 Docker。宿主机的 `55432` 和 `8000` 端口应空闲。如果已经有 PostgreSQL，跳到 C。

```bash
git clone https://github.com/jiangbo1209/ASR-text.git
cd ASR-text
```

在新目录中**整段执行一次**。命令会创建虚拟环境、安装依赖、生成随机数据库密码、启动 PostgreSQL，待数据库就绪后启动 API。已有 `.env` 时会退出，避免覆盖配置。容器和数据卷分别使用 `asr-text-pg` 和 `asr-text-pgdata`，请确认没有同名旧环境。

```bash
bash <<'SETUP'
set -eu
test ! -e .env || { echo '已有 .env，请按 A 或 C 启动'; exit 1; }
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
umask 077
export POSTGRES_PASSWORD="$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(24))')"
sed "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$POSTGRES_PASSWORD/" .env.example > .env
docker run -d --name asr-text-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_DB=asr_text -e POSTGRES_USER=asr_app -e POSTGRES_PASSWORD \
  -v asr-text-pgdata:/var/lib/postgresql/data postgres:16
for i in {1..60}; do
  if docker exec asr-text-pg pg_isready -q -h 127.0.0.1 -U asr_app -d asr_text; then
    exec .venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
  fi
  sleep 1
done
echo '数据库尚未就绪，请查看 docker logs asr-text-pg'
exit 1
SETUP
```

此方式只将数据库放在 Docker 中，API 在宿主机运行。后续按 A 启动即可。使用 `docker stop asr-text-pg` 停止开发库，使用 `docker start asr-text-pg` 恢复。保留数据卷和 `.env`，重新生成密码不会修改旧库的凭证。

### C. 首次克隆，复用已有 PostgreSQL

准备一个独立的开发库和能在该库 `public` schema 中建表的账号。按 B 的第一步克隆项目，在仓库根目录执行以下命令。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
test -f .env || cp .env.example .env
```

按下表编辑 `.env`，然后执行 A 的启动命令。应用会创建音频目录、初始化连接池、在事务中执行 [sql/001_init.sql](./sql/001_init.sql)。**无需手动建表**。初始化失败时服务不会接收请求。

| 变量 | 示例或默认值 | 如何填写 |
|---|---|---|
| `DB_HOST`、`DB_PORT` | `127.0.0.1`、`55432` | 宿主机访问 Docker 时使用映射端口，直接连接本机 PostgreSQL 时按实际端口填写 |
| `POSTGRES_DB` | `asr_text` | 已存在的数据库名 |
| `POSTGRES_USER`、`POSTGRES_PASSWORD` | `asr_app`、空 | 填实际账号和非空密码。B 会自动生成密码 |
| `AUDIO_DIR` | `./data/audio` | 进程可写的目录。相对路径以启动命令所在目录为基准 |
| `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` | 空 | 后续摘要服务预留，当前版本不会读取或调用 |
| `LLM_TIMEOUT_SECONDS` | `30` | 预留的模型调用超时秒数，当前未生效 |

配置模板见 [.env.example](./.env.example)，依赖见 [pyproject.toml](./pyproject.toml)。同名进程环境变量优先于 `.env`。请勿将实际凭证、个人录音或本地数据目录提交到仓库。

<a id="demo"></a>
## 2. 验证上传与查询

保留 API 运行的终端，另开一个终端进入仓库根目录。可以使用 [requests.http](./requests.http) 或以下命令，任选一种。

**VS Code REST Client**　按顺序执行调试文件中的第 1、2 条请求。第 2 条会读取第 1 条响应中的 `task_id`。接着执行第 3～5 条，依次应得到非法后缀 400、任务不存在 404、非法 UUID 400。

**命令行**　下面的示例使用非空测试字节验证上传协议，无需自备音频或安装 jq。每次成功上传都会新增一份文件及一条任务。

```bash
base=http://127.0.0.1:8000
result=$(printf 'upload-test-payload' | curl -fsS \
  -F 'file=@-;filename=meeting.wav' "$base/v1/recordings")
printf '%s\n' "$result"
task_id=$(printf '%s' "$result" | .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["task_id"])')
curl -i "$base/v1/tasks/$task_id"
```

检查上传响应和查询响应中的两个 ID 是否分别相同，查询应返回 `attempt_no: 1` 和 `status: "pending"`。在默认目录 `data/audio/` 下可以找到以录音 ID 命名的 `.wav` 文件。若要验证持久化，在第一个终端重启 API，回到第二个终端只重跑最后一条查询命令。

使用真实文件时，把路径换成本机文件，并让 curl 自动设置 multipart 边界。

```bash
curl -i -F 'file=@./meeting.wav' http://127.0.0.1:8000/v1/recordings
```

<a id="api"></a>
## 3. 接口约定

### `POST /v1/recordings`　上传一份录音

请求类型为 `multipart/form-data`，文件字段名为 `file`。文件不能为空，大小上限为 **52,428,800 字节（50 MiB，含上限）**。只取最后一个扩展名，接受 `.wav`、`.mp3`、`.m4a`、`.aac`，忽略大小写。`meeting.WAV` 可以通过，`meeting.wav.exe` 会被拒绝。

**HTTP 202 Accepted** 表示文件已落盘、录音和首条任务已提交。客户端无需等待后续处理。以下 ID 和时间为示例。

```json
{
  "recording_id": "19c976a4-94ae-49cc-a66a-8d960afcad8b",
  "task_id": "6cbf83f1-d6d3-4a37-a7e3-1b1f2ad3df0c",
  "status": "pending"
}
```

### `GET /v1/tasks/{task_id}`　读取任务状态

路径参数使用上传响应中的 **`task_id`**。两个 ID 都是 UUID，误传 `recording_id` 通常会得到 404。正常查询返回 **HTTP 200 OK**。

```json
{
  "task_id": "6cbf83f1-d6d3-4a37-a7e3-1b1f2ad3df0c",
  "recording_id": "19c976a4-94ae-49cc-a66a-8d960afcad8b",
  "attempt_no": 1,
  "status": "pending",
  "error": null,
  "created_at": "2026-12-24T01:50:38.892406Z",
  "updated_at": "2026-12-24T01:50:38.892406Z"
}
```

`attempt_no` 是该录音的处理序号，从 1 开始。`created_at` 和 `updated_at` 是任务时间。查询成功与任务执行成功分别判断，已有失败记录会以 HTTP 200 返回，`status` 为 `failed`，`error` 包含 `stage`、`code` 和 `message`。

### 请求失败时如何定位

例如上传错误后缀时，服务返回 HTTP 400。响应头 `X-Request-ID` 与错误体中的 `request_id` 相同，可用于检索服务日志。

```json
{
  "error": {
    "code": "INVALID_EXTENSION",
    "message": "只支持 wav、mp3、m4a 和 aac。",
    "request_id": "8d41266dbb764147acca7f90570aeab9",
    "details": {}
  }
}
```

| HTTP | 错误码 | 检查项 |
|---|---|---|
| 400 | `FILE_REQUIRED`、`INVALID_EXTENSION` | 字段名、空文件、文件名和最后一个后缀 |
| 400 | `INVALID_ID`、`INVALID_REQUEST` | UUID 格式或其他请求参数 |
| 404 | `TASK_NOT_FOUND` | 任务 ID 是否存在，关联录音是否已标记删除 |
| 413 | `FILE_TOO_LARGE` | 按文件内容字节数计量，multipart 边界不计入大小 |
| 500 | `FILE_WRITE_FAILED`、`INTERNAL_ERROR` | 音频目录权限、磁盘空间、数据库写入异常 |
| 503 | `DB_UNAVAILABLE` | 运行期间的数据库连接错误或超时，先检查数据库状态 |

<a id="design"></a>
## 4. 架构与技术取舍

下图只展示当前可执行的请求路径。上传在数据库提交后返回，查询直接读取已提交的任务。

```mermaid
flowchart TD
    C["客户端"] -->|POST /v1/recordings| U["录音路由"]
    U --> S["上传服务 · 生成两个 UUID"]
    S --> F["工作线程 · 校验并分块写入临时文件"]
    F -->|同目录重命名| D[("本地音频目录")]
    D -->|落盘成功| T["同一事务写入 recordings 和 tasks"]
    T -->|提交| P[("PostgreSQL")]
    P -->|提交成功| A["202 · 两个 ID 与 pending"]
    T -->|明确回滚| X["清理本次文件并返回错误"]
    C -->|GET /v1/tasks/:task_id| Q["任务路由"]
    Q -->|按任务 ID 关联录音查询| P
    P -->|查询结果| R["200 · 任务状态或 404 · 未找到"]
```

| 设计决策 | 原因与边界 | 实现位置 |
|---|---|---|
| FastAPI 路由与业务逻辑分开 | 路由负责输入和响应，上传服务协调磁盘与事务。异常处理集中维护，便于所有接口复用 | [server.py](./backend/app/server.py)、[routers](./backend/app/routers)、[errors.py](./backend/app/errors.py) |
| 本地磁盘保存音频 | 不依赖对象存储。客户端文件名只用于展示，目录由配置决定，物理文件名由 UUID 与小写后缀组成。迁移服务时需一并迁移音频目录 | [storage.py](./backend/app/services/storage.py) |
| 工作线程写文件 | 同步文件操作放入线程池，每次读取 1 MiB。避免在事件循环中做大文件复制。框架接收 multipart 后才执行此检查，超大请求仍可能占用临时空间 | [recordings.py](./backend/app/services/recordings.py) |
| PostgreSQL 与 asyncpg | 连接池设置为 1～5 个连接。文件落盘后才获取连接、开启短事务，避免上传期间占用数据库连接 | [startup.py](./backend/app/startup.py)、[store.py](./backend/app/services/store.py) |
| 任务状态持久化 | API 重启后仍能按 ID 查询。计划由固定数量的 asyncio 消费者从任务表领取任务，减少额外队列依赖。单实例恢复和并发领取仍需实现及验证 | [状态机与调度设计](./阶段性的工作.md#state) |

目录组织参考 [MeetingToText](https://github.com/a76854/MeetingToText) 的路由、模型与服务分层。本项目围绕录音和任务两种资源设计接口，使用独立的 PostgreSQL 双表存储。

<a id="schema"></a>
## 5. 表结构与一致性

一份音频对应一条 `recordings` 记录。每次处理对应一条 `tasks` 记录，设计上允许一份录音保留多次处理历史。Day 1 只创建首个任务。完整约束及索引以 [001_init.sql](./sql/001_init.sql) 为准。

| 表 | 字段与类型 | 用途 |
|---|---|---|
| `recordings` | `id uuid`，`original_name text`，`storage_key text` | 主键、去掉目录的展示名、唯一的相对存储路径 |
| `recordings` | `size_bytes bigint`，`created_at timestamptz`，`deleting_at timestamptz` | 文件字节数、录音创建时间、预留的删除标记 |
| `tasks` | `id uuid`，`recording_id uuid`，`attempt_no integer`，`retry_of uuid` | 任务主键、录音外键、序号、直接父任务。初次处理时父任务为空 |
| `tasks` | `status text`，`claim_id uuid` | 当前阶段和预留的消费者领取标识 |
| `tasks` | `transcript text`，`summary_json jsonb` | 转写文本和摘要。完成时摘要须含字符串 `summary` 及数组 `key_points`、`todos` |
| `tasks` | `failed_stage`、`error_code`、`error_message`，均为 text | 仅失败任务填写，保留失败前阶段、错误码和消息 |
| `tasks` | `created_at`、`updated_at`、`started_at`、`finished_at`，均为 timestamptz | 创建、更新、开始、结束时间。只有完成或失败才有结束时间 |

**数据库保证的约束**

- 录音外键阻止孤立任务。删除录音行会级联删除任务行，磁盘文件仍需由应用清理。
- `(recording_id, attempt_no)` 唯一。同一录音可以有多条历史任务，部分唯一索引 `uq_tasks_active` 限制最多一条处于排队、转写或摘要阶段。
- `retry_of` 唯一且通过复合外键指向同一录音的任务，可防止同一父任务产生多个后继。是否允许重试、父任务是否失败仍须由后续业务逻辑检查。
- `ix_tasks_ready` 和 `ix_recordings_recent` 分别为后续任务领取和录音倒序分页预留。初始化脚本可重复执行，但不会自动升级已有表结构。

<a id="recovery"></a>
## 6. 任务状态、重启与失败处理

数据库和响应模型已定义五种状态。目标路径为 `pending → transcribing → summarizing → done`，准备、转写或摘要阶段均可进入 `failed`。**当前上传只会产生 `pending`。**

| 场景 | 当前行为 |
|---|---|
| 成功返回 202 后重启 | 数据在 PostgreSQL 和音频目录中保留。使用同一数据库即可继续查询，任务不会自动推进 |
| 库中已有处理中或终态任务 | 启动不会修改阶段、清除领取标记或重放任务。查询按已有状态返回，当前没有断点恢复 |
| 文件无效或写入失败 | 不创建录音或任务，清理临时文件。应用无法写入时检查音频目录权限和磁盘空间 |
| 落盘后第二条 INSERT 失败 | 两次插入一起回滚，应用尝试移除已落盘的文件。清理失败会记录 `cleanup_failed` |
| 提交时连接中断 | 按录音 ID 回查。若确认已提交则返回原 ID。若无法确认则保留文件并记录异常，避免误删已提交的录音 |
| 进程在落盘与建记录之间退出 | 可能残留临时文件或无记录的正式文件，尚未实现自动清理 |

排查上传时，从响应头的 `X-Request-ID` 找到 `upload_started`，取得录音和任务 ID。用录音 ID 查看 `audio_saved`，再确认是否出现 `task_created` 或 `commit_confirmed`。出现 `commit_unknown` 时先核对数据库和文件，重复上传可能创建新任务。

在开发库中可用下面的只读查询核对最近 5 条任务及相对文件名。

```sql
SELECT r.id AS recording_id, r.storage_key, r.size_bytes,
       t.id AS task_id, t.attempt_no, t.status, t.created_at
FROM recordings AS r
JOIN tasks AS t ON t.recording_id = r.id
ORDER BY t.created_at DESC, t.id DESC
LIMIT 5;
```

<a id="tests"></a>
## 7. 测试与排错

在仓库根目录运行。测试需要连接开发库，数据库角色需有在该库中创建 schema 的权限。每个用例使用随机命名的独立 schema，执行后清理；上传测试使用临时文件目录。

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check backend tests
```

| 验证入口 | 覆盖范围 |
|---|---|
| [test_api.py](./tests/test_api.py) | 四种允许后缀、大小写和路径处理、缺失或空文件、扩展名伪装、50 MiB 上下各 1 字节及恰好等于上限、磁盘故障、第二条插入失败、任务查询和错误结构 |
| [test_store.py](./tests/test_store.py) | 重复初始化、外键、活动任务唯一性、完成态约束、重复后继和级联删除 |
| [requests.http](./requests.http) | 直接对运行中的 API 验证上传、关联查询、非法文件、未知 ID 和错误 ID 格式 |

Day 1 在 Python 3.12、PostgreSQL 16 上验证了 **16 个测试**。另用独立开发库完成首次启动、上传、查询、重启和文件核对。

| 现象 | 排查方法 |
|---|---|
| 找不到 `python3.12` | 如果已有 `.venv`，用 `.venv/bin/python -V` 检查版本并按 A 启动。新环境可将创建虚拟环境的命令换成本机 Python 3.12 的实际路径 |
| 数据库拒绝连接或密码错误 | 先看 `docker ps -a` 和 `docker port 容器名`，再核对库名、账号、密码及终端中是否有同名环境变量。保留旧数据卷时沿用初始化时的密码 |
| API 正常但测试提示 schema 权限不足 | 建表和创建 schema 所需权限不同。改用可创建 schema 的专用开发库账号 |
| 服务已启动，访问本地地址却超时 | 若终端配置了代理，可用 `curl --noproxy 127.0.0.1 http://127.0.0.1:8000/openapi.json` 验证直连 |
| 任务一直是 `pending` | 当前没有消费者，验证两个 ID 与文件后即可停止轮询。填写 API Key 不会启动后台处理 |

<a id="roadmap"></a>
## 8. 已知限制与后续计划

- **文件校验**只检查非空、大小和扩展名，不解析音频编码。重复上传相同内容会创建独立文件和任务。
- **数据恢复**依赖数据库和本地音频目录同时保留。跨存储的异常清理、处理中任务恢复、上传幂等尚未实现。
- **部署范围**为本机开发和接口验收。当前未提供鉴权，示例只监听本机地址。仓库暂未提供完整的 Docker Compose 一键部署文件。

| 阶段 | 待交付内容 |
|---|---|
| Day 2 | 后台消费、Mock ASR（随机等待 5～15 秒、约 20% 失败）、真实 LLM 摘要、超时与格式校验、`GET /v1/recordings/{id}` |
| Day 3 | `GET /v1/recordings` 分页与最新任务状态、`POST /v1/tasks/{task_id}/retry` 失败重试与防重、`DELETE /v1/recordings/{id}` 文件和关联数据清理 |
| Day 4 | 完整回归、Compose 一键启动、六个接口的调试示例及全新克隆验收 |

阶段验收条件、状态机和选做项见[开发计划](./阶段性的工作.md)。每次交付的实际改动可在[提交历史](https://github.com/jiangbo1209/ASR-text/commits/main/)中查看。
