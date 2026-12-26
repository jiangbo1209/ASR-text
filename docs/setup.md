# Docker Compose 部署与配置

[返回首页](../README.md) · [容器终端](#cli) · [模型配置](#models) · [环境变量](#config) · [验收](./acceptance.md)

## 首次启动

准备带 Compose v2 或更高版本的 Docker，进入仓库根目录。API、后台协程和 PostgreSQL 由一个 Compose 项目管理，无需在宿主机启动 Python 服务或数据库。

```bash
test -f .env || cp .env.example .env
```

在 `.env` 中设置数据库密码和[模型参数](#models)。请在首次创建数据库卷前设定 `POSTGRES_PASSWORD`，已有卷会沿用初始化时的密码。模板仅监听本机。如果绕过模板且未指定 `API_BIND`，Compose 会监听所有网卡。服务没有鉴权，请勿直接暴露到公网。

```bash
docker compose up -d --build --wait
docker compose ps
```

两项服务均显示 `healthy` 后，打开 [Swagger UI](http://127.0.0.1:8088/docs)。若 8088 已占用，在 `.env` 设置 `API_PORT=18000`，并同步修改浏览器地址、[请求文件](../requests.http)的 `baseUrl` 或宿主机 CLI 的 `--base-url`。

| 操作 | 命令 |
|---|---|
| 更新密钥、模型名、热词或并发数 | `docker compose up -d --wait` |
| 切换转写后端、修改依赖或代码 | `docker compose up -d --build --wait` |
| 查看所选后端和任务进度 | `docker compose logs -f api` |
| 停止服务并保留数据 | `docker compose down` |
| 恢复已部署的服务 | `docker compose up -d --wait` |

单独执行 `docker compose restart` 不会重新读取 `.env`。服务启动时自动建表。数据库、录音与模型缓存分别存放在 `pgdata`、`audio`、`models` 三个卷中。**不要给日常停止命令加 `-v`**，它会删除这些卷。

<a id="cli"></a>
## 在容器里使用终端

先将测试录音放入项目下的 `data/demo` 目录。下面的命令只读挂载这个目录，临时容器只运行 CLI，通过内部地址连接已启动的 API。

```bash
mkdir -p data/demo
docker compose run --rm --no-deps -v "$PWD/data/demo:/input:ro" \
  -e ASR_BASE_URL=http://api:8000 api asr-text
```

在提示符后输入 `/input` 处理整个目录，或输入 `/input/meeting.wav` 处理单个文件。输入 `/quit` 退出。也可以把命令里的 `$PWD/data/demo` 换成已有录音目录的绝对路径。只查询已有任务时，在 API 容器内直接执行 `docker compose exec api asr-text list`。

希望直接拖入电脑上的任意文件时，可使用[宿主机客户端](./reference.md#cli) `./asr`。两种客户端都连接同一个 Docker 服务。

<a id="models"></a>
## 模型配置

**失败与自动重试**　转写或摘要阶段失败后，任务保持原阶段并释放消费者，按 1、2、4 秒指数退避自动重试，最多 3 次，耗尽后才进入 `failed`。转写成功进入摘要阶段时重新计数，因此两个阶段各有 3 次预算；重试计数与下次时间保存在 PostgreSQL，重启后继续等待。当前实现不区分错误类型，配置缺失、鉴权失败、非法 JSON、源文件缺失等确定性错误也会重试；次数与退避固定为代码常量，不提供环境变量。等待期间手动重试返回 409，修复配置并重启后可对最终失败任务调用重试接口。真实 ASR（尤其是百炼）和摘要模型的超时重试可能重复调用并计费。

**演示转写**　默认 `ASR_BACKEND=mock` 模拟 5～15 秒延迟，每次转写尝试有 20% 的概率失败。成功时使用固定会议文本，无需下载模型。可用 [requests.http](../requests.http) 自带的样例验证接口。

**容器内 Whisper 转写**　如需识别上传文件中的语音，使用下列 Compose 配置并重新构建。首次使用会下载模型，也可指定已有的模型目录。

```dotenv
INSTALL_ASR=1
ASR_BACKEND=faster_whisper
ASR_MODEL=small
ASR_LANGUAGE=zh
```

**百炼实时语音转写**　用下面这组配置替换 `.env` 的转写配置，保留数据库和 `LLM_*` 设置。把北京地域的百炼密钥填入 `ASR_API_KEY`，无需下载 Whisper。密钥只保存在服务端，不会自动复用摘要密钥。

```dotenv
ASR_BACKEND=bailian_realtime
ASR_MODEL=qwen-audio-3.1-realtime-flash
ASR_LANGUAGE=zh
ASR_API_KEY=
ASR_WS_URL=wss://dashscope.aliyuncs.com/api-ws/v1/realtime
ASR_HOTWORDS=
INSTALL_ASR=0
```

- 执行 `docker compose up -d --build --wait`，镜像会根据 `ASR_BACKEND` 安装百炼依赖。
- 北京地域可以使用上面的公共地址，也可按[百炼接入指南](https://help.aliyun.com/zh/model-studio/audio-realtime-websocket-access)换成业务空间专属域名，地址末尾不要加 `?model=...`。密钥和服务地域需匹配。
- 录音会按播放速度传到百炼，可能产生费用。仅上传获准交给云服务处理的文件。首次建议用短录音，长录音可用 `./asr --wait-timeout 3600` 延长等待时间。
- 人名容易被识别成同音词时，可填 `ASR_HOTWORDS=小林,小周,录音接口`。请按实际会议调整，留空即不发送词表。

**生成摘要**　转写成功后调用真实的 OpenAI 兼容模型。将以下值换成自己的配置。服务会在基础地址后追加 `/chat/completions`，并将转写文本发送给模型。请确认录音内容适合交给所选服务处理。

```dotenv
LLM_BASE_URL=https://your-provider.example/v1
LLM_MODEL=your-model
LLM_API_KEY=your-key
```

缺少其中任一项时仍能上传和查询，但转写成功后任务会以 `LLM_NOT_CONFIGURED` 失败。补齐配置并执行 `docker compose up -d --wait` 后，可用原失败任务 ID 发起重试。详见[转写和摘要实现](./reference.md#asr)。

<a id="config"></a>
## 环境变量

完整模板见 [.env.example](../.env.example)；本地 `.env` 不应提交。

| 配置项 | 模板值或容器内取值 | 说明 |
|---|---|---|
| `POSTGRES_PASSWORD` | Compose 默认开发密码 | 数据库密码；建议首次启动前在 `.env` 自行设置随机密码 |
| `API_BIND`、`API_PORT` | `127.0.0.1`、`8088` | 模板仅允许本机访问，未使用模板时注意检查实际绑定地址 |
| `DB_HOST`、`DB_PORT`、`POSTGRES_DB`、`POSTGRES_USER` | `db`、`5432`、`asr_text`、`asr_app` | Compose 内部连接，数据库不映射宿主机端口 |
| `AUDIO_DIR` | `/data/audio` | Compose 将录音卷挂载到此目录 |
| `WORKER_CONCURRENCY` | `1` | 后台消费者协程数；单实例部署不要启动多个 API 进程共用同一数据库 |
| `ASR_BACKEND` | `mock` | `mock`、`faster_whisper` 或 `bailian_realtime` |
| `ASR_MODEL` | `small` | 本地模型名、模型目录或百炼实时语音模型 ID |
| `ASR_API_KEY` | 空 | 百炼转写密钥 |
| `ASR_WS_URL` | 北京公共地址 | 百炼 WebSocket 地址，不含查询参数 |
| `ASR_HOTWORDS` | 空 | 百炼即时热词，用中英文逗号分隔 |
| `ASR_DEVICE`、`ASR_COMPUTE_TYPE` | `cpu`、`int8` | faster-whisper 推理设备与精度 |
| `ASR_LANGUAGE` | `zh` | 留空自动识别语言；中文录音建议设为 `zh` |
| `ASR_DOWNLOAD_ROOT` | 空 | 模型缓存目录；Compose 默认使用 `/models` 卷 |
| `INSTALL_ASR` | `0` | Compose 构建参数；设为 `1` 时安装 `faster-whisper` 可选依赖 |
| `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` | 空 | OpenAI 兼容摘要模型；未填写时任务在摘要阶段以 `LLM_NOT_CONFIGURED` 失败 |
| `LLM_TIMEOUT_SECONDS` | `30` | 摘要请求总超时秒数 |

<a id="share"></a>
## 临时分享录音处理服务

访客打开链接就能上传录音、查看进度、复制转写和摘要、删除本次录音。分享页运行在独立的 Compose 项目中，使用单独的 PostgreSQL 和录音卷。原服务仍在本机 8088 端口运行，完整接口文档见 [Swagger](http://127.0.0.1:8088/docs)。

**准备**　使用支持 `!reset` 的新版 Docker Compose。先按上文配置百炼真实转写和摘要模型，执行 `docker compose up -d --build --wait` 生成本机镜像。首次分享时在仓库根目录生成随机路径，仅保存在本地 `.env` 中。

```bash
grep -q '^SHARE_PATH=' .env || printf '\nSHARE_PATH=%s\n' "$(openssl rand -hex 24)" >> .env
docker compose -p asr-share -f compose.yaml -f compose.share.yaml up -d --no-build --wait
```

**获取地址**　启动后等待几秒，在仓库根目录执行以下命令。只将打印出的完整 HTTPS 地址发给可信访客。

```bash
host=$(docker logs asr-share-tunnel-1 2>&1 | grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -1)
share_path=$(sed -n 's/^SHARE_PATH=//p' .env)
test -n "$host" && test -n "$share_path" && printf '%s/%s/\n' "$host" "$share_path"
```

**关闭分享**　执行下面的命令会停止分享服务，保留其数据卷。本机 8088 服务继续运行。

```bash
docker compose -p asr-share -f compose.yaml -f compose.share.yaml down
```

- [Cloudflare Quick Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/) 提供临时域名，电脑需保持联网、唤醒且 Docker 正常运行。重启隧道后重新获取地址。该隧道不支持 SSE，分享页轮询任务状态。本机 SSE 仍可正常使用。
- 链接持有者能使用配置的百炼和摘要额度。写请求全站合计每分钟 3 次，允许短时突发，超限返回 429。请在使用后关闭分享。
- 公网网关禁止列出全部录音，支持按 ID 查询和删除。服务没有用户账户，知道 ID 或上传完全相同的文件可能访问同一份结果。仅上传获准分享的录音，离开页面前可删除文件和结果。
