"""应用入口：lifespan 自动建表 + 数据入库 + 全量预解析 + 静态前端托管。"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import config, auth
from .api import extend, plan, workspace, management, advice
from .models import init_db
from .rag import chroma_store

log = logging.getLogger("cooking-agent")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("== 启动：自动建表 ==")
    auth.validate_config()
    init_db()
    log.info("== 数据入库（幂等）==")
    from .rag.ingest import ingest_all
    stats = ingest_all()
    log.info("入库统计: %s", stats)
    log.info("== 预解析精细菜谱 ==")
    from .agent.parse_agent import preparse_all
    log.info("预解析统计: %s", preparse_all())
    # LLM 后台增温：云 key 或本地 Ollama 任一可用即真调模型升级解析缓存；
    # API 立即可用（先以规则结果服务），增强版缓存就绪后自动生效
    from .agent import llm_client
    from .agent.parse_agent import start_llm_warmup_background
    b = llm_client.resolve_backend()
    if start_llm_warmup_background():
        log.info("LLM 后台增温已启动: %s/%s", b["kind"], b["model"])
    else:
        log.info("LLM 不可用（无云 key 且 Ollama 未就绪），规则引擎服务中")
    log.info("Chroma 集合: %s", chroma_store.counts())
    yield


app = FastAPI(title="智能烹饪调度 Agent", version="2.0.0",
              description="多菜并行烹饪规划（多菜协同）—— 官方契约端点 POST /api/plan",
              lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.add_middleware(auth.LoginMiddleware)
app.include_router(auth.router)
app.include_router(plan.router)
app.include_router(extend.router)
app.include_router(workspace.router)
app.include_router(management.router)
app.include_router(advice.router)

app.mount("/", StaticFiles(directory=str(config.WEB_DIR), html=True), name="web")
