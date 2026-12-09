# 运行说明

## 演示数据

`data/` 下的菜谱和设备参数是为公开版独立编写的示例。示例中的工序时长用于复现排程界面和约束行为。竞赛原始菜谱、参赛环境账号和运行记录另行保管。

本地默认使用 SQLite 和词面向量检索。若要试用容器模式，可先复制 `.env.example` 为 `.env` 并为数据库设置自己的密码，再执行 `docker compose up -d --build`。容器模式会拉取 Ollama 和模型，首次启动需要网络。个人的模型密钥只写入本地环境变量或 `.env`。

需要本地账号功能时，使用 `python scripts/password_hash.py` 生成自选密码的哈希，再设置 `AUTH_ENABLED=1`、`AUTH_USERNAME` 和 `AUTH_PASSWORD_HASH`。

## 排程接口

向 `POST /api/plan` 提交 3–5 个精确菜名。例如：

```json
[
  {"id":1,"name":"家常鲈鱼"},
  {"id":2,"name":"清蒸带鱼"},
  {"id":3,"name":"香菜黄油烤明虾"}
]
```

响应包含 `overview`、`cookingTimeline`、`ingredientsSummary`、`detailTimeline` 和 `recipeDetail` 五部分。浏览器工作台还提供版本、执行进度、提醒和阅读版导出。
