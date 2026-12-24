# ASR-text

录音转写与智能摘要后端，采用 Python 3.12、FastAPI 和 PostgreSQL。项目按阶段实现，进度及取舍见[开发计划](./阶段性的工作.md)。

## 本地开发

在仓库根目录执行以下命令。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

打开 [接口文档](http://127.0.0.1:8000/docs) 检查服务。初始版本只装配应用入口，业务路由和数据库连接将在后续提交中加入。
