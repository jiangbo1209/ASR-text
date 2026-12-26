# Docker Compose 部署与配置

[首页与首次启动](../README.md) · [模型](#models) · [运行参数](#config) · [更新与排查](#operations) · [临时分享](#share)

[compose.yaml](../compose.yaml) 启动 API 和 PostgreSQL 16。API 容器同时运行后台协程，启动时自动执行 [SQL 迁移](../sql)。按首页命令复制[配置模板](../.env.example)后，在仓库根目录编辑 `.env`。不要提交密钥。

<a id="models"></a>

## 模型配置

### 摘要模型

所有转写后端都需要配置兼容 OpenAI Chat Completions 的摘要服务。下面的示例值需要替换。

```dotenv
LLM_BASE_URL=https://your-provider.example/v1
LLM_MODEL=your-model
LLM_API_KEY=your-key
LLM_TIMEOUT_SECONDS=30
```

服务在基础地址后追加 `/chat/completions`，将转写文本发给模型。前三项缺少任意一项时，API 仍可启动，任务会在摘要阶段重试耗尽后报 `LLM_NOT_CONFIGURED`。单次请求总超时默认 30 秒。

### 转写后端

在同一份 `.env` 中修改已有的 `ASR_*` 配置，选择下列一种后端。仅提交允许由相应服务处理的录音和文本。

| 后端 | 适用场景 | 配置 |
|---|---|---|
| Mock | 验证接口和失败处理 | 保留模板的 `ASR_BACKEND=mock`。每次尝试等待 5～15 秒，有 20% 的概率模拟失败 |
| 阿里云百炼 | 云端识别真实录音 | 使用下方配置，音频按播放速度发送到百炼 |
| faster-whisper | 在容器内识别录音 | 使用下方配置，首次运行需要下载模型 |

**阿里云百炼**

```dotenv
ASR_BACKEND=bailian_realtime
ASR_MODEL=qwen-audio-3.1-realtime-flash
ASR_LANGUAGE=zh
ASR_API_KEY=
ASR_WS_URL=wss://dashscope.aliyuncs.com/api-ws/v1/realtime
ASR_HOTWORDS=
INSTALL_ASR=0
```

填入与服务地域匹配的 `ASR_API_KEY`，与摘要密钥分开配置。示例使用北京地域，地址末尾不要追加 `?model=`。需要提高专有名词的识别率时，可设置 `ASR_HOTWORDS=小林,录音接口`。构建镜像时会自动安装百炼依赖。

**faster-whisper**

```dotenv
ASR_BACKEND=faster_whisper
INSTALL_ASR=1
ASR_MODEL=small
ASR_LANGUAGE=zh
ASR_DEVICE=cpu
ASR_COMPUTE_TYPE=int8
```

`ASR_LANGUAGE` 留空可自动识别。`ASR_DOWNLOAD_ROOT` 留空时，Compose 将模型缓存在 `/models`。已有模型可以将 `ASR_MODEL` 设为容器内可读取的模型目录。

<a id="config"></a>

## 运行参数与数据保存

| 配置项 | 模板值 | 说明 |
|---|---|---|
| `API_BIND`、`API_PORT` | `127.0.0.1`、`8088` | 宿主机监听地址和端口，映射到 API 容器的 `8000`。未设置 `API_BIND` 时会监听所有网卡 |
| `POSTGRES_DB`、`POSTGRES_USER` | `asr_text`、`asr_app` | API 通过内部地址 `db:5432` 连接数据库，数据库端口不对外发布 |
| `POSTGRES_PASSWORD` | 空 | 留空会使用开发默认值。首次建库前设置随机密码，已有数据库卷沿用初始化时的密码 |
| `WORKER_CONCURRENCY` | `1` | 同时处理的任务数，范围 1～32。多余任务排队，保持单个 API 进程 |

`pgdata` 保存数据库，`audio` 保存录音，`models` 保存模型缓存。日常停服用 `docker compose down` 保留数据。**加上 `-v` 会删除这些卷。**

<a id="operations"></a>

## 更新与排查

| 操作 | 在仓库根目录执行 |
|---|---|
| 首次启动、切换后端或修改代码与依赖 | `docker compose up -d --build --wait` |
| 更新密钥、模型、热词或并发数 | `docker compose up -d --wait` |
| 检查容器健康和端口映射 | `docker compose ps` |
| 查看模型配置和后台任务进度 | `docker compose logs -f api` |

`docker compose restart` 不会重新读取 `.env`。修改配置并应用后，已失败的任务需要[手动重试](./reference.md#retry)。

- **端口冲突**　调整 `API_PORT`，同步修改浏览器地址、[requests.http](../requests.http) 的 `@baseUrl` 和本机客户端的 `--base-url`。
- **服务健康但任务失败**　健康检查只验证数据库和 API 可用。用 `task_id` 查日志中的 `task_retry_scheduled` 或 `task_failed`，再按[错误码](./reference.md#errors)排查。
- **无法连接数据库**　用 `docker compose logs db` 查看启动日志。核对数据库卷初始化时的账号和密码，避免为改密码误删数据卷。

<a id="share"></a>

## 可选的临时分享页

[分享配置](../compose.share.yaml) 通过 Cloudflare Quick Tunnel 提供[浏览器上传页](../deploy/upload.html)。该模式依赖本机 Docker 持续运行，使用独立的数据库和录音卷。使用[云端演示](./acceptance.md#demo)时可跳过本节。

使用支持 `!reset` 的 Docker Compose，先按上文配置百炼和真实摘要，构建默认项目的 `asr-text-api:latest` 镜像。以下命令在仓库根目录执行。

```bash
grep -q '^SHARE_PATH=' .env || printf '\nSHARE_PATH=%s\n' "$(openssl rand -hex 24)" >> .env
docker compose -p asr-share -f compose.yaml -f compose.share.yaml up -d --no-build --wait
```

隧道建立后运行下列命令获取完整链接。若没有输出，请检查 `asr-share-tunnel-1` 日志。重启隧道后需重新获取地址。

```bash
host=$(docker logs asr-share-tunnel-1 2>&1 | grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -1)
share_path=$(sed -n 's/^SHARE_PATH=//p' .env)
test -n "$host" && test -n "$share_path" && printf '%s/%s/\n' "$host" "$share_path"
```

分享页通过轮询展示进度，网关禁止列出全部录音，写请求全站合计每分钟 3 次，允许短时突发。持有链接的人可以消耗模型额度，知道录音 ID 或上传相同文件的人可能访问同一份结果。只向可信人员分享，用完后关闭临时服务。

```bash
docker compose -p asr-share -f compose.yaml -f compose.share.yaml down
```
