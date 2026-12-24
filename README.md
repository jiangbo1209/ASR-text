# ASR-text

录音转写与智能摘要后端，采用 Python 3.12、FastAPI 和 PostgreSQL。项目按阶段实现，进度及取舍见[开发计划](./阶段性的工作.md)。

## 本地开发

准备 PostgreSQL 16 数据库和可在该库建表的专用角色。连接已有容器时，确认已启动容器，使用宿主机映射端口。下面的环境示例默认访问 127.0.0.1:55432，数据库为 asr_text，角色为 asr_app。

在仓库根目录执行以下命令。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
# 首次配置时复制示例，编辑 .env 填入自己的 PostgreSQL 连接信息
test -f .env || cp .env.example .env
# 配置后运行
python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

打开 [接口文档](http://127.0.0.1:8000/docs) 检查服务。启动时由应用在事务中执行 [初始化 SQL](./sql/001_init.sql)。再次启动保留已有数据。数据库无法连接时服务启动失败，模型密钥留空不影响启动。

## 数据库

- 一份录音对应一行 `recordings`，本地磁盘保存文件，数据库保存相对路径、展示名、字节数与创建时间。
- `tasks` 通过外键关联录音。序号标识处理次数，部分唯一索引保证一条录音最多有一条活动任务。删除录音行会级联删除任务记录。
- 在开发库运行 `python -m pytest -q`。每个用例创建并清理独立的临时 schema，测试角色需具有该库的 CREATE 权限。
