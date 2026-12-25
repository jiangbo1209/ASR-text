# ASR-text · 录音转写与智能摘要

把会议录音转成原文、摘要、要点和待办。支持 WAV、MP3、M4A、AAC，单个文件最大 50 MiB。

![会议录音处理示例：从转写原文中提取周五发布录音接口的决定，以及小林补测试、小周更新部署说明两项待办](./docs/assets/recording-flow.svg)

## 快速开始

首次使用时，将 [`.env.example`](./.env.example) 复制为 `.env`，按指南[配置摘要模型](./docs/setup.md#models)。在仓库根目录运行以下命令。

```bash
API_BIND=127.0.0.1 \
docker compose up -d --build
```

**交互终端**　服务启动后，在录音所在的电脑上，从仓库根目录运行以下命令。拖入录音文件或文件夹，按回车即可查看进度、原文和纪要。处理完成后可继续输入，`/quit` 退出。

```bash
./asr
```

**HTTP 调试**　打开 [Swagger UI](http://127.0.0.1:8000/docs)，或在 VS Code REST Client 中依次执行 [requests.http](./requests.http) 的第 1～4 条请求。用 `task_id` 查询进度，完成后用 `recording_id` 读取结果。

> 默认使用模拟转写，返回固定文本。要识别自己的录音，可[选择本地 Whisper 或阿里云百炼](./docs/setup.md#models)。未配置摘要密钥时，仍可测试上传、查询和失败重试。

## 服务如何处理录音

FastAPI 将音频保存到本地，PostgreSQL 的 `recordings` 表保存文件信息，`tasks` 表保留每次处理记录。后台协程直接读取待处理记录，无需额外的队列服务。

单实例重启后，排队任务按序处理，转写中断会重新转写，摘要中断则复用已保存的原文。失败任务可手动重试，重复上传会创建新录音。

**使用指南**　[部署与配置](./docs/setup.md) · [命令行](./docs/reference.md#cli) · [接口与错误码](./docs/reference.md#api) · [测试与排错](./docs/reference.md#tests)

**技术设计**　[架构与取舍](./docs/architecture.md) · [表结构](./docs/reference.md#schema) · [重启恢复](./docs/architecture.md#recovery) · [已知限制](./docs/architecture.md#limits)
