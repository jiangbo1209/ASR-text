# ASR-text 详细参考

[返回首页](../README.md) · [部署与配置](./setup.md) · [架构与取舍](./architecture.md)

[命令行](#cli) · [接口调试](#debug) · [接口与错误码](#api) · [表结构](#schema) · [重启恢复](#recovery) · [转写与摘要](#asr) · [容器部署](#docker) · [测试与排错](#tests)

<a id="cli"></a>
## 1. CLI 详细说明

### 交互终端

只安装了 Docker 的机器可直接使用[容器终端](./setup.md#cli)。下文介绍可拖入本机路径的客户端。

在存放录音的电脑上运行客户端。API 可以在本机运行，也可以部署到另一台服务器。客户端会读取本地文件并通过 HTTP 上传，容器无需挂载你的个人目录。

```bash
# 在仓库根目录启动，默认访问 http://127.0.0.1:8088
./asr

# 连接其他地址，替换为你的 API 根地址
./asr --base-url https://asr.example.com
```

macOS / Linux 的 `./asr` 优先使用项目的 `.venv`。如果没有可用的项目环境，首次运行需要 Python 3.10+、venv 和联网安装 HTTPX，依赖存放在项目的 `.venv-cli`。无需在客户端安装模型和数据库。已用 pip 安装完整项目时，激活虚拟环境即可运行 `asr-text` 或 `asr shell`。macOS 系统也有名为 `asr` 的程序，未激活项目环境时请使用带 `./` 的命令。

出现提示后输入一条路径并按回车。支持拖入文件、带空格的路径、相对路径与 `~/`。例如：

```text
录音路径 › ~/Downloads/项目例会 01.m4a
  [1/1] 项目例会 01.m4a
  · 正在上传
  任务 ID  8f41600d-5f7a-4547-8822-a8efa8c0eeef
  · 正在转写
  · 正在生成摘要
  · 处理完成

  转写原文
  小林周四前补齐上传测试，周五发布录音接口。
  一句话摘要
  周五发布录音接口，发布前完成测试。
  要点
  • 录音接口周五发布
  待办
  [ ] 小林周四前补齐上传测试

录音路径 ›
```

输入文件夹会按文件名顺序上传当前层中的 WAV、MP3、M4A、AAC 文件。忽略隐藏文件、符号链接和子目录。空文件、超过 50 MiB 的文件或单条任务失败都不会中断整批。每份录音独立显示结果，请确认目标文件夹中的录音都适合提交给当前服务。转写方式取决于[服务端模型配置](./setup.md#models)。

| 输入 | 操作 |
|---|---|
| `/watch` 或 `/watch 任务ID` | 查询并等待已有任务，打印结果，无需重新上传 |
| `/retry` 或 `/retry 任务ID` | 对失败任务发起一次重试并等待新任务 |
| Ctrl+C | 处理时停止本地等待和剩余上传，已提交的任务仍在服务端运行 |
| `/help`、`/quit` | 查看帮助、退出终端。退出客户端不会停止服务 |

省略 ID 时使用本次会话最近操作的任务。批量处理中要重试较早的文件，请指定其任务 ID。交互终端自动订阅摘要流，连接中断时默认每秒查询一次，最多等待 30 分钟，可用 `./asr --wait-timeout 3600` 调整。使用 `ASR_BASE_URL` 可设置默认服务地址。

### 单次命令与脚本

下面的 `asr` 指已激活虚拟环境中的项目命令。也可替换为仓库根目录的 `./asr`。

```bash
# 上传并等待完成，输出转写、摘要、要点和待办（进度输出到 stderr）
asr process ./meeting.wav

# 仅上传并返回 ID
asr upload ./meeting.wav
asr task "<task_id>" --watch
asr show "<recording_id>"

# 指定服务地址与 JSON 输出，便于脚本集成
ASR_BASE_URL=http://127.0.0.1:8088 asr process ./meeting.wav --json
asr list --page 1 --page-size 10 --json
asr retry "<task_id>" --wait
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

- 通用参数：`--base-url`（默认读取环境变量 `ASR_BASE_URL`，未设置时为 `http://127.0.0.1:8088`）、`--timeout`（单次 HTTP 请求超时秒数，默认 30）、`--json`（向 stdout 输出机器可读 JSON；进度与错误仍写到 stderr）。
- 等待参数：`--poll-interval`（默认 1 秒）、`--wait-timeout`（默认 180 秒，等待超时返回退出码 1，并提示可用 `asr task "<task_id>" --watch` 继续查看）。
- 退出码：成功返回 0；HTTP/网络失败、参数错误、等待超时或任务失败返回 1，并在 stderr 给出中文原因或重试建议。
- HTTP 客户端不读取 shell 代理环境变量；服务连接失败时提示确认服务已启动或通过 `--base-url` / `ASR_BASE_URL` 指定地址。

<a id="api"></a>
## 2. 接口约定

<a id="debug"></a>
### 调试文件

打开仓库根目录的 [requests.http](../requests.http)。文件包含 **24 条请求**，覆盖 7 个业务接口。安装 VS Code 扩展 REST Client（`humao.rest-client`），启动服务后按需修改文件顶部的 `@baseUrl`，在每条请求上方点击 **Send Request**。

| 请求编号 | 操作 | 核对结果 |
|---|---|---|
| 1～4 | 上传、轮询任务、查列表和详情 | 首次上传返回 202，内容相同返回 200。后续请求自动读取上传响应中的两个 ID。重复执行第 2 条直到终态，成功后第 4 条应包含原文和摘要 |
| 5～7 | 原任务失败时重试 | 第 5 条返回 202 后，用第 6 条查新任务。第 7 条重复请求原任务，预期 409。原任务已成功时可跳过本组 |
| 8～12 | 可选清理与复查 | **第 8 条会删除最近一次成功上传所引用的文件、录音和全部任务。** 确认后再执行。删除后查询应返回 404，第 11 条仅在重试成功创建新任务后使用 |
| 13～22 | 独立的异常请求 | 检查非法扩展名、缺文件、分页越界参数、资源不存在和 UUID 格式错误 |
| 23 | 订阅[流式摘要](#stream) | 第 1 条成功后立即执行，在删除录音前订阅。若客户端缓冲，请改用下方 curl 示例 |
| 24 | 检查[上传幂等](#idempotency) | 紧接第 1 条执行，文件名不同、内容相同，检查返回 200 和同一组 ID |

默认 Mock 转写可直接使用内置测试字节。真实转写时，将第 1 条请求里的 `upload-test-payload` 整行替换为 `< ./meeting.wav`，把音频放在调试文件旁。若服务未配置真实 LLM，转写成功后摘要阶段会自动重试 3 次再得到 `LLM_NOT_CONFIGURED`，可用来验证自动重试与手动重试。请逐条执行，避免轮询结束前误触清理操作。

### 接口索引

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/v1/recordings` | 上传录音（`multipart/form-data`，字段 `file`），新建返回 202，复用返回 200 |
| `GET` | `/v1/tasks/{task_id}` | 查询任务状态和失败原因 |
| `POST` | `/v1/tasks/{task_id}/retry` | 重试最新且无后继的失败任务，创建新任务并保留历史 |
| `GET` | `/v1/recordings?page=1&page_size=20` | 录音列表，按创建时间倒序并附带最新任务 |
| `GET` | `/v1/recordings/{recording_id}` | 录音详情；最新任务成功时返回 `transcript` 和 `result` |
| `GET` | `/v1/recordings/{recording_id}/summary/stream` | 通过 SSE 查看最新任务的摘要生成过程 |
| `DELETE` | `/v1/recordings/{recording_id}` | 删除录音、磁盘音频和全部关联任务，返回 204 |

<a id="stream"></a>
### 实时订阅摘要

上传后立即使用返回的 **录音 ID**。交互终端 `./asr` 和 `asr-text` 会自动订阅，预览一句话摘要。若要查看所有原始事件，可运行下面的命令。请替换示例 ID。

```bash
curl -N -H 'Accept: text/event-stream' \
  'http://127.0.0.1:8088/v1/recordings/<recording_id>/summary/stream'
```

接口返回 `200 text/event-stream`。每个事件以空行结束，`data` 是单行 JSON，包含 `task_id`。例如模型刚开始输出时可能收到以下内容。

```text
event: status
data: {"task_id":"T1","status":"summarizing"}

event: delta
data: {"task_id":"T1","delta":"{\"summary\":\"周五"}

event: delta
data: {"task_id":"T1","delta":"上线。\",\"key_points\":[],\"todos\":[]}"}

event: done
data: {"task_id":"T1","status":"done","result":{"summary":"周五上线。","key_points":[],"todos":[]}}

```

| 事件 | 客户端处理 |
|---|---|
| `status` | 显示当前阶段，可能是 `pending`、`transcribing` 或 `summarizing` |
| `delta` | 按顺序拼接 `data.delta`。内容是 JSON 文本片段，可能包含未闭合的引号，仅用于预览 |
| `retry` | 摘要失败并已安排自动重试。`data` 含 `status` 和 `auto_retry_count`（1～3），清空当前草稿；任务 ID 不变，等待退避后再次输出的 `delta` 从头开始 |
| `done` | 用 `data.result` 替换草稿。结果通过三字段校验并已入库，与详情一致 |
| `failed` | 自动重试耗尽后发出；丢弃草稿，查看 `data.error.stage`、`code`、`message`。手动重试创建新任务后重新订阅 |
| `deleted` | 录音已删除，停止等待并清除预览 |

- 浏览器使用 `EventSource` 时，监听上述具名事件，在 `done`、`failed` 或 `deleted` 时调用 `.close()` 避免自动重连。空闲时约每 10 秒发送一条注释保活。反向代理需关闭响应缓冲。
- 摘要阶段失败并安排自动重试时，服务清空进程内片段并递增缓存代次，只向在线订阅者发送一次 `retry`；重连时若任务仍在等待或已开始下一次摘要，会按当前阶段补发已有片段，不会混合上一次的旧草稿。
- 订阅只观察连接建立时的最新任务。多人同时订阅、断开和重连不会发起额外的模型请求。重连前清空旧草稿，进行中任务会从头补发本次生成的片段，不支持按 `Last-Event-ID` 续传。
- 已结束的任务只返回终态。无效 ID 和不存在的录音在建立流前分别返回 400 和 404。网络意外中断时可通过任务接口确认状态，交互终端会回退到轮询。
- 仅转发上游 `delta.content`，不转发推理过程。若兼容服务忽略流式参数并直接返回完整 JSON，仍会校验并保存结果，但没有逐段预览。上游主动拒绝请求时沿用模型错误处理。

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

<a id="idempotency"></a>
### 同一文件重复上传

默认按完整文件内容的 SHA-256 去重，不需要额外请求头。所有客户端共用一个去重范围。即使服务已重启、文件改名或多次并发提交，服务都会复用已有录音。文件仍需完整上传，并通过空文件、大小和后缀检查。

| 条件 | 返回 | 后续操作 |
|---|---|---|
| 没有相同内容 | 202，状态 `pending` | 查询新任务或订阅 SSE |
| 相同文件已存在 | 200，响应头 `Idempotency-Replayed: true` | 返回已有 `recording_id`、最新 `task_id` 和该任务的实际 `status` |
| 相同内容只剩删除中的记录 | 409，`RECORDING_DELETING` | 等待删除完成，或先处理删除失败 |
| 所有相同内容的记录均已删除 | 202，新 ID | 创建新录音和任务 |

- 复用不会改动原文件名或任务历史。若已完成，可直接查看已有结果。若失败，请调用 `POST /v1/tasks/{task_id}/retry`，或在交互终端输入 `/retry`。此后再上传返回重试生成的最新任务。
- 上传同名但字节不同的文件会创建独立任务。更换模型或热词不会改变文件指纹，同一文件仍会命中原结果。
- **清理测试数据前先确认 ID**。若首次测试就收到 200，删除该 ID 会一并删除已有录音及其历史任务。

用同一文件连续执行下列请求两次，观察响应状态、响应头和两个 ID。若文件已存在，两次均返回 200。

```bash
curl -i -F 'file=@meeting.wav' http://127.0.0.1:8088/v1/recordings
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

**自动重试**　`transcribing` 或 `summarizing` 阶段发生错误时不会立即进入 `failed`。系统保持当前阶段与任务 ID，释放领取标记，并在数据库中安排下一次尝试：第 1～3 次重试分别等待 **1、2、4 秒**（指数退避），最多重试 **3 次**，即每个阶段最多执行 4 次。耗尽后才把最后一次错误写入 `failed_stage`、`error_code`、`error_message`，状态变为 `failed`。计数与 `next_retry_at` 持久化在 PostgreSQL，服务重启后继续等待；进入 `summarizing` 时计数归零，因此转写和摘要各自拥有 3 次重试预算。等待期间查询接口只显示原阶段，不暴露重试次数或下次时间；等待中的任务调用手动重试返回 `409 TASK_NOT_FAILED`。当前实现对阶段内所有异常统一重试，不区分瞬时故障与确定性错误。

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
| `transcribing` | `ASR_UNAVAILABLE` | 未安装对应的 `.[asr]` 或 `.[bailian]` 可选依赖 |
| `transcribing` | `ASR_NOT_CONFIGURED` / `ASR_AUTH_FAILED` | 检查百炼转写密钥、地域、模型和授权 |
| `transcribing` | `ASR_PROVIDER_ERROR` / `ASR_TIMEOUT` | 检查百炼连接、服务额度和响应超时 |
| `transcribing` | `ASR_MODEL_LOAD_FAILED` | 本地转写模型加载或首次下载失败 |
| `transcribing` | `ASR_TRANSCRIBE_FAILED` | 音频解码或本地推理失败 |
| `transcribing` | `ASR_EMPTY_RESULT` | 转写结果为空，不会发起无效摘要请求 |
| `transcribing` / `summarizing` | `SOURCE_FILE_MISSING` | 任务关联的文件不存在。可重新上传相同字节补回源文件，再重试失败任务 |
| `summarizing` | `LLM_NOT_CONFIGURED` | 缺少模型地址、模型名或密钥，不会静默改用模拟摘要 |
| `summarizing` | `LLM_TIMEOUT`、`LLM_CONNECT_FAILED` | 总时限超时或连接模型服务失败 |
| `summarizing` | `LLM_AUTH_FAILED`、`LLM_RATE_LIMITED`、`LLM_UPSTREAM_ERROR` | 鉴权失败、限流或上游异常，不输出原始响应体和凭证 |
| `summarizing` | `LLM_TRUNCATED`、`LLM_EMPTY_RESPONSE`、`LLM_INVALID_RESPONSE` | 输出被截断、正文为空或外层响应缺少必要字段 |
| `summarizing` | `LLM_INVALID_JSON`、`LLM_SCHEMA_INVALID` | 正文不是单个合法 JSON 对象，或三字段类型/非空校验失败 |

### `POST /v1/tasks/{task_id}/retry`　重试失败任务

- 自动重试沿用原任务记录，不创建新任务；上方自动重试耗尽后任务才是 `failed`，此时才可调用本接口。手动创建的新任务从 `pending` 开始，自动重试计数为 0。
- 路径参数使用失败任务的 **`task_id`**，无请求体。只有状态为 `failed`、属于未删除录音、仍是最新任务且没有直接后继的任务可以重试。成功返回 **HTTP 202 Accepted**，创建新的 `pending` 任务，旧任务的失败状态和原因保持不变；新任务从转写阶段重新执行，沿用同一份音频文件。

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
| 409 | `RECORDING_DELETING` | 相同内容的录音尚未完成删除 |
| 409 | `TASK_NOT_FAILED`、`TASK_ALREADY_RETRIED`、`SOURCE_FILE_MISSING` | 任务状态、已有后继或源音频文件是否满足重试条件 |
| 413 | `FILE_TOO_LARGE` | 按文件内容字节数计量，multipart 边界不计入大小 |
| 500 | `FILE_WRITE_FAILED`、`FILE_DELETE_FAILED`、`INTERNAL_ERROR` | 音频目录权限、磁盘空间、文件清理或未预期异常 |
| 503 | `DB_UNAVAILABLE` | 运行期间的数据库连接错误或超时，先检查数据库状态 |

后台调用失败通过任务状态和 `error.stage` 表达。已经返回的 202 不会在后台失败后变成 500。面向客户端的错误消息不包含密钥、SQL、绝对文件路径或堆栈。

<a id="schema"></a>
## 3. 表结构与一致性

一份音频对应一条 `recordings` 记录。每次处理对应一条 `tasks` 记录，后续手动重试会新增任务并保留历史。完整约束及索引见 [001_init.sql](../sql/001_init.sql)、[002_upload_hash.sql](../sql/002_upload_hash.sql) 和 [003_auto_retry.sql](../sql/003_auto_retry.sql)。

| 表 | 字段与类型 | 用途 |
|---|---|---|
| `recordings` | `id uuid`，`original_name text`，`storage_key text` | 主键、去掉目录的展示名、唯一的相对存储路径 |
| `recordings` | `content_sha256 bytea` | 文件指纹，32 字节。普通索引允许保留升级前的重复记录 |
| `recordings` | `size_bytes bigint`，`created_at timestamptz`，`deleting_at timestamptz` | 文件字节数、录音创建时间、删除标记；有值时查询隐藏并在启动时继续清理 |
| `tasks` | `id uuid`，`recording_id uuid`，`attempt_no integer`，`retry_of uuid` | 任务主键、录音外键、序号、直接父任务。初次处理时父任务为空 |
| `tasks` | `status text`，`claim_id uuid` | 当前阶段和消费者领取标识，处理中任务持有，终态清空 |
| `tasks` | `auto_retry_count integer`，`next_retry_at timestamptz` | 当前阶段的自动重试次数（0～3）和退避到期时间。等待期间 `claim_id` 为空，到期后才可再次领取；进入 `summarizing` 时计数清零，终态清空下次时间 |
| `tasks` | `transcript text`，`summary_json jsonb` | 转写文本和摘要。摘要失败仍保留已保存的转写供排查；`done` 时摘要须含字符串 `summary` 及数组 `key_points`、`todos` |
| `tasks` | `failed_stage`、`error_code`、`error_message`，均为 text | 仅失败任务填写，保留重试耗尽后的阶段、错误码和消息 |
| `tasks` | `started_at`、`finished_at` 及各时间戳 | 首次领取记录开始时间，完成或失败记录结束时间，每次变更刷新 `updated_at` |

**数据库保证的约束**

- 录音外键阻止孤立任务。删除录音行会级联删除任务行，磁盘文件仍需由应用清理。
- `(recording_id, attempt_no)` 唯一。同一录音可以有多条历史任务，部分唯一索引 `uq_tasks_active` 限制最多一条处于排队、转写或摘要阶段。
- `retry_of` 唯一且通过复合外键指向同一录音的任务，可防止同一父任务产生多个后继。
- 检查约束保证：`transcribing`/`summarizing` 之外的阶段不能持有 `claim_id`；`summarizing` 及 `done` 必须有非空转写；只有 `done` 才有 `summary_json`；`failed` 必填失败阶段与原因，终态必有结束时间。
- `auto_retry_count` 限定在 0～3；`next_retry_at` 仅可在 `pending`、`transcribing`、`summarizing` 状态非空。
- `ix_tasks_ready` 支持消费者按入队时间查找未领取任务；`ix_tasks_retry_due` 是 `next_retry_at` 的部分索引；`ix_recordings_recent` 支持录音按创建时间倒序分页。
- 迁移 `003_auto_retry.sql` 可重复执行，为已有库添加自动重试字段与索引；历史 `failed` 任务保持原状，新任务计数从 0 开始。

**写回顺序**　消费者在事务里先锁未删除的录音行（`FOR SHARE`），再按任务 ID、`claim_id`、期望状态更新任务；任何一项不匹配或受影响行数为 0，都立即丢弃结果，不会无条件覆盖新状态。安排自动重试也走同样的条件更新，仅在录音未删除、领取标识和阶段匹配且计数小于上限时递增计数并写入 `next_retry_at`，同时释放 `claim_id`。录音一旦设置 `deleting_at`，领取和所有查询都会过滤，迟到的转写、摘要结果或重试安排都不会写回。

**重试与删除的一致性**　重试先锁录音行再锁父任务行，在同一事务中重新检查任务状态、直接后继和最新序号后插入 `attempt_no + 1` 的新任务；两个并发请求只会有一个成功，另一个由锁与 `retry_of` 唯一约束兜底返回已有后继。删除先提交删除意图，再删除文件，最后删除录音主记录由外键级联清理任务；中途失败时标记保留，再次删除或服务重启会继续清理。处理中删除录音时，在途的外部请求可能继续执行，但其结果会因录音删除标记或记录已不存在而被丢弃。

<a id="recovery"></a>
## 4. 任务状态、重启与失败处理

状态流转为 `pending → transcribing → summarizing → done`；转写或摘要异常先按 1、2、4 秒退避自动重试，最多 3 次，耗尽才进入 `failed`。`transcribing → summarizing` 与 `transcript` 在同一次事务提交；`summarizing → done` 与完整摘要一起提交，未完成时不对外暴露半成品。

| 场景 | 当前行为 |
|---|---|
| 成功返回 202 后重启 | 任务已持久化。启动时先把处于 `transcribing` / `summarizing` 的旧领取标记释放，消费者再按原阶段续跑，无需重新上传 |
| 重启时任务为 `pending` | 继续按入队顺序领取 |
| 重启时任务为 `transcribing` | 沿用原任务 ID 重新执行当前 ASR 后端；Mock 会重新抽取等待时间和失败概率，faster-whisper 在首次领取时加载本地模型；已保存的自动重试计数保留 |
| 重启时任务为 `summarizing` | 直接从已保存的 `transcript` 继续调用 LLM，不重复执行 ASR；若上次模型已收到请求但结果未保存，可能再次产生模型调用；自动重试计数保留 |
| 重启时任务处于自动重试等待 | 保留 `auto_retry_count` 与 `next_retry_at`，到期前不领取、不增加计数，到期后从原阶段继续 |
| 重启时任务为 `done` / `failed` | 不参与领取，结果或失败原因保持不变 |
| 重启时存在 `deleting_at` 非空的录音 | 启动消费者前先清理目标文件并删除录音行，外键级联清理全部任务；清理失败的记录保留标记并写日志，服务仍可启动 |
| 删除处理中的录音 | 先提交删除标记，文件删除后删除录音行；在途消费者无法再领取该录音，迟到的写回和重试安排被条件检查丢弃，不会把录音写回 |
| 自动重试等待 | 保持当前阶段并释放领取，按 1、2、4 秒退避后重新执行当前阶段；最多 3 次，耗尽才记录最后一次错误并置为 `failed` |
| 失败任务重试 | 仅最新 `failed` 任务可创建一条 `pending` 后继，计数归零，旧任务保留失败原因；等待自动重试中的任务调用重试返回 `409 TASK_NOT_FAILED`；重复或并发重试返回 409 与已有后继 ID |
| 正常关闭 | 先停止领取，等待正在处理的协程最多 5 秒；超时则取消并等待退出，最后关闭 HTTP 客户端和数据库连接池 |
| 模型输出为空、截断、非法 JSON 或字段不合法 | 每次失败先安排自动重试，3 次耗尽后把最后一次 `LLM_*` 错误码写入 `failed`，已保存的转写保留供排查；下一个任务继续处理，无需手工重启 |
| 后台写入时短暂断连 | 保留处理结果并重试写入，记录 `db_write_retry`，不增加模型调用次数。原文已提交但确认丢失时，校验领取标记和原文后继续摘要。 |
| 上传提交时连接中断 | 按录音 ID 回查。若确认已提交则返回原 ID。若无法确认则保留文件并记录异常，避免误删已提交的录音 |

**日志**　应用使用 `uvicorn.error` 日志，可通过响应头 `X-Request-ID` 追踪上传、重试和删除请求。启动日志包含 `asr_configured` 和 `llm_configured` / `llm_not_configured`。后台任务按 `task_id` 串联全流程，关键事件包括：`upload_replayed`、`task_claimed`、`asr_started`、`asr_finished`、`task_status_changed`、`task_retry_scheduled`、`task_retry_exhausted`、`llm_request_started`、`llm_request_failed` / `llm_request_succeeded`、`task_done`、`task_failed`、`stale_write_discarded`、`claims_recovered`、`workers_started` / `workers_stopped`；Day 3 新增 `retry_requested`、`retry_created`、`retry_rejected`、`delete_requested`、`recording_marked_deleting`、`audio_deleted`、`recording_deleted`、`file_delete_failed`、`deletions_recovered`、`cleanup_file_failed`、`recording_cleaned`。`task_retry_scheduled` 记录 `retry=第几次/3`、`delay_seconds` 和 `next_retry_at`；`task_claimed` 记录当前 `auto_retry_count`；`task_retry_exhausted` 表示即将写入 `failed`。日志包含任务 ID、录音 ID、父任务 ID、序号、阶段、耗时和错误码；**不记录完整转写、模型全文、原始响应体或密钥**。例如按任务查看：

```bash
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8088 2>&1 | grep 23f94338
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

<a id="asr"></a>
## 5. 转写与摘要实现

### 转写后端

题目 PDF 第 2 页明确“转写阶段（Mock）：不要求接入真实 ASR”。因此默认 `ASR_BACKEND=mock`：不读取音频内容，等待 5～15 秒后按 20% 概率失败，成功时返回固定会议文本，便于贴合验收要求和离线测试。

设置 `ASR_BACKEND=faster_whisper` 后，使用开源 [faster-whisper](https://github.com/SYSTRAN/faster-whisper)（CTranslate2 版 Whisper）在本地真实识别音频，不调用外部 ASR API：

- 可选依赖定义在 [pyproject.toml](../pyproject.toml) 的 `asr` extra。`faster-whisper 1.2.x` 与 `av>=16` 不兼容（`metadata_errors` 参数），因此限制 `av>=11,<16`。
- 模型在消费者首次转写时加载到工作线程并复用，不阻塞事件循环；模型名或本地目录由 `ASR_MODEL` 指定，默认 `small`。
- `ASR_DEVICE` 默认 `cpu`、`ASR_COMPUTE_TYPE` 默认 `int8`；`ASR_LANGUAGE` 留空自动识别，中文录音建议设为 `zh`；`ASR_DOWNLOAD_ROOT` 指定缓存目录，留空使用 Hugging Face 默认缓存。
- 依赖缺失返回 `ASR_UNAVAILABLE`，模型加载或下载失败返回 `ASR_MODEL_LOAD_FAILED`，音频解码或推理失败返回 `ASR_TRANSCRIBE_FAILED`；空文本由流水线记为 `ASR_EMPTY_RESULT`。
- 首次使用会从 Hugging Face 下载模型，耗时取决于网络；离线环境可把 `ASR_MODEL` 指向预先下载的本地模型目录并设置 `HF_HUB_OFFLINE=1`。
- 本地启用：

```bash
.venv/bin/python -m pip install -e '.[asr]'
# 在 .env 设置 ASR_BACKEND=faster_whisper、ASR_LANGUAGE=zh（可选 ASR_MODEL=small）
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8088
```

- Docker Compose 启用：在 `.env` 设置 `INSTALL_ASR=1`、`ASR_BACKEND=faster_whisper`（可设 `ASR_MODEL`、`ASR_LANGUAGE=zh`）后执行 `docker compose up -d --build`。镜像会安装 `.[asr]`，模型缓存挂载在 `models` 卷的 `/models`；修改 `INSTALL_ASR` 后需要重新构建。

设置 `ASR_BACKEND=bailian_realtime` 时，按[百炼配置](./setup.md#models)安装 `.[bailian]`。该后端使用 Qwen-Audio Realtime 的输入转写能力，CLI、数据库和摘要接口保持不变。

- PyAV 在后台线程将音频解码为 16 kHz、16 位单声道 PCM。长录音通常在每段第 21～25 秒之间选较安静处拆分，连续发言时仍可能切断词句。
- 按[客户端事件文档](https://help.aliyun.com/zh/model-studio/fun-audiochat-client-events)禁用自动断句，每 40 毫秒发送一帧，分段提交。可选热词使用普通权重 3。
- 根据提交返回的 `item_id` 提取[输入转写最终事件](https://help.aliyun.com/zh/model-studio/qwen-audio-realtime-server-events)的 `transcript`，忽略中间结果，不请求助手回复。任一段失败则整个转写任务失败。重试会从头发送录音，可能再次计费。

### 摘要：真实 LLM

摘要阶段已接入真实 OpenAI 兼容接口，不使用 Mock：

- `SummaryClient.from_settings` 读取 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` 和 `LLM_TIMEOUT_SECONDS`；三项必填配置任一为空时任务在摘要阶段以 `LLM_NOT_CONFIGURED` 失败，不静默降级。
- 请求 `POST {LLM_BASE_URL}/chat/completions`，发送系统提示词和转写文本，要求单个 JSON 对象，后台任务使用 `stream=true`、`response_format={"type": "json_object"}` 和 `temperature=0`。
- 总超时覆盖连接、请求与读取；401/403、429、5xx、超时、连接失败、截断、空响应、非法 JSON 和字段校验失败分别映射为 `LLM_*` 错误码，详见第 2 节。
- 转写文本仅作为待总结资料，提示词声明不执行其中的指令；响应严格校验 `summary`、`key_points`、`todos` 三个字段。摘要失败后的自动重试会再次发送同一转写文本，每次都是独立的模型请求，可能重复计费。

真实转写与真实摘要端到端联调记录见 [docs/asr-acceptance.md](./asr-acceptance.md)。

<a id="docker"></a>
## 6. Docker Compose 部署

根目录的 [Dockerfile](../Dockerfile) 基于 `python:3.12-slim`，以非 root 用户运行 API 并暴露 `8000` 端口；[compose.yaml](../compose.yaml) 启动 `db`（PostgreSQL 16）和 `api` 两个服务，项目名为 `asr-text`。

- **配置**：Compose 自动读取根目录 `.env` 做变量替换，不把 `.env` 打进镜像（[.dockerignore](../.dockerignore) 已排除 `.env`、`.git`、`data` 等）。`POSTGRES_PASSWORD` 留空时使用默认开发密码，公网部署建议在 `.env` 设置随机密码；`LLM_*` 缺失时 API 仍可启动，任务会在摘要阶段以 `LLM_NOT_CONFIGURED` 失败。没有 `.env` 也可直接启动。
- **数据库连接**：API 容器内使用 `DB_HOST=db`、`DB_PORT=5432`。数据库服务不向宿主机暴露端口。
- **持久化**：`pgdata` 卷挂载到 PostgreSQL 数据目录，`audio` 卷挂载到 API 的 `/data/audio`，`models` 卷挂载到 `/models` 保存可选真实转写模型缓存。`docker compose down` 保留数据，重启或重建 API 容器后录音、任务、音频和模型仍在；`docker compose down -v` 会同时删除三个卷。
- **可选真实转写**：`.env` 设置 `INSTALL_ASR=1` 与 `ASR_BACKEND=faster_whisper` 后执行 `docker compose up -d --build` 重新构建；百炼设置 `ASR_BACKEND=bailian_realtime` 后重新构建，自动安装 `.[bailian]`。默认 `INSTALL_ASR=0`、`ASR_BACKEND=mock` 不安装额外依赖。其余 `ASR_*` 配置会自动传入 API 容器。
- **启动顺序与健康检查**：`api` 等待 `db` 的 `pg_isready` 健康检查通过后启动；API 健康检查访问 `/openapi.json`。启动日志可看到自动建表、恢复领取、`asr_configured` 与 `workers_started`。
- **端口与对外访问**　配置模板使用 `127.0.0.1:8088`。未指定 `API_BIND` 时 Compose 回退到 `0.0.0.0`。服务未实现鉴权，跨设备访问时请限制来源。

```bash
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8088/openapi.json >/dev/null
docker compose logs -f api
```

<a id="tests"></a>
## 7. 测试与排错

按[容器验收步骤](./acceptance.md#tests)启动独立的测试数据库并运行 Ruff 和 pytest。每个数据库用例创建独立的 schema，结束时清理。文件测试使用临时目录。真实模型测试默认跳过，可在测试容器中按需设置 `RUN_REAL_LLM=1`、`RUN_REAL_ASR=1` 或 `RUN_REAL_BAILIAN=1`。真实转写还需要提供容器可读取的 `ASR_TEST_AUDIO`，百炼会将指定音频发往云端。

| 验证入口 | 覆盖范围 |
|---|---|
| [test_upload_idempotency.py](../tests/test_upload_idempotency.py) | 并发改名上传、重试后的最新状态、删除和重传、缺失文件恢复、历史库升级 |
| [test_api.py](../tests/test_api.py) | 四种允许后缀、路径处理、缺失或空文件、扩展名伪装、50 MiB 边界、磁盘与回滚故障、任务与录音详情五状态、最新任务选择、错误结构 |
| [test_store.py](../tests/test_store.py) | 重复初始化、外键、活动任务唯一性、完成态约束、重复后继和级联删除 |
| [test_asr.py](../tests/test_asr.py) | Mock ASR 5～15 秒等待、0.1999/0.20 失败边界、失败仍消耗等待、缺失文件；FasterWhisperASR 参数透传、语言自动识别、模型缓存、工作线程加载与转写、依赖缺失/模型加载失败/推理失败错误码与脱敏 |
| [test_bailian.py](../tests/test_bailian.py) | 本地 WebSocket 模拟、分段重采样、热词、过滤助手回复、鉴权与超时错误脱敏 |
| [test_asr_config.py](../tests/test_asr_config.py) | 默认装配 `MockASR`、`ASR_BACKEND=faster-whisper` 别名与 `ASR_*` 配置生效、非法后端和空模型名校验失败 |
| [test_summary_stream.py](../tests/test_summary_stream.py) | 控制上游暂停，验证首片实时到达、多客户端、断开、重连补发、终态回放、超时和格式错误、重试隔离与删除 |
| [test_auto_retry.py](../tests/test_auto_retry.py) | 自动重试 1、2、4 秒指数延迟、计数与等待时间持久化且到期才领取、重启不丢等待、转写成功进入摘要后重新计数、耗尽才置 `failed` 并保留最后错误、手动重试计数归零、旧库迁移、SSE `retry` 事件清空旧片段 |
| [test_llm.py](../tests/test_llm.py) | 请求格式与脱敏、超时、连接/401/429/5xx 分类、外层响应校验、空内容/截断/非法 JSON/字段缺失与类型错误、合法空待办数组、缺配置不发请求 |
| [test_pipeline.py](../tests/test_pipeline.py) | 并发上限与排队、上传响应不被慢转写阻塞、成功全链路、转写或摘要重试耗尽后失败且不终止后续任务、空转写不调用 LLM、真实适配器超时/非法 JSON 后下一任务仍成功、重启释放领取并续跑摘要、条件更新防过期覆盖 |
| [test_recordings_list.py](../tests/test_recordings_list.py) | 列表稳定排序、相同创建时间按 ID 倒序、分页与越界页、总数与分页一致性、最新任务选择、多次重试不增加条目、删除中录音隐藏、默认分页与非法参数 |
| [test_retry.py](../tests/test_retry.py) | 失败重试返回 202 并保留旧任务失败原因、列表与详情切换到新任务、四种非失败状态 409、不存在或删除中 404/非法 ID 400、源文件缺失 409、旧失败任务指向已有后继、最新失败任务可继续生成后继、并发重试只产生一条后继 |
| [test_delete.py](../tests/test_delete.py) | 含多次重试的录音删除后文件/录音/全部任务消失、五种任务状态均可删除、摘要中删除后迟到 LLM 响应不写回、文件删除失败保留标记可重试、数据库不可用保留标记可重试、启动补偿清理失败继续与再次清理成功 |
| [test_cli.py](../tests/test_cli.py) | 交互式路径、目录批处理、重试与中断恢复、自动重试时清空旧摘要预览、CLI multipart 路径上传与 JSON 输出、`process` 轮询与终态结果、失败任务退出码与重试提示、retry 409 与 `--wait`、list/show/task/delete、API 错误结构、缺文件与网络错误、base URL 解析 |
| [test_real_llm.py](../tests/test_real_llm.py) | 真实模型冒烟：语义包含周五发布、小林带期限、小周不虚构期限、暂不做前端不进入待办 |
| [test_real_asr.py](../tests/test_real_asr.py) | 本地 Whisper 和百炼独立的真实转写测试，需显式指定音频和对应开关 |

本轮结果见[验收记录](./acceptance.md)。历史联调记录包括 [Day 2](./day2-acceptance.md)、[Day 3](./day3-acceptance.md)、[Day 4](./day4-acceptance.md) 和 [Whisper 端到端测试](./asr-acceptance.md)。

| 现象 | 排查方法 |
|---|---|
| 找不到 `python3.12` | 检查 `.venv/bin/python -V`；新环境可将创建虚拟环境的命令换成本机 Python 3.12 的实际路径 |
| 数据库拒绝连接或密码错误 | 先看 `docker ps -a` 和 `docker port 容器名`，再核对库名、账号、密码及终端中是否有同名环境变量。保留旧数据卷时沿用初始化时的密码 |
| API 正常但测试提示 schema 权限不足 | 建表和创建 schema 所需权限不同。改用可创建 schema 的专用开发库账号 |
| 找不到 `asr` 命令 | 在仓库根目录执行 `source .venv/bin/activate` 后使用 `asr`；入口缺失时可运行 `.venv/bin/python -m pip install -e .` 重新注册，或直接使用 `.venv/bin/asr` |
| 其他机器无法访问部署好的 API | 确认 `docker compose ps` 端口显示 `0.0.0.0:8088->8000/tcp`（未设置 `API_BIND=127.0.0.1`）；云服务器安全组和系统防火墙需放行 TCP `8088`；访问时使用服务器公网 IP 而非 `127.0.0.1` |
| CLI 提示无法访问 ASR 服务或超时 | 确认 API 已启动；可用 `--base-url` 或环境变量 `ASR_BASE_URL` 指定其他地址。CLI 不读取 shell 代理配置，避免访问本机服务时被代理拦截 |
| 服务已启动，访问本地地址却超时 | 若终端配置了代理，可用 `curl --noproxy 127.0.0.1 http://127.0.0.1:8088/openapi.json` 验证直连 |
| 任务在 `transcribing` / `summarizing` 停留 | 若刚出现 `task_retry_scheduled`，任务正等待 1、2、4 秒退避，稍后重试或刷新；等待期间手动重试返回 `409 TASK_NOT_FAILED`。查看后续是否出现 `task_retry_exhausted` 与 `task_failed` |
| 任务停在 `failed`，`error.code` 是 `LLM_NOT_CONFIGURED` | 自动重试 3 次后仍失败。填写 `.env` 中 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` 后重启服务，再对失败任务调用 `POST /v1/tasks/{task_id}/retry` |
| 任务失败 `ASR_MOCK_FAILED` | 默认 Mock 后端约 20% 的随机失败；自动重试 3 次后仍失败的概率约 0.16%，此时再调用重试接口。日志中 `asr_finished` 后不会出现 `llm_request_started` |
| 任务失败 `ASR_UNAVAILABLE` | 确认所选转写后端的依赖已安装。Whisper 需要 `INSTALL_ASR=1`，百炼需要 `ASR_BACKEND=bailian_realtime`，切换后运行 `docker compose up -d --build --wait` |
| 任务失败 `ASR_MODEL_LOAD_FAILED` | 检查 `ASR_MODEL` 名称或本地路径、`ASR_DOWNLOAD_ROOT` 权限和 Hugging Face 网络；首次下载需要可访问模型源，离线可改用本地模型目录 |
| 任务失败 `ASR_TRANSCRIBE_FAILED` / `ASR_EMPTY_RESULT` | 确认音频可被 FFmpeg/PyAV 解码且包含清晰语音；可调整 `ASR_MODEL`、`ASR_LANGUAGE` 或 `ASR_DEVICE` 后重试 |
| 重试返回 `409 TASK_NOT_FAILED` / `TASK_ALREADY_RETRIED` | 只有最新且无后继的失败任务能重试；若已有后继，从错误 `details.task_id` 查询新任务。`409 SOURCE_FILE_MISSING` 表示源文件丢失，可重新上传同一文件后再重试 |
| 删除返回 `500 FILE_DELETE_FAILED` | 删除标记已保留，检查音频目录权限或磁盘后再次执行同一 `DELETE`，或重启服务触发启动补偿 |
| 列表或详情看不到录音，删除却提示 404 | 录音仍可能处于 `deleting_at` 标记状态：普通查询已隐藏它，修复清理问题后再次 `DELETE` 请求会继续原清理流程 |
| 摘要失败 `LLM_AUTH_FAILED` / `LLM_TIMEOUT` | 先确认模型服务地址、模型名和密钥正确，再看 `llm_request_failed` 的 `code`、`http_status` 与 `duration_ms`；自动重试 3 次后才会出现 `task_failed`，不要打印密钥或完整响应体 |
| 重启后日志出现 `claims_recovered` | 启动了上次遗留的处理中任务并续跑；单实例部署下属于正常恢复，不要同时运行多个 API 进程 |
