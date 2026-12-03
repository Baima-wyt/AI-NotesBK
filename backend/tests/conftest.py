"""pytest 公共夹具：临时数据目录 + 每用例清库 + TestClient。

注意：环境变量必须在导入 backend.app.* 之前设置，因为 config 会读取并缓存。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import uuid4

# 沙箱 / CI 下系统临时目录可能不可写，测试数据放在项目内（已 gitignore）。
# 注意：不要用 tempfile.mkdtemp —— 它在 Windows 上会设置 0700 DACL，
# 部分受限账户（CI / 沙箱）随后无法在其中创建子目录。
_TMP_ROOT = Path(__file__).resolve().parents[2] / ".testdata"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
_TMP = str(_TMP_ROOT / f"run-{os.getpid()}-{uuid4().hex[:8]}")
os.makedirs(_TMP, exist_ok=True)
os.environ["EXAM_DATA_DIR"] = _TMP
os.environ["EXAM_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["EXAM_AI_MODE"] = "mock"
os.environ["EXAM_RATE_LIMIT"] = "off"
os.environ["EXAM_SECRET_KEY"] = "unit-test-secret-key"
os.environ["EXAM_LOCAL_OCR"] = "off"
os.environ["EXAM_NOTIFY_TYPE"] = "none"
os.environ["EXAM_SKIP_DOTENV"] = "1"
os.environ["EXAM_ENABLE_DOCS"] = "false"
os.environ["EXAM_ACCESS_LOG"] = "false"

import pytest  # noqa: E402

from backend.app import config, db  # noqa: E402

from .helpers import register  # noqa: E402  (re-export，便于其他测试引用)

config.reload()
db.reset_init_cache()

_TABLES = [
    "users", "subjects", "knowledge_points", "questions", "question_kp",
    "review_cards", "review_logs", "exam_sessions", "exam_items", "settings",
    "user_settings", "audit_logs", "ai_usage", "rate_limits", "daily_usage",
    "ingest_cache", "variants_cache",
]


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)


__all__ = ["register"]


@pytest.fixture(autouse=True)
def clean_db():
    """每个用例一个干净库（同一文件，避免反复建表/迁移）。"""
    conn = db.connect()
    for table in _TABLES:
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM sqlite_sequence WHERE name IN (%s)"
                 % ",".join("?" * len(_TABLES)), _TABLES)
    # 测试默认不校验邀请码
    db.set_setting(conn, "invite_code", "")
    db.set_setting(conn, "daily_limit_default", 60)
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture()
def conn(clean_db):
    return clean_db


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from backend.app.main import app

    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc


@pytest.fixture()
def user(client):
    data, headers = register(client, "tester_user", "secret66")
    return data, headers


@pytest.fixture()
def admin(client):
    data, headers = register(client, "admin_user", "secret66")
    assert data["is_admin"] == 1
    return data, headers
