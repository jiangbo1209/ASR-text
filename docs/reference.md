# API 与命令行

[首页](../README.md) · [请求示例](#debug) · [接口](#api) · [流式摘要](#stream) · [错误码](#errors) · [命令行](#cli)

<a id="debug"></a>

## 从上传到查看结果

[启动服务](../README.md)后，打开 [Swagger UI](http://127.0.0.1:8088/docs)，或在 VS Code 中用 REST Client 打开 [requests.http](../requests.http)。默认地址是 `http://127.0.0.1:8088`。

1. 执行第 1 条上传请求。Mock 可使用内置测试字节。真实转写需将 `meeting.wav` 放在请求文件旁，把 `upload-test-payload` 整行替换为 `< ./meeting.wav`。
2. 重复执行第 2 条查询进度，直到 `done` 或 `failed`。想看生成过程，在上传后立即执行第 23 条。
3. 第 3 条查看列表，第 4 条读取详情。失败时先排查原因，再用第 5～7 条验证重试。
4. 第 8 条会删除录音和全部关联任务。**如果上传返回 200，先确认这份已有录音可以删除。** 第 9～12 条验证清理结果。

第 13～22 条用于检查错误响应。第 24 条用于验证改名重传，在删除前执行，确保文件内容与第 1 条相同。

<a id="api"></a>

## 接口速查

`recording_id` 标识一份录音，`task_id` 标识一次处理。手动重试后，使用新任务 ID 查询进度，仍用原录音 ID 读取结果。

| 方法 | 路径 | 成功响应 |
|---|---|---|
| POST | `/v1/recordings` | 202 新建或 200 复用，返回两个 ID 和当前状态 |
| GET | `/v1/tasks/{task_id}` | 200，返回阶段、处理序号及失败原因 |
| GET | `/v1/recordings` | 200，分页返回录音及各自的最新任务 |
| GET | `/v1/recordings/{recording_id}` | 200，返回录音详情 |
| GET | `/v1/recordings/{recording_id}/summary/stream` | 200，[SSE 事件流](#stream) |
| POST | `/v1/tasks/{task_id}/retry` | 202，返回新任务和父任务 ID |
| DELETE | `/v1/recordings/{recording_id}` | 204，无响应体，删除文件、录音及全部历史任务 |

<a id="idempotency"></a>

### 上传与去重

使用 `multipart/form-data` 的 `file` 字段。文件非空，最大 52,428,800 字节，最后一个扩展名为 `.wav`、`.mp3`、`.m4a` 或 `.aac`，忽略大小写。

```bash
curl -i -F 'file=@meeting.wav' http://127.0.0.1:8088/v1/recordings
```

首次上传返回 HTTP 202。下面的示例使用同一组 ID。

```json
{
  "recording_id": "4ceaa36d-0ee5-484d-9140-abada3dae3b4",
  "task_id": "23f94338-5041-4a8e-9289-cbacfcbd5191",
  "status": "pending"
}
```

重复上传相同字节时，响应头包含 `Idempotency-Replayed: true`，返回已有录音与最新任务的实际状态。改文件名、模型或热词都不会触发重新处理。已失败的任务需要[手动重试](#retry)。删除完成后再次上传会获得新 ID。

### 任务、列表与详情

- **任务**　每 1～2 秒查询一次。通常依次经过 `pending → transcribing → summarizing → done`。自动重试期间仍显示原阶段。若最终为 `failed`，查询本身仍返回 200，通过 `error.stage`、`error.code` 和 `error.message` 定位原因。
- **列表**　`?page=1&page_size=20` 为默认分页参数。页码从 1 开始，每页 1～100 条。按录音创建时间、录音 ID 倒序排列。超过末页时 `items` 为空，`total` 仍为录音总数。
- **详情**　`latest_task` 是处理序号最大的任务。仅当它为 `done` 时才返回原文和摘要，其他阶段的 `transcript` 和 `result` 均为 `null`。

```json
{
  "recording_id": "4ceaa36d-0ee5-484d-9140-abada3dae3b4",
  "original_name": "meeting.wav",
  "size_bytes": 254294,
  "created_at": "2026-12-24T02:24:38Z",
  "latest_task": {
    "task_id": "23f94338-5041-4a8e-9289-cbacfcbd5191",
    "attempt_no": 1,
    "status": "done"
  },
  "transcript": "今天确认周五发布录音接口。小林周四前补齐上传边界测试，小周负责更新部署说明。暂不做前端页面。",
  "result": {
    "summary": "周五发布录音接口，暂不做前端页面。",
    "key_points": ["周五发布录音接口", "暂不做前端页面"],
    "todos": ["小林周四前补齐上传边界测试", "小周更新部署说明"]
  }
}
```

<a id="retry"></a>

### 重试与删除

仅最新的 `failed` 任务可以手动重试，无需请求体。响应中的 `retry_of` 指向原失败任务，新任务从 `pending` 开始重新转写。重复请求同一父任务时返回 409，可直接查询 `error.details.task_id` 指向的后继任务。

任意阶段均可删除录音。删除成功后，原录音及历史任务的查询都返回 404。若文件清理失败，录音会从普通查询中隐藏，修复后可再次执行 DELETE。

<a id="stream"></a>

## 流式摘要

上传后用录音 ID 订阅当前最新任务。将示例 ID 换成实际值。

```bash
curl -N -H 'Accept: text/event-stream' \
  http://127.0.0.1:8088/v1/recordings/4ceaa36d-0ee5-484d-9140-abada3dae3b4/summary/stream
```

响应类型为 `text/event-stream`。每个事件以空行结束，`data` 是包含 `task_id` 的单行 JSON。

```text
event: status
data: {"task_id":"23f94338-5041-4a8e-9289-cbacfcbd5191","status":"summarizing"}

event: delta
data: {"task_id":"23f94338-5041-4a8e-9289-cbacfcbd5191","delta":"{\"summary\":\"周五"}
```

| 事件 | 客户端操作 |
|---|---|
| `status` | 显示当前阶段 |
| `delta` | 依次拼接 `data.delta` 用于预览，单个片段可能是不完整的 JSON |
| `retry` | 清空旧草稿，根据 `auto_retry_count` 显示本次摘要重试次数 |
| `done` | 用已入库的 `data.result` 替换预览 |
| `failed` | 丢弃草稿并读取 `data.error`，手动重试后重新订阅 |
| `deleted` | 清除预览，停止等待 |

浏览器收到最后三种事件时应关闭 `EventSource`。重连时先清空草稿，服务会从头补发当前尝试的已有片段，已结束的任务只返回终态。若上游一次性返回完整结果，客户端可能收不到 `delta`。

<a id="errors"></a>

## 错误排查

**请求失败**时先看 HTTP 状态和 `error.code`。响应头 `X-Request-ID` 与错误体中的 `request_id` 对应，可用于查找请求日志。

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

| HTTP | 错误码 | 排查方向 |
|---|---|---|
| 400 | `FILE_REQUIRED`、`INVALID_EXTENSION` | 检查上传字段、文件名、内容是否为空及最后一个扩展名 |
| 400 | `INVALID_ID`、`INVALID_PAGE`、`INVALID_REQUEST` | 检查 UUID、分页或其他参数 |
| 404 | `TASK_NOT_FOUND`、`RECORDING_NOT_FOUND` | 检查 ID，确认录音是否已删除或正在清理 |
| 409 | `TASK_NOT_FAILED`、`TASK_ALREADY_RETRIED` | 等待任务结束，或查询已创建的后继任务 |
| 409 | `RECORDING_DELETING`、`SOURCE_FILE_MISSING` | 等待删除完成，或重新上传相同内容补回源文件 |
| 413 | `FILE_TOO_LARGE` | 检查文件字节数 |
| 500 | `FILE_WRITE_FAILED`、`FILE_DELETE_FAILED`、`INTERNAL_ERROR` | 检查磁盘空间、目录权限和服务日志 |
| 503 | `DB_UNAVAILABLE` | 检查数据库健康状态和连接 |

**后台任务失败**时，按 `task_id` 查看日志。例如 `docker compose logs api | grep -F '23f94338-5041-4a8e-9289-cbacfcbd5191'`。修复原因后再重试。

| 阶段 | 常见错误码 | 排查方向 |
|---|---|---|
| 转写 | `ASR_MOCK_FAILED` | 模拟随机失败 |
| 转写 | `ASR_UNAVAILABLE`、`ASR_MODEL_LOAD_FAILED` | 检查镜像依赖、模型路径和下载网络 |
| 转写 | `ASR_NOT_CONFIGURED`、`ASR_AUTH_FAILED` | 检查百炼密钥、地域和权限 |
| 转写 | `ASR_PROVIDER_ERROR`、`ASR_TIMEOUT` | 检查百炼连接、额度和响应时间 |
| 转写 | `ASR_TRANSCRIBE_FAILED`、`ASR_EMPTY_RESULT` | 确认音频可解码且有清晰语音 |
| 摘要 | `LLM_NOT_CONFIGURED`、`LLM_AUTH_FAILED` | 核对[模型配置](./setup.md#models)与密钥 |
| 摘要 | `LLM_TIMEOUT`、`LLM_CONNECT_FAILED`、`LLM_RATE_LIMITED`、`LLM_UPSTREAM_ERROR` | 检查网络、超时、限流与上游状态 |
| 摘要 | `LLM_TRUNCATED`、`LLM_EMPTY_RESPONSE`、`LLM_INVALID_RESPONSE` | 检查响应是否完整及接口兼容性 |
| 摘要 | `LLM_INVALID_JSON`、`LLM_SCHEMA_INVALID` | 检查模型输出是否符合[摘要格式](./architecture.md#asr) |

<a id="cli"></a>

## 命令行

### 只使用 Docker

先启动 API，再将录音放在 `data/demo`，或把挂载源替换为已有录音目录。临时容器通过内部地址访问 API。

```bash
mkdir -p data/demo
docker compose run --rm --no-deps -v "$PWD/data/demo:/input:ro" \
  -e ASR_BASE_URL=http://api:8000 api asr-text
```

在提示符后输入 `/input/meeting.wav` 处理单个文件，或输入 `/input` 处理整个目录。仅查询任务时可直接使用 `docker compose exec api asr-text list`。

### 直接拖入本机文件

在 macOS 或 Linux 的仓库根目录运行 `./asr`。客户端优先使用项目的 `.venv`，否则用 Python 3.10+ 在 `.venv-cli` 中安装 HTTPX。API 和数据库仍由 Docker 运行。

输入文件夹时，终端按文件名依次处理当前层的录音，跳过隐藏文件、符号链接和子目录。

- `/watch` 继续查看任务，`/retry` 重试失败任务。两者都可指定任务 ID，省略时使用本次会话的最近任务。
- `Ctrl+C` 停止本地等待和剩余上传，已提交的任务继续执行。输入 `/quit` 退出。

### 脚本调用

```bash
./asr process ./meeting.wav --json
./asr upload ./meeting.wav
./asr task "<task_id>" --watch
./asr show "<recording_id>"
./asr retry "<task_id>" --wait
./asr list --page 1 --page-size 10
```

`process` 等待结果，`upload` 只返回上传响应。确认需要清理时，`./asr delete "<recording_id>"` 会删除录音和所有关联任务。

交互终端自动预览摘要，断流后回退到轮询。默认等待上限为交互模式 1800 秒、单次命令 180 秒。长录音可用 `./asr --wait-timeout 3600`。连接其他服务时指定 `--base-url` 或 `ASR_BASE_URL`。
