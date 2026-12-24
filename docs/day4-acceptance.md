# Day 4 验收记录（2026-12-24 UTC）

本次验收范围：从远端全新克隆并通过根目录 Compose 真实启动、完成一次端到端调用，随后核对提交历史、仓库访问权限和提交链接。按本次要求，**未执行关键回归测试，也未预留额外交付缓冲**。以下记录已脱敏，不包含 API Key、完整模型响应体或真实用户录音。

## 1. 全新克隆与 Compose 启动

在独立临时目录执行：

```bash
git clone https://github.com/jiangbo1209/ASR-text.git "$fresh"
cd "$fresh"
cp .env.example .env    # 填入随机 POSTGRES_PASSWORD 和真实 LLM_* 配置
API_PORT=18000 docker compose up --build -d
```

- 远端 `main` 与克隆 HEAD 均为 `7e7caebdc47b4c03aa5384a0835db57fdb14bb36`（`docs: 补充 Docker Compose 启动说明`）。
- 本地 `8000` 端口已有开发服务占用，因此按 README 约定用 `API_PORT=18000` 覆盖宿主机端口；Compose 默认仍为 `127.0.0.1:8000`。
- 从空数据卷启动，无需手动建表：`db`（PostgreSQL 16）和 `api`（`python:3.12-slim` 构建）均进入 `healthy`。
- API 启动日志包含 `event=llm_configured model=deepseek-v4.1-flash-1214`、`event=workers_started concurrency=1` 和 `Application startup complete`；容器内 `asr --version` 输出 `asr 0.1.0`。
- `.env` 被 `.gitignore` 与 `.dockerignore` 排除；Compose 变量校验在缺少 `POSTGRES_PASSWORD` 时直接报错。

## 2. 真实端到端调用

使用非空测试字节 `fresh-meeting.wav` 对 `http://127.0.0.1:18000` 验证六个接口：

1. **上传**：`POST /v1/recordings` 返回 HTTP 202，录音 `eac67dba-191f-48f9-88fb-53bf7463bc42`、首任务 `359baa7a-31d0-4dc0-84b7-602affe4b541`，初始状态 `pending`。
2. **任务查询与随机失败**：轮询首任务，状态由 `transcribing` 进入 `failed`，`attempt_no=1`，`error.code=ASR_MOCK_FAILED`、`error.stage=transcribing`（约 11 秒，命中题目要求的约 20% Mock 失败概率）。
3. **失败重试**：`POST /v1/tasks/359baa7a-31d0-4dc0-84b7-602affe4b541/retry` 返回 HTTP 202，创建任务 `e1b5d289-09ef-4abf-a47a-e1081075830a`（`attempt_no=2`）；再次重试同一旧任务返回 HTTP 409 `TASK_ALREADY_RETRIED`，`details.task_id` 指向新任务。
4. **真实摘要成功**：新任务经历 `transcribing → summarizing → done`，耗时约 10.3 秒（ASR 约 6.9 秒，真实 LLM 请求约 3.4 秒）。
5. **录音详情**：`GET /v1/recordings/eac67dba-191f-48f9-88fb-53bf7463bc42` 返回 HTTP 200，`latest_task` 为 `attempt_no=2, status=done`，包含 46 字 Mock 转写和真实模型生成的 `summary`、`key_points`、`todos`。
6. **录音列表**：`GET /v1/recordings?page=1&page_size=20` 返回 `total=1`，唯一录音的 `latest_task` 指向重试后的任务，重试未增加录音总数。
7. **容器内 CLI**：`docker compose exec -T api asr show <recording_id>` 正常输出转写、摘要、要点和待办。
8. **日志串联**：API 日志可按 `task_id=e1b5d289-...` 还原 `task_claimed → asr_started → asr_finished → task_status_changed → llm_request_started → llm_request_succeeded → task_done`。
9. **重启持久化**：执行 `docker compose restart` 后 API 恢复 `healthy`，录音详情和列表仍返回原完成结果（数据库与音频卷保留）。
10. **删除清理**：`DELETE /v1/recordings/eac67dba-191f-48f9-88fb-53bf7463bc42` 返回 HTTP 204 且响应体为空；`/data/audio` 中对应文件已移除；详情查询与首任务、重试任务查询均返回 404，列表 `total=0`。

验证结束后在克隆目录执行 `docker compose down -v` 清理容器、网络与数据卷，并删除临时克隆和临时文件。

## 3. 历史、权限与链接核对

- **仓库权限与可访问性**：GitHub API 返回 `private=false`、`visibility=public`、`default_branch=main`、`archived=false`、`disabled=false`；`main` 分支未受保护。匿名 `git clone`、`git ls-remote` 成功，仓库主页 `https://github.com/jiangbo1209/ASR-text` 与 `raw.githubusercontent.com/.../main/README.md` 均返回 HTTP 200，说明评审者无需额外权限即可访问。推送成功也确认当前账号具备写权限。
- **敏感文件检查**：当前跟踪文件及全部历史路径中均未出现 `.env`、`data/`、`*.log`、音频扩展文件；真实凭证只存在于本地被忽略的 `.env`。
- **提交历史**：验收时远端 `main` 指向 `7e7caeb`，共 16 次真实提交、无合并提交，按时间从早到晚如下：

```text
e93b77e chore: 初始化 FastAPI 后端与开发配置
a24cb4e feat(db): 添加 PostgreSQL 录音与任务表及约束
08d0ac6 feat(api): 实现录音上传和初始任务查询
be6962d docs: 完善本地启动、接口验收、架构与重启行为说明
8e0ec78 feat(worker): 实现后台领取和模拟转写
abf40c6 feat(llm): 接入真实摘要并校验结构化结果
57ea9e7 feat(api): 返回录音详情和完整处理结果
9c87ba9 docs: 补充 Day 2 验收记录和运行说明
90d8036 feat(api): 支持录音分页和最新任务查询
5767ec8 feat(tasks): 支持失败重试并处理重复请求
5971f62 feat(recordings): 清理录音文件和关联任务
a9c035f docs: 补充 Day 3 接口说明与验收记录
d96f965 feat(cli): 支持按本地路径上传并处理录音
39db88a docs: 精简 README 并拆分详细参考
57adf1a build: 支持 Docker Compose 一键启动 API 和 PostgreSQL
7e7caeb docs: 补充 Docker Compose 启动说明
```

- **提交链接**：以上 16 个提交的 `https://github.com/jiangbo1209/ASR-text/commit/<full-sha>` 页面逐一核对均返回 HTTP 200。仓库默认分支与远端 HEAD 和克隆 HEAD 一致。
- **说明**：执行 `docker compose restart` 时两个容器同时重启，API 日志在数据库停机瞬间出现一次连接中断记录，随后正常停止并启动，数据与健康检查均恢复，不影响本次验收结论。
