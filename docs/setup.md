# 部署与配置

[返回首页](../README.md) · [本地开发](#local) · [模型配置](#models) · [环境变量](#config) · [测试与排错](./reference.md#tests)

以下命令在仓库根目录执行。可以用 Docker Compose 一起启动 PostgreSQL 和 API，也可以在本地 Python 环境中连接已有数据库。

## Docker Compose

首次配置时复制模板，已有 `.env` 时直接编辑原文件。

```bash
test -f .env || cp .env.example .env
```

按需填写[模型配置](#models)。默认 Compose 监听所有网络接口，服务没有鉴权。仅在本机调试时，建议在 `.env` 中设置 `API_BIND=127.0.0.1`。若 8000 端口被占用，设置 `API_PORT=18000` 并相应修改请求地址。

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f api
```

等待 `db` 和 `api` 都显示 `healthy`。用 Ctrl+C 退出日志查看，打开 [Swagger UI](http://127.0.0.1:8000/docs) 或 [HTTP 调试文件](../requests.http)。修改配置后重新执行启动命令。用 `docker compose down` 停止服务并保留数据卷。加上 `-v` 会删除数据库、音频和模型缓存。

应用启动时自动建表。数据库、录音与模型缓存分别使用 `pgdata`、`audio`、`models` 三个卷。Compose 的数据库只在容器网络内提供服务。详见[容器部署与持久化](./reference.md#docker)。

<a id="models"></a>
## 模型配置

**演示转写**　默认 `ASR_BACKEND=mock` 模拟 5～15 秒延迟，约 20% 的任务会在转写阶段失败。成功时使用固定会议文本，无需下载模型。可用 [requests.http](../requests.http) 自带的样例验证接口。

**本地 Whisper 转写**　如需识别上传文件中的语音，使用下列 Compose 配置并重新构建。首次使用会下载模型，也可指定已有的模型目录。运行本地 Python 服务时需要安装 `.[asr]` 可选依赖。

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

- 本地运行时安装 `.venv/bin/python -m pip install -e '.[bailian]'`，然后重启 API。Compose 用户执行 `docker compose up -d --build`，构建时会根据 `ASR_BACKEND` 安装百炼依赖。
- 北京地域可以使用上面的公共地址，也可按[百炼接入指南](https://help.aliyun.com/zh/model-studio/audio-realtime-websocket-access)换成业务空间专属域名，地址末尾不要加 `?model=...`。密钥和服务地域需匹配。
- 录音会按播放速度传到百炼，可能产生费用。仅上传获准交给云服务处理的文件。首次建议用短录音，长录音可用 `./asr --wait-timeout 3600` 延长等待时间。
- 人名容易被识别成同音词时，可填 `ASR_HOTWORDS=小林,小周,录音接口`。请按实际会议调整，留空即不发送词表。

填好密钥后，也可以先单独验证转写。下面的命令会把指定录音发给百炼，在本机终端打印原文，无需重启原有服务，不写数据库，也不调用摘要模型。请将路径换成自己的测试录音。

```bash
RUN_REAL_BAILIAN=1 ASR_TEST_AUDIO=./data/demo/meeting.wav \
  .venv/bin/python -m pytest -q -s tests/test_real_asr.py -k bailian
```

**生成摘要**　转写成功后调用真实的 OpenAI 兼容模型。将以下值换成自己的配置。服务会在基础地址后追加 `/chat/completions`，并将转写文本发送给模型。请确认录音内容适合交给所选服务处理。

```dotenv
LLM_BASE_URL=https://your-provider.example/v1
LLM_MODEL=your-model
LLM_API_KEY=your-key
```

缺少其中任一项时仍能上传和查询，但转写成功后任务会以 `LLM_NOT_CONFIGURED` 失败。补齐配置并重启后，可用原失败任务 ID 发起重试。详见[转写和摘要实现](./reference.md#asr)。

<a id="local"></a>
## 本地开发

准备 Python 3.12 和 PostgreSQL 16。先在项目根目录安装服务和命令行工具。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
test -f .env || cp .env.example .env
```

已有数据库时直接在 `.env` 填写连接信息。新建本地开发库可使用下列命令，将密码替换为与 `.env` 中一致的非空值。

```bash
docker run -d --name asr-text-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_DB=asr_text -e POSTGRES_USER=asr_app -e POSTGRES_PASSWORD=your-password \
  -v asr-text-pgdata:/var/lib/postgresql/data postgres:16
```

确认数据库就绪后，启动单进程 API。使用真实转写时先按[模型配置](#models)安装对应的可选依赖。

```bash
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

另开终端，在项目根目录运行 `./asr`，拖入文件或文件夹后按回车。也可用 `./asr process ./meeting.wav` 处理单个文件。查看[命令行参数](./reference.md#cli)或[运行测试](./reference.md#tests)。

<a id="config"></a>
## 环境变量

完整模板见 [.env.example](../.env.example)；本地 `.env` 不应提交。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `POSTGRES_PASSWORD` | Compose 默认开发密码 | 数据库密码；公网部署建议在 `.env` 自行设置随机密码 |
| `API_BIND`、`API_PORT` | `0.0.0.0`、`8000` | Compose 对外监听地址与宿主机端口；仅本机访问可设 `API_BIND=127.0.0.1` |
| `DB_HOST`、`DB_PORT`、`POSTGRES_DB`、`POSTGRES_USER` | `127.0.0.1`、`55432`、`asr_text`、`asr_app` | 本地 PostgreSQL 连接；Compose 内自动改为 `db:5432` |
| `AUDIO_DIR` | `./data/audio` | 音频磁盘目录；Compose 内为 `/data/audio` |
| `WORKER_CONCURRENCY` | `1` | 后台消费者协程数；单实例部署不要启动多个 API 进程共用同一数据库 |
| `ASR_BACKEND` | `mock` | `mock`、`faster_whisper` 或 `bailian_realtime` |
| `ASR_MODEL` | `small` | 本地模型名、模型目录或百炼实时语音模型 ID |
| `ASR_API_KEY` | 空 | 百炼转写密钥 |
| `ASR_WS_URL` | 北京公共地址 | 百炼 WebSocket 地址，不含查询参数 |
| `ASR_HOTWORDS` | 空 | 百炼即时热词，用中英文逗号分隔 |
| `ASR_DEVICE`、`ASR_COMPUTE_TYPE` | `cpu`、`int8` | faster-whisper 推理设备与精度 |
| `ASR_LANGUAGE` | 空 | 留空自动识别语言；中文录音建议设为 `zh` |
| `ASR_DOWNLOAD_ROOT` | 空 | 模型缓存目录；Compose 默认使用 `/models` 卷 |
| `INSTALL_ASR` | `0` | Compose 构建参数；设为 `1` 时安装 `faster-whisper` 可选依赖 |
| `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` | 空 | OpenAI 兼容摘要模型；未填写时任务在摘要阶段以 `LLM_NOT_CONFIGURED` 失败 |
| `LLM_TIMEOUT_SECONDS` | `30` | 摘要请求总超时秒数 |
