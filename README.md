# 智能烹饪调度 Agent

本项目获得 **2026 年浙江省大学生人工智能竞赛三等奖**。

选 3–5 道菜，系统读取菜谱的步骤、温度、时长和设备要求，生成一份可以按时间执行的烹饪计划。项目面向方太智能烹饪赛题，公开演示版附带独立编写的样例菜谱，可在本地试用。

## 可以做什么

- **多菜并行排程**。同时检查人工占用、灶眼、蒸烤箱层位、温度和步骤依赖。烤箱可在备料时预热，食材和设备都准备好之后才安排入炉。
- **动态重排**。处理临时加菜、操作延迟和设备故障。执行中的步骤和资源分配在重排时受到保护。
- **执行与复盘**。可跟随时间轴查看提醒、确认完成步骤、比较排程版本，并导出阅读版 HTML、A4 打印版或 JSON。
- **烹饪顾问**。支持菜单建议和连续追问。未启用模型时，网页仍可提供根据样例菜谱整理的提示。

## 演示

![多菜排程工作台](docs/images/planning.png)

![可离线保存和打印的烹饪计划](docs/images/print.png)

![菜单烹饪顾问](docs/images/advisor.png)

## 本地启动

建议使用 Python 3.12。在仓库根目录执行以下命令。默认本地模式使用 SQLite 和词面向量检索，启动时会加载随仓库提供的样例菜谱。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r backend/requirements.txt
.\.venv\Scripts\python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

打开 [本地工作台](http://127.0.0.1:8000/)，点击「经典三菜」并生成排程。接口文档路径为 `/docs`。可选 Docker Compose 启动方式见 [运行说明](docs/run.md)。

```powershell
.\.venv\Scripts\python -m pip install pytest
.\.venv\Scripts\python -m pytest -q
```

## 实现

FastAPI 接收菜单，LangGraph 编排解析、求解、校验和通知，OR-Tools CP-SAT 根据资源和工序约束生成计划。SQLAlchemy 持久化计划和版本，ChromaDB 检索相似工序。进阶模式可配置 MySQL、Ollama 或云端模型。

- [数据说明和接口示例](docs/run.md)
- [排程模型和验证口径](docs/scheduling.md)

如果这个项目对你有帮助，欢迎在 GitHub 点一个 **Star**。
