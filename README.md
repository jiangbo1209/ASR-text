# ASR-text · 录音转写与智能摘要

上传录音后立即获得任务 ID。处理完成后可以查看原文、一句话摘要、要点和待办，也可以通过 [SSE](./docs/reference.md#stream) 实时预览摘要。

![从例会录音中提取发布决定和两项待办](./docs/assets/recording-flow.svg)

## 用 Docker Compose 启动

在仓库根目录准备配置文件。已有的 `.env` 会保留。

```bash
test -f .env || cp .env.example .env
```

在 `.env` 中填写数据库密码 `POSTGRES_PASSWORD` 和真实摘要模型的 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`。默认 **Mock 转写** 返回固定会议文本。要识别自己的录音，请先[配置百炼或 Whisper](./docs/setup.md#models)。

```bash
docker compose up -d --build --wait
```

- **试用接口**　打开 [Swagger UI](http://127.0.0.1:8088/docs)，或用 VS Code REST Client 逐条运行 [requests.http](./requests.http) 的第 1～4 条请求。
- **处理文件或目录**　使用 [Docker 终端](./docs/reference.md#cli)，也可在 macOS 或 Linux 上运行 `./asr` 并拖入录音。支持 WAV、MP3、M4A、AAC，单个文件最大 50 MiB。

## 处理流程

```mermaid
flowchart LR
    C[客户端] -->|上传| A[FastAPI]
    A -->|保存文件| F[(音频卷)]
    A -->|登记录音和任务| D[(PostgreSQL)]
    D -->|领取任务| W[asyncio 后台协程]
    F --> W
    W --> T[语音转写] --> L[大模型摘要]
    L -->|保存结果| D
    A -->|返回 ID 或查询结果| C
```

**表结构与选型**　`recordings` 保存文件名、路径、大小和内容指纹，`tasks` 通过 `recording_id` 关联录音，保存每次处理的阶段、原文、摘要和错误。用 PostgreSQL 兼作队列，能在同一事务中创建录音和任务。固定数量的 asyncio 协程限制并发，代价是轮询有短暂延迟。

**失败与重启**　转写和摘要各自最多自动重试 3 次。手动重试失败任务会新建任务并保留历史。服务重启后，排队任务继续等待，转写中断时重新转写，摘要中断时复用已保存的原文。

**已知限制**　仅支持单实例恢复，尚未实现用户鉴权。请限制访问范围。外部模型请求超时或服务重启可能导致重复计费。

[部署与配置](./docs/setup.md) · [API 与命令行](./docs/reference.md) · [架构与数据表](./docs/architecture.md) · [测试与验收](./docs/acceptance.md)
