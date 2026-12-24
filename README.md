# ASR-text

录音转写与智能摘要 API，采用 Python 3.12、FastAPI 和 PostgreSQL 16。目录分层参考 [MeetingToText](https://github.com/a76854/MeetingToText)。[分阶段开发计划](./阶段性的工作.md) 中的功能按批次交付。

**Day 1 已支持上传录音和按任务 ID 查询。** 上传成功返回 202。当前版本不启动消费者，任务会停留在 `pending`，重启后仍可查询。模拟转写、真实摘要、列表、详情、重试和删除留待后续阶段。

## 本地启动

准备一个 PostgreSQL 16 数据库和可在该库建表的角色。已有容器可直接复用，使用宿主机映射端口。示例配置连接 `127.0.0.1:55432`，库名 `asr_text`，角色 `asr_app`。

如需全新的开发库，可在空闲端口用 Docker 创建。已有数据库时跳过这一步。

```bash
# 先在当前终端设置 POSTGRES_PASSWORD，再执行下列命令
docker run -d --name asr-text-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_DB=asr_text -e POSTGRES_USER=asr_app \
  -e POSTGRES_PASSWORD="${POSTGRES_PASSWORD:?请先设置数据库密码}" \
  -v asr-text-pgdata:/var/lib/postgresql/data postgres:16
```

在仓库根目录首次准备 Python 环境。已有虚拟环境和 `.env` 时跳过。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
test -f .env || cp .env.example .env
```

在 `.env` 填入 PostgreSQL 连接参数和密码，确认 `AUDIO_DIR` 可写。模型相关的 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY` 可留空，Day 1 不会发起模型请求。启动服务后打开 [Swagger UI](http://127.0.0.1:8000/docs)。

```bash
.venv/bin/python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

按 Ctrl+C 停止前台服务。文件和数据库数据会保留，重启时需使用原目录及数据库。启动时连接失败会直接报错，请检查容器状态、端口、库名和凭证。

## 调试

可用 VS Code REST Client 打开 [requests.http](./requests.http)，先运行上传再运行查询。示例内置非空测试字节，无需录音素材。也可以使用真实文件，按实际情况替换文件路径和任务 ID。

```bash
curl -i -F 'file=@./meeting.wav' http://127.0.0.1:8000/v1/recordings
curl -i 'http://127.0.0.1:8000/v1/tasks/<替换为返回的任务ID>'
```

| 路径 | 成功 | 失败 |
|---|---|---|
| `POST /v1/recordings` | multipart 的 `file`，返回 202 和 `recording_id`、`task_id`、`status` | 缺文件、空文件、非法后缀返回 400，超过 52,428,800 字节返回 413 |
| `GET /v1/tasks/{task_id}` | 返回 200 和任务状态、录音 ID、尝试序号、错误及时间 | UUID 格式错误返回 400，不存在返回 404 |

仅校验非空文件、文件大小和 wav/mp3/m4a/aac 后缀，忽略大小写。当前不检查音频编码。错误响应含 `error.code`、`message`、`request_id`、`details`，可通过响应头 `X-Request-ID` 关联日志。

## 持久化设计

```mermaid
flowchart LR
    A[上传] --> B[分块校验并写临时文件]
    B --> C[按 UUID 命名并落盘]
    C --> D[事务中创建录音和任务]
    D --> E[返回 202 pending]
    D -->|明确回滚| F[清理文件]
    G[任务查询] --> H[(PostgreSQL)]
    D --> H
```

- 启动时在事务中执行 [初始化 SQL](./sql/001_init.sql)。重复启动保留已有数据。后续表结构变更需要额外迁移。
- `recordings` 存相对路径、展示名、字节数与创建时间，音频保存在本地数据目录。文件名取服务端生成的 UUID，客户端名称不参与路径拼接。
- `tasks` 通过外键关联录音。序号标识处理次数，部分唯一索引保证一条录音最多有一个活动任务。删除录音行会级联删除任务记录。
- PostgreSQL 与磁盘不共享事务。落盘后若插入失败则回滚并清理文件。进程异常退出或提交结果无法确认时可能保留孤立文件，自动清理尚未实现。

## 验证

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check backend tests
```

测试需要可用的开发库，角色需具有该库的 CREATE 权限。每个用例创建并清理独立的临时 schema，音频写入测试临时目录。覆盖四种后缀、文件上限及前后各 1 字节、非法参数、磁盘故障、第二条插入失败、任务查询和数据库约束。
