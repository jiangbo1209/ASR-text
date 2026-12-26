# ASR-text · 录音转写与智能摘要

上传一段录音，异步获取原文、摘要、要点和待办。支持 WAV、MP3、M4A、AAC，单个文件最大 50 MiB。

![例会录音经转写后生成发布决定和两条待办事项](./docs/assets/recording-flow.svg)

## 用 Docker Compose 启动

在仓库根目录按顺序执行。首次使用时先复制[配置模板](./.env.example)，再填写摘要模型参数。已有的 `.env` 会保留。

```bash
test -f .env || cp .env.example .env
# 在 .env 填写 LLM_BASE_URL、LLM_MODEL 和 LLM_API_KEY
docker compose up -d --build --wait
```

默认用 **Mock 转写**，每次尝试等待 5～15 秒，有 20% 的概率模拟失败。摘要调用真实模型，未配置密钥时会在摘要阶段返回 `LLM_NOT_CONFIGURED`。要识别自己的录音，请先[配置阿里云百炼或 Whisper](./docs/setup.md#models)。

- **试用接口**　打开 [Swagger UI](http://127.0.0.1:8088/docs)，或用 VS Code REST Client 打开 [requests.http](./requests.http)。按第 1～4 条上传、轮询、列出录音并查看结果。内置测试字节仅适用于 Mock。
- **重复上传**　同一份录音改名或同时上传多次，服务会[按内容去重](./docs/reference.md#idempotency)，复用已有录音和最新任务。
- **实时摘要**　上传后即可[订阅 SSE](./docs/reference.md#stream)，查看模型逐步生成的内容。交互终端自动预览一句话摘要，完成后显示完整纪要。
- **批量处理**　在录音所在电脑运行 `./asr`，拖入文件或文件夹即可。也可[直接用 Docker 运行终端](./docs/setup.md#cli)，无需安装 Python。

## 一份录音如何变成纪要

```mermaid
flowchart LR
    C[客户端] -->|上传录音| A[FastAPI]
    A -->|保存文件| F[(音频卷)]
    A -->|创建录音和任务| D[(PostgreSQL)]
    A -->|首次 202 · 复用 200| C
    D -->|领取任务| W[asyncio 后台协程]
    F --> W
    W --> T[转写] --> L[真实 LLM 摘要]
    L -->|保存结果| D
    W -.->|失败后记录下次重试时间| D
```

[两张表](./sql/001_init.sql)通过 `tasks.recording_id` 关联，一份录音可以有多次处理记录。`recordings` 保存文件名、存储路径和大小，`tasks` 保存每次处理的阶段、原文、摘要和错误。失败后手动重试会保留旧任务，重复重试同一任务返回 409 和已有的新任务 ID。

**自动重试**　转写和摘要各自最多重试 3 次，依次等待 1、2、4 秒。等待时沿用原任务 ID 和阶段，后台协程可以处理其他录音。重试耗尽后才进入 `failed`。摘要重试直接使用已保存的原文。

**为什么用数据库排队？** 录音和首个任务能在同一事务中写入，部署只需 API 和 PostgreSQL。模型调用主要耗时在等待响应，用固定数量的 asyncio 协程即可限制并发。轮询会带来短暂延迟。

**服务重启后**，排队任务继续处理，转写中断会重新转写，摘要中断则从摘要阶段继续。数据库保留重试次数和下次执行时间。

**已知限制**　仅支持单实例恢复。服务没有用户鉴权，请限制访问范围。需要让他人直接上传录音时，可启用[独立分享页](./docs/setup.md#share)。配置错误也会重试，超时或重启可能导致模型重复计费。

[部署与配置](./docs/setup.md) · [接口与错误码](./docs/reference.md#api) · [架构与取舍](./docs/architecture.md) · [验收与测试](./docs/acceptance.md)
