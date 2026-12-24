# ASR-text · 录音转写与智能摘要 API

客户端上传录音后，服务将音频保存到本地磁盘，在 PostgreSQL 中创建录音和任务并立即返回两个 ID。后台协程领取任务，先用 Mock ASR 模拟 5～15 秒转写（约 20% 概率失败），再用真实 LLM 生成一句话摘要、要点和待办。客户端轮询任务状态，完成后读取录音详情。

> **当前版本 · Day 3**　六个必做接口均已实现：上传、任务状态查询、录音列表分页、录音详情、失败任务重试和删除录音。删除录音会清理本地文件并级联删除全部历史任务，同时保留删除标记用于失败补偿和启动恢复。转写是题目要求的 Mock 行为，摘要调用真实模型；未配置模型时服务仍可启动，但任务会在摘要阶段以 `LLM_NOT_CONFIGURED` 失败，不会静默改用假摘要。另提供命令行工具 `asr`，可直接按本地文件路径上传并等待处理结果。

[启动服务](#start) · [最短体验路径](#demo) · [接口与错误码](#api) · [架构与技术取舍](#design) · [表结构与一致性](#schema) · [状态、重启与失败](#recovery) · [测试与排错](#tests) · [已知限制](#roadmap)

<a id="start"></a>
## 1. 启动服务

以下命令适用于 macOS / Linux，在仓库根目录执行。开发验证环境为 Python 3.12、PostgreSQL 16。**已有本地环境直接用 A，首次克隆选 B 或 C。**

### A. 已有虚拟环境、数据库和 `.env`

确认 PostgreSQL 正在运行，执行下面这一条命令。若数据库容器已停止，先用 `docker ps -a` 查名称，再执行 `docker start 容器名`。

```bash
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

看到 `Application startup complete` 后，打开 [Swagger UI](http://127.0.0.1:8000/docs) 或直接[验证完整流程](#demo)。按 Ctrl+C 停止 API。下次启动继续使用原数据库和音频目录，尚未结束的任务会继续处理。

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

此方式只将数据库放在 Docker 中，API 在宿主机运行。`.env` 中的模型配置默认为空；要体验完整成功流程，按 C 的说明填写 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY` 后重启 API。后续按 A 启动即可，使用 `docker stop asr-text-pg` 停止开发库，使用 `docker start asr-text-pg` 恢复。保留数据卷和 `.env`，重新生成密码不会修改旧库的凭证。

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
| `WORKER_CONCURRENCY` | `1` | 后台消费者协程数量。单实例演示保持 1；可设为 3 验证并发上限，但不要同时启动多个 API 进程共用同一数据库 |
| `LLM_BASE_URL` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | OpenAI 兼容的模型服务地址。2026-12-24 验证组合为下方模型与地址，可按实际服务替换 |
| `LLM_MODEL` | `deepseek-v4.1-flash-1214` | 支持 `response_format: json_object` 的文本模型。仅摘要转写文本，不发送音频 |
| `LLM_API_KEY` | 空 | 模型服务凭证。不会写入日志或响应，也不要提交到 Git |
| `LLM_TIMEOUT_SECONDS` | `30` | 一次摘要请求从发起到读完响应的总超时，超时记为 `LLM_TIMEOUT` |

配置模板见 [.env.example](./.env.example)，依赖见 [pyproject.toml](./pyproject.toml)。同名进程环境变量优先于 `.env`。请勿将实际凭证、个人录音或本地数据目录提交到仓库。

<a id="demo"></a>
## 2. 最短体验路径

### 命令行工具（按本地路径上传与处理）

`.venv/bin/asr` 是对 HTTP API 的封装：读取本地文件路径并以 `multipart/form-data` 上传给运行中的服务，不需要手工拼 curl 或复制 ID。虚拟环境通过可编辑安装注册该命令；新环境执行 `.venv/bin/python -m pip install -e .` 后生效，也可用 `.venv/bin/python -m backend.app.cli` 代替 `.venv/bin/asr`。

```bash
# 按路径上传并等待处理完成，输出转写、摘要、要点和待办（进度输出到 stderr）
.venv/bin/asr process ./meeting.wav

# 只上传并立即返回 recording_id / task_id；随后可轮询任务或查看详情
.venv/bin/asr upload ./meeting.wav
.venv/bin/asr task <task_id> --watch
.venv/bin/asr show <recording_id>
```

| 子命令 | 作用 |
|---|---|
| `upload PATH` | 读取本地文件并上传，立即打印 `recording_id`、`task_id` 和 `status` |
| `process PATH` | 上传文件并轮询任务到终态；`done` 时打印转写和摘要，`failed` 时退出码为 1 |
| `task TASK_ID [--watch]` | 查询任务状态；`--watch` 持续轮询直到 `done` 或 `failed` |
| `retry TASK_ID [--wait]` | 重试失败任务；`--wait` 等待新任务完成并打印结果 |
| `list [--page N --page-size N]` | 分页查看录音及最新任务状态 |
| `show RECORDING_ID` | 查看录音详情、转写和摘要结果 |
| `delete RECORDING_ID` | 删除录音、音频文件及全部关联任务 |

所有子命令支持 `--base-url`（默认读取环境变量 `ASR_BASE_URL`，未设置时为 `http://127.0.0.1:8000`）、`--timeout`（单次 HTTP 请求超时秒数，默认 30）和 `--json`（向 stdout 输出机器可读 JSON；进度与错误仍写到 stderr）。等待类子命令还支持 `--poll-interval`（默认 1 秒）和 `--wait-timeout`（默认 180 秒）。成功返回退出码 0；HTTP/网络失败、参数错误、等待超时或任务失败返回 1，并在 stderr 给出中文原因或重试建议。

```bash
# 指定服务地址与 JSON 输出，便于脚本集成
ASR_BASE_URL=http://127.0.0.1:8000 .venv/bin/asr process ./meeting.wav --json
.venv/bin/asr list --page 1 --page-size 10 --json
.venv/bin/asr retry <task_id> --wait
```

### 使用 curl 验证协议

保留 API 运行的终端，另开一个终端进入仓库根目录。以下示例使用非空测试字节验证协议并走完整条 Mock ASR → 真实摘要链路，无需自备音频或安装 jq。**Mock ASR 每次随机等待 5～15 秒并有约 20% 概率失败**；失败时可调用重试接口或重新上传。

```bash
base=http://127.0.0.1:8000
result=$(printf 'upload-test-payload' | curl -fsS \
  -F 'file=@-;filename=meeting.wav' "$base/v1/recordings")
printf '%s\n' "$result"
recording_id=$(printf '%s' "$result" | .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["recording_id"])')
task_id=$(printf '%s' "$result" | .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["task_id"])')

while :; do
  task=$(curl -fsS "$base/v1/tasks/$task_id")
  printf '%s\n' "$task"
  status=$(printf '%s' "$task" | .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["status"])')
  case "$status" in done|failed) break ;; esac
  sleep 1
done
curl -fsS "$base/v1/recordings/$recording_id"
```

预期过程：上传立即返回 **202** 和 `pending`；随后任务依次进入 `transcribing`（Mock ASR 5～15 秒）和 `summarizing`（真实 LLM 请求），最终为 `done`。此时详情 JSON 的 `transcript` 是固定 Mock 会议文本，`result` 包含 `summary`、`key_points`、`todos`。若随机转写失败，任务为 `failed`，`error.stage` 为 `transcribing`、`error.code` 为 `ASR_MOCK_FAILED`；可执行下方重试命令继续同一录音，或重新上传一份。

```bash
# 查看录音列表（按创建时间倒序，含每条录音的最新任务）
curl -fsS "$base/v1/recordings?page=1&page_size=20"
# 仅当 $task_id 对应的任务为 failed 且是最新任务时调用；成功返回 202 和新任务 ID
retry=$(curl -fsS -X POST "$base/v1/tasks/$task_id/retry")
printf '%s\n' "$retry"
# 删除录音：清理音频文件并级联删除该录音的全部历史任务，返回 204 空响应体
curl -i -X DELETE "$base/v1/recordings/$recording_id"
```

**VS Code REST Client**　按顺序执行 [requests.http](./requests.http) 中的请求。上传请求保存两个 ID；后续可直接查询任务、列表、详情、失败重试和删除；文件中同时包含非法后缀、非法分页、未知 ID 与非法 ID 格式等错误样例。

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

路径参数使用上传响应中的 **`task_id`**。正常查询返回 **HTTP 200 OK**。客户端建议每 1～2 秒轮询一次，到达 `done` 或 `failed` 后停止。

```json
{
  "task_id": "23f94338-5041-4a8e-9289-cbacfcbd5191",
  "recording_id": "4ceaa36d-0ee5-484d-9140-abada3dae3b4",
  "attempt_no": 1,
  "status": "summarizing",
  "error": null,
  "created_at": "2026-12-24T02:24:38.416738Z",
  "updated_at": "2026-12-24T02:24:45.304605Z"
}
```

`attempt_no` 是该录音的处理序号，从 1 开始。任务到达终态后，`status` 为 `done` 或 `failed`；失败任务的查询仍是 HTTP 200，由 `error` 表达任务失败，不会让查询接口返回 500。

```json
{
  "task_id": "22222222-2222-4222-8222-222222222222",
  "recording_id": "11111111-1111-4111-8111-111111111111",
  "attempt_no": 1,
  "status": "failed",
  "error": {
    "stage": "summarizing",
    "code": "LLM_TIMEOUT",
    "message": "摘要生成超时，可重试。"
  },
  "created_at": "2026-12-24T02:00:00Z",
  "updated_at": "2026-12-24T02:00:38Z"
}
```

后台错误码及含义：

| 阶段 | 错误码 | 含义 |
|---|---|---|
| `transcribing` | `ASR_MOCK_FAILED` | 命中 Mock ASR 的 20% 失败概率，未调用摘要模型 |
| `transcribing` | `ASR_EMPTY_RESULT` | 转写结果为空，不会发起无效摘要请求 |
| `transcribing` / `summarizing` | `SOURCE_FILE_MISSING` | 任务关联的音频文件不存在，需重新上传 |
| `summarizing` | `LLM_NOT_CONFIGURED` | 缺少模型地址、模型名或密钥，不会静默改用模拟摘要 |
| `summarizing` | `LLM_TIMEOUT`、`LLM_CONNECT_FAILED` | 总时限超时或连接模型服务失败 |
| `summarizing` | `LLM_AUTH_FAILED`、`LLM_RATE_LIMITED`、`LLM_UPSTREAM_ERROR` | 鉴权失败、限流或上游异常，不输出原始响应体和凭证 |
| `summarizing` | `LLM_TRUNCATED`、`LLM_EMPTY_RESPONSE`、`LLM_INVALID_RESPONSE` | 输出被截断、正文为空或外层响应缺少必要字段 |
| `summarizing` | `LLM_INVALID_JSON`、`LLM_SCHEMA_INVALID` | 正文不是单个合法 JSON 对象，或三字段类型/非空校验失败 |

### `POST /v1/tasks/{task_id}/retry`　重试失败任务

路径参数使用失败任务的 **`task_id`**，无请求体。只有状态为 `failed`、属于未删除录音、仍是最新任务且没有直接后继的任务可以重试。成功返回 **HTTP 202 Accepted**，创建新的 `pending` 任务，旧任务的失败状态和原因保持不变；新任务从转写阶段重新执行，沿用同一份音频文件。

```json
{
  "recording_id": "11111111-1111-4111-8111-111111111111",
  "task_id": "33333333-3333-4333-8333-333333333333",
  "retry_of": "22222222-2222-4222-8222-222222222222",
  "status": "pending"
}
```

- 失败码：任务不存在或录音清理中为 `404 TASK_NOT_FOUND`；非失败状态为 `409 TASK_NOT_FAILED`；同一失败任务已有后继或旧失败任务再次重试为 `409 TASK_ALREADY_RETRIED`，并在 `details.task_id` 返回已有后继任务 ID；源文件缺失为 `409 SOURCE_FILE_MISSING`。
- 重复与并发：事务先锁录音行再锁原任务行，检查直接后继和最新任务；数据库还以 `retry_of` 唯一约束兜底。两个并发请求只会创建一个后继，另一个返回 409 并指向已有新任务。
- 重试后的列表和详情以新任务作为最新任务，录音总数不变、原有排序不变；历史失败任务仍可按 ID 查询失败原因。

### `GET /v1/recordings?page=1&page_size=20`　录音列表

按录音创建时间倒序分页（时间相同按录音 ID 倒序），只返回未处于删除标记中的录音。`page` 默认为 1、需大于等于 1；`page_size` 默认为 20、范围为 1～100，分页参数非法返回 `400 INVALID_PAGE`。超出最后一页返回 200、空 `items` 和正确的 `total`。每条录音只出现一次，`latest_task` 取该录音 `attempt_no` 最大的任务，因此多次重试不会增加录音总数或改变原顺序。

```json
{
  "page": 1,
  "page_size": 20,
  "total": 1,
  "items": [
    {
      "recording_id": "11111111-1111-4111-8111-111111111111",
      "original_name": "meeting.wav",
      "size_bytes": 1048576,
      "created_at": "2026-09-08T08:00:00Z",
      "latest_task": {
        "task_id": "33333333-3333-4333-8333-333333333333",
        "attempt_no": 2,
        "status": "transcribing"
      }
    }
  ]
}
```

### `GET /v1/recordings/{recording_id}`　读取录音详情

路径参数使用上传响应中的 **`recording_id`**。返回录音元数据、最新任务状态，以及**最新任务成功完成时**的原文和三字段摘要。未完成或失败时 `transcript` 和 `result` 都为 `null`，失败原因通过任务查询获取；因此不会暴露半成品。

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

### `DELETE /v1/recordings/{recording_id}`　删除录音

已完成、失败、排队、转写中和摘要中的录音都支持删除。成功返回 **HTTP 204 No Content**，响应体为空。处理顺序为：先在事务中锁录音行、记录 `storage_key` 并设置 `deleting_at`（已有标记时继续清理）后提交；再仅删除音频根目录内由系统生成的目标文件（文件已不存在视为清理完成）；最后在事务中按录音 ID 与删除标记删除主记录，外键级联删除全部历史任务。完成后：

- 列表中不再出现该录音，录音详情和所有历史任务查询都返回 `404`，再次 `DELETE` 返回 `404 RECORDING_NOT_FOUND`。
- 音频文件已从磁盘移除，数据库不再有该录音或其任务。
- 文件清理失败返回 `500 FILE_DELETE_FAILED`，保留 `deleting_at` 标记，普通查询隐藏该录音；修复后再次 `DELETE` 或重启服务都会继续清理。
- 数据库暂不可用返回 `503 DB_UNAVAILABLE`，标记同样保留。服务启动时会在启动消费者前扫描带删除标记的录音并继续清理，日志记录补偿数量与失败原因。
- 删除期间后台消费者不再领取该录音；正在进行的转写或摘要若迟到返回，写回时会检查录音删除标记并丢弃结果，不会把录音或任务写回。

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

重复重试同一失败任务时，`details.task_id` 指向已创建的后继任务：

```json
{
  "error": {
    "code": "TASK_ALREADY_RETRIED",
    "message": "该失败任务已有后续任务，请查询新的任务。",
    "request_id": "req-demo-07",
    "details": {"task_id": "33333333-3333-4333-8333-333333333333"}
  }
}
```

| HTTP | 错误码 | 检查项 |
|---|---|---|
| 400 | `FILE_REQUIRED`、`INVALID_EXTENSION` | 字段名、空文件、文件名和最后一个后缀 |
| 400 | `INVALID_ID`、`INVALID_REQUEST` | 路径中的任务/录音 UUID 格式或其他请求参数 |
| 400 | `INVALID_PAGE` | `page` 是否大于等于 1、`page_size` 是否在 1～100 的整数范围内 |
| 404 | `TASK_NOT_FOUND`、`RECORDING_NOT_FOUND` | 资源 ID 是否存在，关联录音是否已删除或标记删除 |
| 409 | `TASK_NOT_FAILED`、`TASK_ALREADY_RETRIED`、`SOURCE_FILE_MISSING` | 任务状态、已有后继或源音频文件是否满足重试条件 |
| 413 | `FILE_TOO_LARGE` | 按文件内容字节数计量，multipart 边界不计入大小 |
| 500 | `FILE_WRITE_FAILED`、`FILE_DELETE_FAILED`、`INTERNAL_ERROR` | 音频目录权限、磁盘空间、文件清理或未预期异常 |
| 503 | `DB_UNAVAILABLE` | 运行期间的数据库连接错误或超时，先检查数据库状态 |

后台调用失败通过任务状态和 `error.stage` 表达。已经返回的 202 不会在后台失败后变成 500。面向客户端的错误消息不包含密钥、SQL、绝对文件路径或堆栈。

<a id="design"></a>
## 4. 架构与技术取舍

```mermaid
flowchart LR
    C["客户端 / requests.http"] -->|上传、列表、详情、重试、删除| API["FastAPI 路由"]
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
| 工作线程写文件 | 同步文件操作放入线程池，每次读取 1 MiB。避免在事件循环中做大文件复制。框架接收 multipart 后才执行此检查，超大请求仍可能占用临时空间 | [recordings.py](./backend/app/services/recordings.py) |
| PostgreSQL 与 asyncpg | 连接池设置为 1～5 个连接。文件落盘后才获取连接、开启短事务；等待 ASR 或模型响应期间不占用事务 | [startup.py](./backend/app/startup.py)、[store.py](./backend/app/services/store.py) |
| 单进程 asyncio 消费者 | 启动 `WORKER_CONCURRENCY` 个常驻协程，用 `FOR UPDATE OF t SKIP LOCKED` 排他领取最早任务；空队列按 0.5 秒轮询。数据库是唯一任务来源，不引入额外队列服务。**仅适用于单实例部署**，Uvicorn 固定单 worker，不要启用自动重载 | [pipeline.py](./backend/app/services/pipeline.py) |
| 可测试的 Mock ASR | 随机源和等待函数可注入；每次独立抽取 5～15 秒等待，再按 20% 概率失败，失败也模拟耗时 | [asr.py](./backend/app/services/asr.py) |
| 真实摘要适配器 | 复用单个 HTTPX 客户端；总超时覆盖请求全过程；区分超时、连接、鉴权、限流、上游异常和格式异常；只接受单个 JSON 对象及三个严格字段 | [llm.py](./backend/app/services/llm.py)、[prompts.py](./backend/app/templates/prompts.py) |
| 条件写回与领取标识 | 每次领取生成新 `claim_id`；写回同时检查任务 ID、领取标识、期望状态和录音未处于删除标记，受影响行数为 0 时丢弃过期结果 | [pipeline.py](./backend/app/services/pipeline.py)、[store.py](./backend/app/services/store.py) |
| 分页与最新任务查询 | 只读可重复读事务内同时统计总数和取页；`LATERAL` 按任务序号取最新一条，`created_at DESC, id DESC` 稳定排序，执行中删除通过 `deleting_at IS NULL` 过滤 | [store.py](./backend/app/services/store.py)、[recordings.py](./backend/app/routers/recordings.py) |
| 失败重试防重 | 事务先锁录音行再锁父任务行，检查状态、直接后继和最新任务；`retry_of` 唯一约束兜底，冲突返回 409 和 `details.task_id` | [tasks.py](./backend/app/services/tasks.py)、[store.py](./backend/app/services/store.py) |
| 删除标记与补偿 | 先提交 `deleting_at`，再删除根目录内目标文件，最后删除录音行并级联任务；文件或数据库失败保留标记，启动时先补偿再领取任务 | [recordings.py](./backend/app/services/recordings.py)、[startup.py](./backend/app/startup.py) |

目录组织参考 [MeetingToText](https://github.com/a76854/MeetingToText) 的路由、模型与服务分层。本项目围绕录音和任务两种资源设计接口，使用独立的 PostgreSQL 双表存储。

<a id="schema"></a>
## 5. 表结构与一致性

一份音频对应一条 `recordings` 记录。每次处理对应一条 `tasks` 记录，后续重试会新增任务并保留历史。完整约束及索引以 [001_init.sql](./sql/001_init.sql) 为准。

| 表 | 字段与类型 | 用途 |
|---|---|---|
| `recordings` | `id uuid`，`original_name text`，`storage_key text` | 主键、去掉目录的展示名、唯一的相对存储路径 |
| `recordings` | `size_bytes bigint`，`created_at timestamptz`，`deleting_at timestamptz` | 文件字节数、录音创建时间、删除标记；有值时查询隐藏并在启动时继续清理 |
| `tasks` | `id uuid`，`recording_id uuid`，`attempt_no integer`，`retry_of uuid` | 任务主键、录音外键、序号、直接父任务。初次处理时父任务为空 |
| `tasks` | `status text`，`claim_id uuid` | 当前阶段和消费者领取标识，处理中任务持有，终态清空 |
| `tasks` | `transcript text`，`summary_json jsonb` | 转写文本和摘要。摘要失败仍保留已保存的转写供排查；`done` 时摘要须含字符串 `summary` 及数组 `key_points`、`todos` |
| `tasks` | `failed_stage`、`error_code`、`error_message`，均为 text | 仅失败任务填写，保留失败前阶段、错误码和消息 |
| `tasks` | `started_at`、`finished_at` 及各时间戳 | 首次领取记录开始时间，完成或失败记录结束时间，每次变更刷新 `updated_at` |

**数据库保证的约束**

- 录音外键阻止孤立任务。删除录音行会级联删除任务行，磁盘文件仍需由应用清理。
- `(recording_id, attempt_no)` 唯一。同一录音可以有多条历史任务，部分唯一索引 `uq_tasks_active` 限制最多一条处于排队、转写或摘要阶段。
- `retry_of` 唯一且通过复合外键指向同一录音的任务，可防止同一父任务产生多个后继。
- 检查约束保证：`transcribing`/`summarizing` 之外的阶段不能持有 `claim_id`；`summarizing` 及 `done` 必须有非空转写；只有 `done` 才有 `summary_json`；`failed` 必填失败阶段与原因，终态必有结束时间。
- `ix_tasks_ready` 支持消费者按入队时间查找未领取任务；`ix_recordings_recent` 支持录音按创建时间倒序分页。

**写回顺序**　消费者在事务里先锁未删除的录音行（`FOR SHARE`），再按任务 ID、`claim_id`、期望状态更新任务；任何一项不匹配或受影响行数为 0，都立即丢弃结果，不会无条件覆盖新状态。录音一旦设置 `deleting_at`，领取和所有查询都会过滤，迟到的转写或摘要结果不会写回。

**重试与删除的一致性**　重试先锁录音行再锁父任务行，在同一事务中重新检查任务状态、直接后继和最新序号后插入 `attempt_no + 1` 的新任务；两个并发请求只会有一个成功，另一个由锁与 `retry_of` 唯一约束兜底返回已有后继。删除先提交删除意图，再删除文件，最后删除录音主记录由外键级联清理任务；中途失败时标记保留，再次删除或服务重启会继续清理。处理中删除录音时，在途的外部请求可能继续执行，但其结果会因录音删除标记或记录已不存在而被丢弃。

<a id="recovery"></a>
## 6. 任务状态、重启与失败处理

状态流转为 `pending → transcribing → summarizing → done`，任一阶段异常进入 `failed`。`transcribing → summarizing` 与 `transcript` 在同一次事务提交；`summarizing → done` 与完整摘要一起提交，未完成时不对外暴露半成品。

| 场景 | 当前行为 |
|---|---|
| 成功返回 202 后重启 | 任务已持久化。启动时先把处于 `transcribing` / `summarizing` 的旧领取标记释放，消费者再按原阶段续跑，无需重新上传 |
| 重启时任务为 `pending` | 继续按入队顺序领取 |
| 重启时任务为 `transcribing` | 沿用原任务 ID 重新执行 Mock ASR，可能重新抽取等待时间和失败概率 |
| 重启时任务为 `summarizing` | 直接从已保存的 `transcript` 继续调用 LLM，不重复执行 ASR；若上次模型已收到请求但结果未保存，可能再次产生模型调用 |
| 重启时任务为 `done` / `failed` | 不参与领取，结果或失败原因保持不变 |
| 重启时存在 `deleting_at` 非空的录音 | 启动消费者前先清理目标文件并删除录音行，外键级联清理全部任务；清理失败的记录保留标记并写日志，服务仍可启动 |
| 删除处理中的录音 | 先提交删除标记，文件删除后删除录音行；在途消费者无法再领取该录音，迟到的写回被条件检查丢弃，不会把录音写回 |
| 失败任务重试 | 仅最新失败任务可创建一条 `pending` 后继，旧任务保留失败原因；重复或并发重试返回 409 与已有后继 ID |
| 正常关闭 | 先停止领取，等待正在处理的协程最多 5 秒；超时则取消并等待退出，最后关闭 HTTP 客户端和数据库连接池 |
| 模型输出为空、截断、非法 JSON 或字段不合法 | 分别记录到 `LLM_*` 错误码，任务进入 `failed`，已保存的转写保留供排查；下一个任务继续处理，无需手工重启 |
| 提交时连接中断 | 按录音 ID 回查。若确认已提交则返回原 ID。若无法确认则保留文件并记录异常，避免误删已提交的录音 |

**日志**　应用使用 `uvicorn.error` 日志，可通过响应头 `X-Request-ID` 追踪上传、重试和删除请求。后台任务按 `task_id` 串联全流程，关键事件包括：`task_claimed`、`asr_started`、`asr_finished`、`task_status_changed`、`llm_request_started`、`llm_request_failed` / `llm_request_succeeded`、`task_done`、`task_failed`、`stale_write_discarded`、`claims_recovered`、`workers_started` / `workers_stopped`；Day 3 新增 `retry_requested`、`retry_created`、`retry_rejected`、`delete_requested`、`recording_marked_deleting`、`audio_deleted`、`recording_deleted`、`file_delete_failed`、`deletions_recovered`、`cleanup_file_failed`、`recording_cleaned`。日志包含任务 ID、录音 ID、父任务 ID、序号、阶段、耗时和错误码；**不记录完整转写、模型全文、原始响应体或密钥**。例如按任务查看：

```bash
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000 2>&1 | grep 23f94338
```

在开发库中可用下面的只读查询核对最近 5 条任务、阶段和错误码。

```sql
SELECT r.id AS recording_id, r.storage_key, r.size_bytes,
       t.id AS task_id, t.attempt_no, t.status, t.error_code, t.created_at
FROM recordings AS r
JOIN tasks AS t ON t.recording_id = r.id
ORDER BY t.created_at DESC, t.id DESC
LIMIT 5;
```

<a id="tests"></a>
## 7. 测试与排错

在仓库根目录运行。离线测试需要连接开发库，数据库角色需有在该库中创建 schema 的权限。每个用例使用随机命名的独立 schema，执行后清理；文件测试使用临时目录。真实模型测试默认跳过，只有显式设置 `RUN_REAL_LLM=1` 才发起真实请求。

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check backend tests
RUN_REAL_LLM=1 .venv/bin/python -m pytest -q -s tests/test_real_llm.py
```

| 验证入口 | 覆盖范围 |
|---|---|
| [test_api.py](./tests/test_api.py) | 四种允许后缀、路径处理、缺失或空文件、扩展名伪装、50 MiB 边界、磁盘与回滚故障、任务与录音详情五状态、最新任务选择、错误结构 |
| [test_store.py](./tests/test_store.py) | 重复初始化、外键、活动任务唯一性、完成态约束、重复后继和级联删除 |
| [test_asr.py](./tests/test_asr.py) | Mock ASR 5～15 秒等待、0.1999/0.20 失败边界、失败仍消耗等待、缺失文件 |
| [test_llm.py](./tests/test_llm.py) | 请求格式与脱敏、超时、连接/401/429/5xx 分类、外层响应校验、空内容/截断/非法 JSON/字段缺失与类型错误、合法空待办数组、缺配置不发请求 |
| [test_pipeline.py](./tests/test_pipeline.py) | 上传响应不被慢转写阻塞、成功全链路、转写失败与摘要失败保留原因且不终止后续任务、空转写不调用 LLM、真实适配器超时/非法 JSON 后下一任务仍成功、重启释放领取并续跑摘要、条件更新防过期覆盖 |
| [test_recordings_list.py](./tests/test_recordings_list.py) | 列表稳定排序、相同创建时间按 ID 倒序、分页与越界页、总数与分页一致性、最新任务选择、多次重试不增加条目、删除中录音隐藏、默认分页与非法参数 |
| [test_retry.py](./tests/test_retry.py) | 失败重试返回 202 并保留旧任务失败原因、列表与详情切换到新任务、四种非失败状态 409、不存在或删除中 404/非法 ID 400、源文件缺失 409、旧失败任务指向已有后继、最新失败任务可继续生成后继、并发重试只产生一条后继 |
| [test_delete.py](./tests/test_delete.py) | 含多次重试的录音删除后文件/录音/全部任务消失、五种任务状态均可删除、摘要中删除后迟到 LLM 响应不写回、文件删除失败保留标记可重试、数据库不可用保留标记可重试、启动补偿清理失败继续与再次清理成功 |
| [test_cli.py](./tests/test_cli.py) | CLI multipart 路径上传与 JSON 输出、`process` 轮询与终态结果、失败任务退出码与重试提示、retry 409 与 `--wait`、list/show/task/delete、API 错误结构、缺文件与网络错误、base URL 解析 |
| [test_real_llm.py](./tests/test_real_llm.py) | 真实模型冒烟：语义包含周五发布、小林带期限、小周不虚构期限、暂不做前端不进入待办 |
| [requests.http](./requests.http) | 对运行中的 API 验证上传、任务查询、列表分页、录音详情、失败重试、删除、非法文件、非法分页、未知 ID 和错误 ID 格式 |

2026-12-24 在 Python 3.12、PostgreSQL 16 上验证：**95 个离线测试通过，1 个真实模型测试默认跳过**；单独运行 `RUN_REAL_LLM=1` 时真实模型冒烟通过。另用真实模型和真实开发库完成了 Day 2 端到端成功链路与重启续跑（记录见 [docs/day2-acceptance.md](./docs/day2-acceptance.md)），Day 3 在隔离测试 schema 下覆盖列表分页、并发重试、处理中删除、迟到写回与删除补偿；真实服务联调记录见 [docs/day3-acceptance.md](./docs/day3-acceptance.md)。CLI 已在运行中的真实服务上完成 `process`、`upload`、`list`、`show` 与 `delete` 联调。

| 现象 | 排查方法 |
|---|---|
| 找不到 `python3.12` | 如果已有 `.venv`，用 `.venv/bin/python -V` 检查版本并按 A 启动。新环境可将创建虚拟环境的命令换成本机 Python 3.12 的实际路径 |
| 数据库拒绝连接或密码错误 | 先看 `docker ps -a` 和 `docker port 容器名`，再核对库名、账号、密码及终端中是否有同名环境变量。保留旧数据卷时沿用初始化时的密码 |
| API 正常但测试提示 schema 权限不足 | 建表和创建 schema 所需权限不同。改用可创建 schema 的专用开发库账号 |
| 找不到 `.venv/bin/asr` 命令 | 在仓库根目录执行 `.venv/bin/python -m pip install -e .` 重新注册入口，或改用 `.venv/bin/python -m backend.app.cli` |
| CLI 提示无法访问 ASR 服务或超时 | 确认 API 已启动；可用 `--base-url` 或环境变量 `ASR_BASE_URL` 指定其他地址。CLI 不读取 shell 代理配置，避免访问本机服务时被代理拦截 |
| 服务已启动，访问本地地址却超时 | 若终端配置了代理，可用 `curl --noproxy 127.0.0.1 http://127.0.0.1:8000/openapi.json` 验证直连 |
| 任务停在 `failed`，`error.code` 是 `LLM_NOT_CONFIGURED` | 填写 `.env` 中 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` 后重启服务，再对失败任务调用 `POST /v1/tasks/{task_id}/retry`（或重新上传） |
| 任务失败 `ASR_MOCK_FAILED` | 原题要求的约 20% 随机失败，可调用重试接口或重新上传一份；日志中 `asr_finished` 后不会出现 `llm_request_started` |
| 重试返回 `409 TASK_NOT_FAILED` / `TASK_ALREADY_RETRIED` | 只有最新且无后继的失败任务能重试；若已有后继，从错误 `details.task_id` 查询新任务。`409 SOURCE_FILE_MISSING` 表示源音频文件已不在音频目录，需重新上传 |
| 删除返回 `500 FILE_DELETE_FAILED` | 删除标记已保留，检查音频目录权限或磁盘后再次执行同一 `DELETE`，或重启服务触发启动补偿 |
| 列表或详情看不到录音，删除却提示 404 | 录音仍可能处于 `deleting_at` 标记状态：普通查询已隐藏它，修复清理问题后再次 `DELETE` 请求会继续原清理流程 |
| 摘要失败 `LLM_AUTH_FAILED` / `LLM_TIMEOUT` | 先确认模型服务地址、模型名和密钥正确，再看 `llm_request_failed` 的 `code`、`http_status` 与 `duration_ms`；不要打印密钥或完整响应体 |
| 重启后日志出现 `claims_recovered` | 启动了上次遗留的处理中任务并续跑；单实例部署下属于正常恢复，不要同时运行多个 API 进程 |

<a id="roadmap"></a>
## 8. 已知限制与后续计划

- **转写为 Mock**　按题目要求随机等待 5～15 秒、约 20% 失败并返回固定会议文本，不解析真实音频编码；真实摘要只接收该 Mock 转写文本。
- **文件校验**只检查非空、大小和扩展名，不解析音频编码。重复上传相同内容会创建独立文件和任务。
- **单实例假设**　PostgreSQL 领取与条件写回可防止同一实例内多个消费者重复处理，但启动时的领取标记释放和删除补偿假设单实例执行；不要多副本共用同一数据库。`WORKER_CONCURRENCY` 可大于 1，未针对高并发上限做额外压测。
- **清理边界**　删除失败与重启补偿已覆盖带 `deleting_at` 标记的录音，但启动时不会扫描未关联的孤立文件或旧临时文件；上传幂等、自动退避重试、LLM 流式输出和公网部署均未实现。

| 阶段 | 内容 |
|---|---|
| Day 3（已完成） | `GET /v1/recordings` 分页与最新任务状态、`POST /v1/tasks/{task_id}/retry` 失败重试与防重、`DELETE /v1/recordings/{id}` 文件和关联数据清理；附带按本地路径上传/处理的 `asr` CLI |
| Day 4（待执行） | 完整回归、一键启动与 Compose、全新克隆验收及交付检查 |

阶段验收条件、状态机和选做项见[开发计划](./阶段性的工作.md)，验证记录见 [docs/day2-acceptance.md](./docs/day2-acceptance.md) 和 [docs/day3-acceptance.md](./docs/day3-acceptance.md)，提交历史可在[提交记录](https://github.com/jiangbo1209/ASR-text/commits/main/)查看。
