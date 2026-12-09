"""pytest 隔离环境：临时 SQLite + 临时 Chroma + hash 嵌入，会话级启动一次。"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

_TMP = Path(tempfile.mkdtemp(prefix="cook-ai-test-"))
os.environ["AUTH_ENABLED"] = "0"
os.environ["EMBED_BACKEND"] = "hash"
os.environ["LLM_BACKEND"] = "none"
os.environ["LLM_WARMUP"] = "0"
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP / 'test.db'}"
os.environ["CHROMA_DIR"] = str(_TMP / "chroma")
os.environ["SOLVER_TIME_LIMIT_S"] = "3"
os.environ["PHASE2_SLACK_MIN"] = "2"

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def boot():
    from app.agent.parse_agent import preparse_all
    from app.models import init_db
    from app.rag.ingest import ingest_all

    init_db()
    ingest_all()
    preparse_all()
    yield
