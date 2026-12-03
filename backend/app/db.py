"""SQLite 数据访问层（本地优先，多用户隔离，支持在线迁移）。

表：users / subjects / knowledge_points / questions / question_kp /
review_cards / review_logs / exam_sessions / exam_items / settings /
user_settings / audit_logs / ai_usage / rate_limits / ingest_cache /
variants_cache / schema_migrations

约定：
  - 所有业务表带 user_id，查询一律按用户过滤（数据隔离）；
  - 时间统一为本地时间字符串 ``YYYY-MM-DD HH:MM:SS``（与 SQLite
    ``datetime('now','localtime')`` 可直接字符串比较，避免 ISO 的 ``T``
    与空格混用导致排序错误）；
  - 建表只做一次（按 db 路径缓存），避免每个请求重复执行 DDL。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path

from . import config
from . import review as review_engine

# ---------------------------------------------------------------- Schema
SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  nickname TEXT,
  is_admin INTEGER DEFAULT 0,
  plan TEXT DEFAULT 'free',
  daily_limit INTEGER DEFAULT 0,
  is_active INTEGER DEFAULT 1,
  token_version INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now','localtime')),
  last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS subjects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER DEFAULT 0,
  name TEXT NOT NULL,
  parent_id INTEGER,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS knowledge_points (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uuid TEXT UNIQUE,
  user_id INTEGER DEFAULT 0,
  subject_id INTEGER,
  name TEXT NOT NULL,
  aliases TEXT DEFAULT '[]',
  review_count INTEGER DEFAULT 0,
  lapse_count INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now','localtime')),
  UNIQUE(subject_id, name)
);

CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uuid TEXT UNIQUE,
  user_id INTEGER DEFAULT 0,
  subject_id INTEGER,
  source_type TEXT DEFAULT 'text',
  title TEXT,
  qtype TEXT DEFAULT 'essay',
  stem TEXT,
  options TEXT DEFAULT '[]',
  answer TEXT,
  analysis TEXT,
  difficulty INTEGER DEFAULT 3,
  raw_markdown TEXT,
  image_path TEXT,
  ai_engine TEXT,
  status TEXT DEFAULT 'draft',
  starred INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS question_kp (
  question_id INTEGER,
  kp_id INTEGER,
  PRIMARY KEY (question_id, kp_id)
);

CREATE TABLE IF NOT EXISTS review_cards (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER DEFAULT 0,
  question_id INTEGER,
  kp_id INTEGER,
  front TEXT,
  back TEXT,
  ease REAL DEFAULT 2.5,
  interval REAL DEFAULT 0,
  repetitions INTEGER DEFAULT 0,
  due TEXT DEFAULT (datetime('now','localtime')),
  last_reviewed TEXT,
  lapses INTEGER DEFAULT 0,
  suspended INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS review_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  card_id INTEGER,
  user_id INTEGER DEFAULT 0,
  reviewed_at TEXT DEFAULT (datetime('now','localtime')),
  grade INTEGER,
  prev_due TEXT,
  next_due TEXT,
  prev_ease REAL,
  prev_interval REAL,
  prev_repetitions INTEGER,
  prev_lapses INTEGER
);

CREATE TABLE IF NOT EXISTS exam_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER DEFAULT 0,
  mode TEXT,
  scope TEXT DEFAULT '[]',
  total INTEGER DEFAULT 0,
  correct INTEGER DEFAULT 0,
  score REAL DEFAULT 0,
  duration_sec INTEGER DEFAULT 0,
  time_limit_sec INTEGER DEFAULT 0,
  status TEXT DEFAULT 'active',
  created_at TEXT DEFAULT (datetime('now','localtime')),
  submitted_at TEXT
);

CREATE TABLE IF NOT EXISTS exam_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id INTEGER,
  question_id INTEGER,
  selected TEXT,
  correct INTEGER DEFAULT 0,
  pending INTEGER DEFAULT 0,
  ai_feedback TEXT,
  time_spent INTEGER DEFAULT 0,
  UNIQUE(session_id, question_id)
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT,
  updated_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS user_settings (
  user_id INTEGER NOT NULL,
  key TEXT NOT NULL,
  value TEXT,
  PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  actor TEXT,
  action TEXT,
  detail TEXT,
  ip TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS ai_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  kind TEXT,
  engine TEXT,
  model TEXT,
  prompt_tokens INTEGER DEFAULT 0,
  completion_tokens INTEGER DEFAULT 0,
  est_cost REAL DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS rate_limits (
  key TEXT PRIMARY KEY,
  window_start INTEGER,
  count INTEGER DEFAULT 0
);

-- 每日 AI 配额计数器：原子预占，避免并发请求同时“读到没用完”而超发
CREATE TABLE IF NOT EXISTS daily_usage (
  user_id INTEGER NOT NULL,
  day TEXT NOT NULL,
  used INTEGER DEFAULT 0,
  PRIMARY KEY (user_id, day)
);

-- 录入去重缓存：同一张图/同一段文字只调一次 AI，后续命中 0 成本
CREATE TABLE IF NOT EXISTS ingest_cache (
  hash TEXT PRIMARY KEY,
  parsed TEXT NOT NULL,
  engine TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);

-- 举一反三缓存（跨用户共享：同一道题只生成一次变式，后续 0 成本）
CREATE TABLE IF NOT EXISTS variants_cache (
  hash TEXT PRIMARY KEY,
  variants TEXT NOT NULL,
  engine TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_questions_user ON questions(user_id, status);
CREATE INDEX IF NOT EXISTS idx_questions_created ON questions(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_questions_subject ON questions(user_id, subject_id);
CREATE INDEX IF NOT EXISTS idx_cards_user_due ON review_cards(user_id, due);
CREATE INDEX IF NOT EXISTS idx_cards_question ON review_cards(question_id);
CREATE INDEX IF NOT EXISTS idx_kp_user ON knowledge_points(user_id);
CREATE INDEX IF NOT EXISTS idx_qkp_kp ON question_kp(kp_id);
CREATE INDEX IF NOT EXISTS idx_logs_card ON review_logs(card_id);
CREATE INDEX IF NOT EXISTS idx_logs_user_time ON review_logs(user_id, reviewed_at);
CREATE INDEX IF NOT EXISTS idx_exam_user ON exam_sessions(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_exam_items_session ON exam_items(session_id);
CREATE INDEX IF NOT EXISTS idx_ai_usage_user_time ON ai_usage(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_logs(created_at);
"""

# 旧库迁移：需要补充的列（表, 列, DDL）
_MIGRATIONS = [
    ("subjects", "user_id", "INTEGER DEFAULT 0"),
    ("knowledge_points", "user_id", "INTEGER DEFAULT 0"),
    ("questions", "user_id", "INTEGER DEFAULT 0"),
    ("review_cards", "user_id", "INTEGER DEFAULT 0"),
    ("exam_sessions", "user_id", "INTEGER DEFAULT 0"),
    ("questions", "ai_engine", "TEXT"),
    ("questions", "starred", "INTEGER DEFAULT 0"),
    ("questions", "updated_at", "TEXT"),
    ("review_cards", "suspended", "INTEGER DEFAULT 0"),
    ("review_logs", "user_id", "INTEGER DEFAULT 0"),
    ("review_logs", "prev_ease", "REAL"),
    ("review_logs", "prev_interval", "REAL"),
    ("review_logs", "prev_repetitions", "INTEGER"),
    ("review_logs", "prev_lapses", "INTEGER"),
    ("exam_sessions", "time_limit_sec", "INTEGER DEFAULT 0"),
    ("exam_sessions", "status", "TEXT DEFAULT 'submitted'"),
    ("exam_sessions", "submitted_at", "TEXT"),
    ("exam_items", "pending", "INTEGER DEFAULT 0"),
    ("exam_items", "ai_feedback", "TEXT"),
    ("users", "nickname", "TEXT"),
    ("users", "plan", "TEXT DEFAULT 'free'"),
    ("users", "daily_limit", "INTEGER DEFAULT 0"),
    ("users", "is_active", "INTEGER DEFAULT 1"),
    ("users", "token_version", "INTEGER DEFAULT 0"),
    ("users", "last_login_at", "TEXT"),
]

_init_lock = threading.Lock()
_initialized: set[str] = set()


def now_str() -> str:
    """统一的本地时间字符串（与 SQLite localtime 格式一致）。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def connect() -> sqlite3.Connection:
    cfg = config.get_config()
    db_path = cfg["db_path"]
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")      # 并发读写（多 worker 不锁库）
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA synchronous=NORMAL")
    if db_path not in _initialized:
        with _init_lock:
            if db_path not in _initialized:
                init_db(conn)
                _initialized.add(db_path)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """建表 + 在线迁移（幂等，可反复执行）。"""
    conn.executescript(SCHEMA)
    for table, col, ddl in _MIGRATIONS:
        try:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        except sqlite3.Error:
            continue
        if col not in cols:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            except sqlite3.Error:
                pass
    # 补 user_id 的历史数据归属（迁移后默认 0，交给首个管理员）
    try:
        if conn.execute("SELECT COUNT(*) c FROM review_logs WHERE user_id=0").fetchone()["c"]:
            conn.execute(
                """UPDATE review_logs SET user_id = COALESCE(
                       (SELECT c.user_id FROM review_cards c WHERE c.id=review_logs.card_id), 0)
                   WHERE user_id=0"""
            )
    except sqlite3.Error:
        pass
    # 唯一索引（老库里可能已有重复数据，失败则跳过）
    for sql in (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_kp_user_subject_name "
        "ON knowledge_points(user_id, subject_id, name)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_subject_user_name ON subjects(user_id, name)",
    ):
        try:
            conn.execute(sql)
        except sqlite3.Error:
            pass
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        (int(config.API_VERSION) if str(config.API_VERSION).isdigit() else 0,),
    )
    conn.commit()


def cleanup_old_data(conn, audit_days: int = 180) -> dict:
    """定期清理：过期限流窗口、超期审计日志、旧配额计数。返回删除行数。"""
    removed = {"rate_limits": 0, "audit_logs": 0, "daily_usage": 0}
    try:
        cur = conn.execute(
            "DELETE FROM rate_limits WHERE window_start < ?",
            (int(datetime.now().timestamp()) - 86400,),
        )
        removed["rate_limits"] = cur.rowcount or 0
        cur = conn.execute(
            "DELETE FROM audit_logs WHERE created_at < date('now','localtime', ?)",
            (f"-{max(30, int(audit_days))} days",),
        )
        removed["audit_logs"] = cur.rowcount or 0
        cur = conn.execute(
            "DELETE FROM daily_usage WHERE day < date('now','localtime','-30 days')"
        )
        removed["daily_usage"] = cur.rowcount or 0
        conn.commit()
    except sqlite3.Error:
        pass
    return removed


def reset_init_cache() -> None:
    """测试用：切换数据库后强制重新建表。"""
    with _init_lock:
        _initialized.clear()


# ---------------------------------------------------------------- 工具
def json_dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _loads(s, default=None):
    if not s:
        return default if default is not None else []
    try:
        return json.loads(s)
    except Exception:
        return default if default is not None else []


def _now() -> str:
    return now_str()


# 兼容旧调用
def now_iso() -> str:
    return now_str()


def _row_to_question(row, kp_names: str | None = None) -> dict:
    d = dict(row)
    options = _loads(d.get("options"), [])
    d["options"] = options if isinstance(options, list) else []
    names = []
    if kp_names:
        names = [n for n in kp_names.split("\x1f") if n]
    d["knowledge_points"] = names
    return d


# ---------------------------------------------------------------- 基础读写
def get_or_create_subject(conn, name, user_id):
    name = (name or "").strip() or "未分类"
    row = conn.execute(
        "SELECT id FROM subjects WHERE user_id=? AND name=?", (user_id, name)
    ).fetchone()
    if row:
        return row["id"]
    # 并发安全：INSERT OR IGNORE + 回查，避免两个请求同时 SELECT 不到再 INSERT
    # 触发唯一索引冲突，把 500 抛给用户。
    conn.execute(
        "INSERT OR IGNORE INTO subjects (user_id, name) VALUES (?,?)", (user_id, name)
    )
    conn.commit()
    row = conn.execute(
        "SELECT id FROM subjects WHERE user_id=? AND name=?", (user_id, name)
    ).fetchone()
    if row:
        return row["id"]
    raise sqlite3.IntegrityError("创建科目失败，请重试")


def normalize_kp(name, aliases):
    n = str(name or "").strip()
    n = " ".join(n.split())
    n = n.strip("[]（）()【】\"' ")
    return (aliases or {}).get(n, n)


def get_or_create_kp(conn, subject_id, name, aliases, user_id):
    canonical = normalize_kp(name, aliases)
    if not canonical:
        return None
    row = conn.execute(
        """SELECT id FROM knowledge_points
           WHERE user_id=? AND subject_id=? AND name=?""",
        (user_id, subject_id, canonical),
    ).fetchone()
    if row:
        return row["id"]
    # 并发安全：同样用 INSERT OR IGNORE + 回查，避免唯一索引冲突
    conn.execute(
        """INSERT OR IGNORE INTO knowledge_points
           (uuid, user_id, subject_id, name, aliases) VALUES (?,?,?,?,?)""",
        (str(uuid.uuid4()), user_id, subject_id, canonical, "[]"),
    )
    conn.commit()
    row = conn.execute(
        """SELECT id FROM knowledge_points
           WHERE user_id=? AND subject_id=? AND name=?""",
        (user_id, subject_id, canonical),
    ).fetchone()
    if row:
        return row["id"]
    raise sqlite3.IntegrityError("创建知识点失败，请重试")


def save_question(conn, data: dict, user_id: int, source_type="text",
                  image_path=None, ai_engine="text", status="draft"):
    """把 AI 解析后的结构化题目落库，并建知识点关联与复习卡。"""
    cfg = config.get_config()
    aliases = cfg.get("kp_aliases", {})
    tags = data.get("tags") or []
    subject = (data.get("subject") or "").strip() or (tags[0] if tags else "") or "未分类"
    subject_id = get_or_create_subject(conn, subject, user_id)

    options = data.get("options") or []
    if not isinstance(options, list):
        options = []
    options = [str(o) for o in options if str(o).strip()]
    stem = str(data.get("stem") or data.get("markdown") or "").strip()
    title = str(data.get("title") or "").strip() or (stem[:40] if stem else "未命名题")
    qtype = str(data.get("qtype") or "essay").strip().lower()
    if qtype not in ("choice", "fill", "essay"):
        qtype = "essay"
    try:
        difficulty = int(data.get("difficulty") or 3)
    except (TypeError, ValueError):
        difficulty = 3
    difficulty = max(1, min(5, difficulty))

    cur = conn.execute(
        """INSERT INTO questions
           (uuid, user_id, subject_id, source_type, title, qtype, stem, options, answer,
            analysis, difficulty, raw_markdown, image_path, ai_engine, status, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            str(uuid.uuid4()), user_id, subject_id, source_type, title, qtype, stem,
            json_dump(options), str(data.get("answer") or ""),
            str(data.get("analysis") or ""), difficulty,
            str(data.get("markdown") or stem), image_path, ai_engine, status, _now(),
        ),
    )
    qid = cur.lastrowid

    kp_ids = []
    for kp in data.get("knowledge_points") or []:
        kp_id = get_or_create_kp(conn, subject_id, kp, aliases, user_id)
        if kp_id and kp_id not in kp_ids:
            kp_ids.append(kp_id)
            conn.execute(
                "INSERT OR IGNORE INTO question_kp (question_id, kp_id) VALUES (?,?)",
                (qid, kp_id),
            )

    cards = data.get("sr_cards") or []
    if (not cards) and str(data.get("answer") or "").strip() and stem:
        cards = [{"q": stem, "a": data.get("answer")}]
    first_kp = kp_ids[0] if kp_ids else None
    for c in cards:
        if isinstance(c, str):
            c = {"q": c, "a": ""}
        if not isinstance(c, dict):
            continue
        q = str(c.get("q") or "").strip()
        a = str(c.get("a") or "").strip()
        if not q:
            continue
        conn.execute(
            """INSERT INTO review_cards (user_id, question_id, kp_id, front, back, due)
               VALUES (?,?,?,?,?,?)""",
            (user_id, qid, first_kp, q, a, _now()),
        )
    conn.commit()
    return qid


# ---------------------------------------------------------------- 录入去重缓存
def get_cached_parse(conn, content_hash: str):
    row = conn.execute(
        "SELECT parsed FROM ingest_cache WHERE hash=?", (content_hash,)
    ).fetchone()
    return _loads(row["parsed"], None) if row else None


def save_cache(conn, content_hash: str, parsed, engine: str):
    conn.execute(
        "INSERT OR REPLACE INTO ingest_cache (hash, parsed, engine) VALUES (?,?,?)",
        (content_hash, json_dump(parsed), engine),
    )
    conn.commit()


# ---------------------------------------------------------------- 举一反三缓存
def get_variants_cache(conn, content_hash: str):
    row = conn.execute(
        "SELECT variants FROM variants_cache WHERE hash=?", (content_hash,)
    ).fetchone()
    return _loads(row["variants"], None) if row else None


def save_variants_cache(conn, content_hash: str, variants: list, engine: str):
    conn.execute(
        "INSERT OR REPLACE INTO variants_cache (hash, variants, engine) VALUES (?,?,?)",
        (content_hash, json_dump(variants), engine),
    )
    conn.commit()


# ---------------------------------------------------------------- 复习
def grade_card(conn, card_id, grade, user_id):
    """打分并排下次复习时间。返回 next_due；卡片不属于该用户返回 None。"""
    row = conn.execute(
        """SELECT c.* FROM review_cards c
           JOIN questions q ON q.id = c.question_id
           WHERE c.id=? AND q.user_id=? AND q.status!='deleted'""",
        (card_id, user_id),
    ).fetchone()
    if not row:
        return None
    ease, interval, reps, lapses, due = review_engine.schedule(
        grade, row["ease"], row["interval"], row["repetitions"], row["lapses"]
    )
    now = _now()
    conn.execute(
        """UPDATE review_cards
           SET ease=?, interval=?, repetitions=?, lapses=?, due=?, last_reviewed=?
           WHERE id=?""",
        (ease, interval, reps, lapses, due, now, card_id),
    )
    conn.execute(
        """INSERT INTO review_logs
           (card_id, user_id, reviewed_at, grade, prev_due, next_due,
            prev_ease, prev_interval, prev_repetitions, prev_lapses)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (card_id, user_id, now, int(grade), row["due"], due,
         row["ease"], row["interval"], row["repetitions"], row["lapses"]),
    )
    kp_id = row["kp_id"]
    if kp_id:
        col = "review_count" if grade >= 3 else "lapse_count"
        conn.execute(
            f"UPDATE knowledge_points SET {col} = {col} + 1 WHERE id=? AND user_id=?",
            (kp_id, user_id),
        )
    conn.commit()
    return due


def undo_grade(conn, user_id, card_id=None, within_sec: int = 900):
    """撤销最近一次复习打分（默认 15 分钟内）。返回卡片信息或 None。"""
    sql = """SELECT l.* FROM review_logs l
             JOIN review_cards c ON c.id = l.card_id
             JOIN questions q ON q.id = c.question_id AND q.user_id = ?
             WHERE l.reviewed_at >= datetime('now','localtime', ?)"""
    args = [user_id, f"-{int(within_sec)} seconds"]
    if card_id:
        sql += " AND l.card_id=?"
        args.append(card_id)
    sql += " ORDER BY l.id DESC LIMIT 1"
    log = conn.execute(sql, args).fetchone()
    if not log:
        return None
    card = conn.execute("SELECT * FROM review_cards WHERE id=?", (log["card_id"],)).fetchone()
    if not card:
        return None
    conn.execute(
        """UPDATE review_cards SET ease=?, interval=?, repetitions=?, lapses=?, due=?
           WHERE id=?""",
        (
            log["prev_ease"] if log["prev_ease"] is not None else 2.5,
            log["prev_interval"] if log["prev_interval"] is not None else 0,
            log["prev_repetitions"] if log["prev_repetitions"] is not None else 0,
            log["prev_lapses"] if log["prev_lapses"] is not None else 0,
            log["prev_due"],
            log["card_id"],
        ),
    )
    conn.execute("DELETE FROM review_logs WHERE id=?", (log["id"],))
    if card["kp_id"]:
        if (log["grade"] or 0) >= 3:
            conn.execute(
                """UPDATE knowledge_points SET review_count=MAX(0, review_count-1)
                   WHERE id=? AND user_id=?""",
                (card["kp_id"], user_id),
            )
        else:
            conn.execute(
                """UPDATE knowledge_points SET lapse_count=MAX(0, lapse_count-1)
                   WHERE id=? AND user_id=?""",
                (card["kp_id"], user_id),
            )
    conn.commit()
    return {
        "card_id": log["card_id"],
        "front": card["front"],
        "back": card["back"],
        "due": log["prev_due"],
    }


def due_cards(conn, user_id, limit=50):
    now = _now()
    rows = conn.execute(
        """SELECT c.id, c.front, c.back, c.due, c.ease, c.interval AS intv,
                  c.repetitions, c.lapses, q.id qid, q.stem, q.options, q.qtype,
                  q.image_path, s.name as subject
           FROM review_cards c
           JOIN questions q ON q.id = c.question_id AND q.user_id = ?
           LEFT JOIN subjects s ON s.id = q.subject_id
           WHERE c.due <= ? AND c.suspended=0 AND q.status!='deleted'
           ORDER BY c.due ASC LIMIT ?""",
        (user_id, now, limit),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["options"] = _loads(d.get("options"), [])
        out.append(d)
    return out


def forecast(conn, user_id, days=14):
    """未来 N 天到期卡片数（含逾期计入第 0 天）。"""
    today = datetime.now().date()
    rows = conn.execute(
        """SELECT date(c.due) d, COUNT(*) c FROM review_cards c
           JOIN questions q ON q.id=c.question_id AND q.status!='deleted'
           WHERE c.user_id=? AND c.suspended=0 AND c.due < date('now','localtime', ?)
           GROUP BY date(c.due)""",
        (user_id, f"+{int(days)} days"),
    ).fetchall()
    buckets = {}
    for r in rows:
        buckets[r["d"]] = buckets.get(r["d"], 0) + r["c"]
    out = []
    overdue = 0
    today_s = today.isoformat()
    for d, c in buckets.items():
        if not d:
            continue
        if d < today_s:
            overdue += c
        else:
            out.append({"date": d, "count": c})
    out.sort(key=lambda x: x["date"])
    return {"overdue": overdue, "days": out[:days]}


def review_stats(conn, user_id, days=30):
    """复习统计：今日 / 7 天正确率 / 连续打卡 / 热力图。"""
    today = today_str()
    today_reviews = conn.execute(
        """SELECT COUNT(*) c FROM review_logs l
           JOIN review_cards c2 ON c2.id=l.card_id
           JOIN questions q ON q.id=c2.question_id
           WHERE q.user_id=? AND date(l.reviewed_at)=?""",
        (user_id, today),
    ).fetchone()["c"]
    row7 = conn.execute(
        """SELECT COUNT(*) c, COALESCE(SUM(CASE WHEN l.grade>=3 THEN 1 ELSE 0 END),0) ok
           FROM review_logs l JOIN review_cards c2 ON c2.id=l.card_id
           JOIN questions q ON q.id=c2.question_id
           WHERE q.user_id=? AND l.reviewed_at >= datetime('now','localtime','-7 days')""",
        (user_id,),
    ).fetchone()
    acc7 = round(row7["ok"] / row7["c"] * 100, 1) if row7["c"] else 0.0

    days_rows = conn.execute(
        """SELECT date(l.reviewed_at) d, COUNT(*) c FROM review_logs l
           JOIN review_cards c2 ON c2.id=l.card_id
           JOIN questions q ON q.id=c2.question_id
           WHERE q.user_id=? AND l.reviewed_at >= date('now','localtime', ?)
           GROUP BY d""",
        (user_id, f"-{max(1, int(days) - 1)} days"),
    ).fetchall()
    today_set = {r["d"] for r in days_rows}
    streak = 0
    from datetime import date, timedelta

    cursor = date.today()
    if cursor.isoformat() not in today_set:
        cursor -= timedelta(days=1)
    while cursor.isoformat() in today_set:
        streak += 1
        cursor -= timedelta(days=1)

    return {
        "today_reviews": today_reviews,
        "accuracy_7d": acc7,
        "reviews_7d": row7["c"],
        "streak_days": streak,
        "activity": [{"date": r["d"], "count": r["c"]} for r in days_rows],
    }


# ---------------------------------------------------------------- 题目查询
_KP_NAMES_SQL = """(SELECT GROUP_CONCAT(k.name, char(31))
       FROM question_kp qk JOIN knowledge_points k ON k.id=qk.kp_id
       WHERE qk.question_id=q.id)"""


def _question_filters(user_id, subject=None, status=None, kp_id=None,
                      q=None, starred=None):
    where = ["q.user_id=?", "q.status!='deleted'"]
    args: list = [user_id]
    if kp_id:
        where.append("q.id IN (SELECT question_id FROM question_kp WHERE kp_id=?)")
        args.append(int(kp_id))
    if subject:
        where.append("s.name=?")
        args.append(subject)
    if status:
        where.append("q.status=?")
        args.append(status)
    if starred:
        where.append("q.starred=1")
    if q:
        like = f"%{q.strip()}%"
        where.append(
            "(q.stem LIKE ? OR q.title LIKE ? OR q.answer LIKE ? OR q.analysis LIKE ?)"
        )
        args.extend([like, like, like, like])
    return " AND ".join(where), args


def list_questions(conn, user_id, subject=None, status=None, limit=50, kp_id=None,
                   q=None, starred=None, offset=0, order="created_at"):
    where, args = _question_filters(user_id, subject, status, kp_id, q, starred)
    order_sql = "q.starred DESC, q.created_at DESC" if order != "difficulty" else \
        "q.difficulty DESC, q.created_at DESC"
    sql = f"""SELECT q.id, q.uuid, q.qtype, q.stem, q.options, q.difficulty, q.status,
                     q.starred, q.image_path, q.created_at,
                     s.name as subject, {_KP_NAMES_SQL} kp_names
              FROM questions q
              LEFT JOIN subjects s ON s.id = q.subject_id
              WHERE {where} ORDER BY {order_sql} LIMIT ? OFFSET ?"""
    rows = conn.execute(sql, args + [max(1, min(int(limit), 200)), max(0, int(offset))]).fetchall()
    return [_row_to_question(r, r["kp_names"]) for r in rows]


def count_questions(conn, user_id, subject=None, status=None, kp_id=None,
                    q=None, starred=None):
    where, args = _question_filters(user_id, subject, status, kp_id, q, starred)
    sql = f"""SELECT COUNT(*) c FROM questions q
              LEFT JOIN subjects s ON s.id=q.subject_id WHERE {where}"""
    return conn.execute(sql, args).fetchone()["c"]


def get_question(conn, qid, user_id=None):
    sql = f"""SELECT q.*, s.name as subject, {_KP_NAMES_SQL} kp_names
              FROM questions q LEFT JOIN subjects s ON s.id = q.subject_id
              WHERE q.id=?"""
    args = [int(qid)]
    if user_id is not None:
        sql += " AND q.user_id=?"
        args.append(user_id)
    r = conn.execute(sql, args).fetchone()
    if not r:
        return None
    d = _row_to_question(r, r["kp_names"])
    d.pop("kp_names", None)
    try:
        d["sr_cards"] = [
            {"id": c["id"], "q": c["front"], "a": c["back"]}
            for c in conn.execute(
                "SELECT id, front, back FROM review_cards WHERE question_id=? AND user_id=? ORDER BY id",
                (qid, r["user_id"]),
            ).fetchall()
        ]
    except sqlite3.Error:
        d["sr_cards"] = []
    return d


def card_preview(conn, qid, user_id):
    """题目的复习卡状态（详情页展示「已排程 / 下次到期」）。"""
    rows = conn.execute(
        """SELECT id, front, back, due, interval AS intv, repetitions, lapses, suspended
           FROM review_cards WHERE question_id=? AND user_id=? ORDER BY id""",
        (qid, user_id),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "front": r["front"],
            "back": r["back"],
            "due": r["due"],
            "interval": r["intv"],
            "repetitions": r["repetitions"],
            "lapses": r["lapses"],
            "suspended": r["suspended"],
        }
        for r in rows
    ]


def kp_exists(conn, user_id, kp_id) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM knowledge_points WHERE id=? AND user_id=?", (kp_id, user_id)
    ).fetchone())


def set_question_fields(conn, qid, user_id, fields: dict) -> bool:
    allowed = ("stem", "answer", "analysis", "difficulty", "status", "title", "starred", "qtype")
    sets, args = [], []
    for k in allowed:
        if k in fields and fields[k] is not None:
            sets.append(f"{k}=?")
            args.append(fields[k])
    if not sets:
        return True
    sets.append("updated_at=?")
    args.append(_now())
    cur = conn.execute(
        f"UPDATE questions SET {', '.join(sets)} WHERE id=? AND user_id=?",
        args + [qid, user_id],
    )
    conn.commit()
    return cur.rowcount > 0


def set_question_kps(conn, qid, user_id, subject_id, names):
    """整体替换题目的知识点（自动建/复用知识点）。"""
    conn.execute(
        """DELETE FROM question_kp WHERE question_id=?
           AND question_id IN (SELECT id FROM questions WHERE user_id=?)""",
        (qid, user_id),
    )
    aliases = config.get_config().get("kp_aliases", {})
    seen = []
    for name in names or []:
        kp_id = get_or_create_kp(conn, subject_id, name, aliases, user_id)
        if kp_id and kp_id not in seen:
            seen.append(kp_id)
            conn.execute(
                "INSERT OR IGNORE INTO question_kp (question_id, kp_id) VALUES (?,?)",
                (qid, kp_id),
            )
    conn.commit()
    return seen


def delete_question(conn, qid, user_id, hard=False) -> bool:
    """删除题目；默认软删除并清理关联复习卡（避免到期队列残留）。"""
    row = conn.execute(
        "SELECT id FROM questions WHERE id=? AND user_id=?", (qid, user_id)
    ).fetchone()
    if not row:
        return False
    card_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM review_cards WHERE question_id=?", (qid,)
    ).fetchall()]
    if card_ids:
        ph = ",".join("?" * len(card_ids))
        conn.execute(f"DELETE FROM review_logs WHERE card_id IN ({ph})", card_ids)
        conn.execute(f"DELETE FROM review_cards WHERE id IN ({ph})", card_ids)
    if hard:
        conn.execute("DELETE FROM question_kp WHERE question_id=?", (qid,))
        conn.execute("DELETE FROM exam_items WHERE question_id=?", (qid,))
        conn.execute("DELETE FROM questions WHERE id=?", (qid,))
    else:
        conn.execute(
            "UPDATE questions SET status='deleted', updated_at=? WHERE id=?", (_now(), qid)
        )
    conn.commit()
    return True


def bulk_questions(conn, user_id, ids, action):
    """批量操作：confirm / star / unstar / delete。"""
    ids = [int(i) for i in ids][:200]
    if not ids:
        return 0
    ph = ",".join("?" * len(ids))
    if action in ("delete",):
        cnt = 0
        for qid in ids:
            cnt += 1 if delete_question(conn, qid, user_id) else 0
        return cnt
    if action == "confirm":
        cur = conn.execute(
            f"""UPDATE questions SET status='confirmed', updated_at=?
                WHERE user_id=? AND id IN ({ph}) AND status='draft'""",
            [_now(), user_id] + ids,
        )
    elif action in ("star", "unstar"):
        cur = conn.execute(
            f"UPDATE questions SET starred=? WHERE user_id=? AND id IN ({ph})",
            [1 if action == "star" else 0, user_id] + ids,
        )
    else:
        return 0
    conn.commit()
    return cur.rowcount


def user_question_count_today(conn, user_id):
    """今日 AI 录入题数（人工草稿 / 变式 / 缓存复用不计入配额成本）。"""
    return conn.execute(
        """SELECT COUNT(*) c FROM questions
           WHERE user_id=? AND created_at>=?
             AND COALESCE(ai_engine,'') IN ('', 'vision', 'local_ocr', 'text', 'mock')""",
        (user_id, today_str()),
    ).fetchone()["c"]


def get_quota_used(conn, user_id) -> int:
    """今日已用配额：计数器与真实题量取较大值（兼容升级前的历史数据）。"""
    row = conn.execute(
        "SELECT used FROM daily_usage WHERE user_id=? AND day=?", (user_id, today_str())
    ).fetchone()
    counter = int(row["used"]) if row else 0
    return max(counter, user_question_count_today(conn, user_id))


def reserve_quota(conn, user_id: int, limit: int, amount: int = 1) -> tuple[bool, int]:
    """原子预占配额。返回 (是否成功, 预占后的已用数)。

    并发请求下不会出现“都读到 limit-1 然后全部放行”的超发问题：
    使用 BEGIN IMMEDIATE 将“读计数 + 写计数”串行化。
    """
    limit = int(limit)
    amount = max(1, int(amount))
    if limit >= 100000:  # 管理员 / 不限额度
        return True, 0
    day = today_str()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT used FROM daily_usage WHERE user_id=? AND day=?", (user_id, day)
        ).fetchone()
        used = int(row["used"]) if row else user_question_count_today(conn, user_id)
        if used + amount > limit:
            conn.rollback()
            return False, used
        conn.execute(
            """INSERT INTO daily_usage (user_id, day, used) VALUES (?,?,?)
               ON CONFLICT(user_id, day) DO UPDATE SET used=excluded.used""",
            (user_id, day, used + amount),
        )
        conn.commit()
        return True, used + amount
    except sqlite3.OperationalError:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return False, limit


def adjust_quota(conn, user_id: int, delta: int, day: str | None = None) -> int:
    """调整今日配额计数（用于多题图片补记、缓存/人工草稿返还）。"""
    day = day or today_str()
    delta = int(delta)
    try:
        conn.execute(
            """INSERT INTO daily_usage (user_id, day, used) VALUES (?,?,?)
               ON CONFLICT(user_id, day) DO UPDATE SET used=MAX(0, used + ?)""",
            (user_id, day, max(0, delta), delta),
        )
        conn.commit()
    except sqlite3.Error:
        pass
    row = conn.execute(
        "SELECT used FROM daily_usage WHERE user_id=? AND day=?", (user_id, day)
    ).fetchone()
    return int(row["used"]) if row else 0


def release_quota(conn, user_id: int, amount: int = 1) -> int:
    return adjust_quota(conn, user_id, -max(1, int(amount)))


def stats(conn, user_id):
    q = conn.execute(
        "SELECT COUNT(*) c FROM questions WHERE user_id=? AND status!='deleted'", (user_id,)
    ).fetchone()["c"]
    drafts = conn.execute(
        "SELECT COUNT(*) c FROM questions WHERE user_id=? AND status='draft'", (user_id,)
    ).fetchone()["c"]
    kp = conn.execute(
        "SELECT COUNT(*) c FROM knowledge_points WHERE user_id=?", (user_id,)
    ).fetchone()["c"]
    cards = conn.execute(
        """SELECT COUNT(*) c FROM review_cards c
           JOIN questions q ON q.id=c.question_id AND q.status!='deleted'
           WHERE c.user_id=?""",
        (user_id,),
    ).fetchone()["c"]
    due = conn.execute(
        """SELECT COUNT(*) c FROM review_cards c
           JOIN questions q ON q.id=c.question_id AND q.status!='deleted'
           WHERE c.user_id=? AND c.due<=? AND c.suspended=0""",
        (user_id, _now()),
    ).fetchone()["c"]
    rs = review_stats(conn, user_id, days=90)
    return {
        "questions": q,
        "drafts": drafts,
        "confirmed": q - drafts,
        "knowledge_points": kp,
        "cards": cards,
        "due": due,
        "streak_days": rs["streak_days"],
        "today_reviews": rs["today_reviews"],
        "accuracy_7d": rs["accuracy_7d"],
    }


# ---------------------------------------------------------------- 知识点维护
def list_kps(conn, user_id):
    return [
        dict(r) for r in conn.execute(
            """SELECT k.id, k.name, k.aliases, k.review_count, k.lapse_count,
                      k.subject_id, COALESCE(s.name,'未分类') subject,
                      (SELECT COUNT(*) FROM question_kp qk
                       JOIN questions q ON q.id=qk.question_id
                       WHERE qk.kp_id=k.id AND q.status!='deleted'
                         AND q.user_id=k.user_id) qcount
               FROM knowledge_points k LEFT JOIN subjects s ON s.id=k.subject_id
               WHERE k.user_id=? ORDER BY s.name, k.name""",
            (user_id,),
        ).fetchall()
    ]


def rename_kp(conn, user_id, kp_id, new_name):
    new_name = normalize_kp(new_name, {})
    if not new_name:
        raise ValueError("知识点名称不能为空")
    row = conn.execute(
        "SELECT subject_id FROM knowledge_points WHERE id=? AND user_id=?", (kp_id, user_id)
    ).fetchone()
    if not row:
        return False
    dup = conn.execute(
        """SELECT id FROM knowledge_points
           WHERE user_id=? AND subject_id=? AND name=? AND id!=?""",
        (user_id, row["subject_id"], new_name, kp_id),
    ).fetchone()
    if dup:
        raise ValueError("同名知识点已存在，可选择合并")
    conn.execute(
        "UPDATE knowledge_points SET name=? WHERE id=? AND user_id=?",
        (new_name, kp_id, user_id),
    )
    conn.commit()
    return True


def merge_kps(conn, user_id, source_ids, target_id):
    """把多个知识点合并到目标知识点（迁移题目关联后删除源）。

    安全约束：只允许操作**当前用户自己的**知识点，避免通过猜测 kp_id
    把其他用户的题目关联迁移过来或删除别人的关联（IDOR）。
    """
    target_id = int(target_id)
    own = conn.execute(
        "SELECT id FROM knowledge_points WHERE id=? AND user_id=?", (target_id, user_id)
    ).fetchone()
    if not own:
        return 0

    safe_sources = []
    for raw in source_ids:
        try:
            sid = int(raw)
        except (TypeError, ValueError):
            continue
        if sid == target_id:
            continue
        owned = conn.execute(
            "SELECT 1 FROM knowledge_points WHERE id=? AND user_id=?", (sid, user_id)
        ).fetchone()
        if owned and sid not in safe_sources:
            safe_sources.append(sid)
    if not safe_sources:
        return 0

    moved = 0
    for sid in safe_sources:
        rows = conn.execute(
            """SELECT qk.question_id FROM question_kp qk
               JOIN questions q ON q.id=qk.question_id
               WHERE qk.kp_id=? AND q.user_id=?""",
            (sid, user_id),
        ).fetchall()
        for r in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO question_kp (question_id, kp_id) VALUES (?,?)",
                (r["question_id"], target_id),
            )
            moved += cur.rowcount
        # 只删除当前用户题目的关联，绝不触碰他人数据
        conn.execute(
            """DELETE FROM question_kp WHERE kp_id=? AND question_id IN
               (SELECT id FROM questions WHERE user_id=?)""",
            (sid, user_id),
        )
        # 复习卡与日志迁移到目标知识点
        conn.execute(
            "UPDATE review_cards SET kp_id=? WHERE kp_id=? AND user_id=?",
            (target_id, sid, user_id),
        )
        conn.execute(
            "DELETE FROM knowledge_points WHERE id=? AND user_id=?", (sid, user_id)
        )
    conn.commit()
    return moved


def delete_kp(conn, user_id, kp_id):
    row = conn.execute(
        "SELECT id FROM knowledge_points WHERE id=? AND user_id=?", (kp_id, user_id)
    ).fetchone()
    if not row:
        return False
    conn.execute("DELETE FROM question_kp WHERE kp_id=?", (kp_id,))
    conn.execute(
        "UPDATE review_cards SET kp_id=NULL WHERE kp_id=? AND user_id=?", (kp_id, user_id)
    )
    conn.execute("DELETE FROM knowledge_points WHERE id=? AND user_id=?", (kp_id, user_id))
    conn.commit()
    return True


# ---------------------------------------------------------------- 考试
def create_exam_session(conn, user_id, mode, kp_ids, question_ids, time_limit_sec):
    cur = conn.execute(
        """INSERT INTO exam_sessions
           (user_id, mode, scope, total, time_limit_sec, status)
           VALUES (?,?,?,?,?, 'active')""",
        (user_id, mode, json_dump(kp_ids or []), len(question_ids), int(time_limit_sec or 0)),
    )
    sid = cur.lastrowid
    for qid in question_ids:
        conn.execute(
            "INSERT OR IGNORE INTO exam_items (session_id, question_id) VALUES (?,?)",
            (sid, qid),
        )
    conn.commit()
    return sid


def get_exam_session(conn, sid, user_id=None):
    sql = "SELECT * FROM exam_sessions WHERE id=?"
    args = [int(sid)]
    if user_id is not None:
        sql += " AND user_id=?"
        args.append(user_id)
    r = conn.execute(sql, args).fetchone()
    if not r:
        return None
    d = dict(r)
    d["scope"] = _loads(d.get("scope"), [])
    return d


def get_exam_items(conn, sid):
    rows = conn.execute(
        "SELECT * FROM exam_items WHERE session_id=? ORDER BY id", (sid,)
    ).fetchall()
    return [dict(r) for r in rows]


def exam_history(conn, user_id, limit=20):
    rows = conn.execute(
        """SELECT id, mode, total, correct, score, duration_sec, status, created_at,
                  submitted_at
           FROM exam_sessions WHERE user_id=? AND status!='active'
           ORDER BY id DESC LIMIT ?""",
        (user_id, int(limit)),
    ).fetchall()
    return [dict(r) for r in rows]


def latest_active_exam(conn, user_id):
    row = conn.execute(
        """SELECT * FROM exam_sessions WHERE user_id=? AND status='active'
           ORDER BY id DESC LIMIT 1""",
        (user_id,),
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["scope"] = _loads(d.get("scope"), [])
    return d


def set_exam_item(conn, item_id, selected, correct, pending=0, ai_feedback=None):
    conn.execute(
        """UPDATE exam_items SET selected=?, correct=?, pending=?, ai_feedback=?
           WHERE id=?""",
        (
            selected,
            1 if correct else 0,
            1 if pending else 0,
            json_dump(ai_feedback) if ai_feedback else None,
            item_id,
        ),
    )
    conn.commit()


def finish_exam_session(conn, session_id, correct, score, duration_sec, status="submitted"):
    conn.execute(
        """UPDATE exam_sessions
           SET correct=?, score=?, duration_sec=?, status=?,
               submitted_at=datetime('now','localtime')
           WHERE id=?""",
        (int(correct), float(score), int(duration_sec or 0), status, session_id),
    )
    conn.commit()


def update_exam_score(conn, session_id, correct, score):
    conn.execute(
        "UPDATE exam_sessions SET correct=?, score=? WHERE id=?",
        (int(correct), float(score), session_id),
    )
    conn.commit()


# ---------------------------------------------------------------- 设置
def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    raw = row["value"]
    try:
        return json.loads(raw)
    except Exception:
        return raw


def set_setting(conn, key, value, commit=True):
    conn.execute(
        """INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                          updated_at=excluded.updated_at""",
        (key, json_dump(value), _now()),
    )
    if commit:
        conn.commit()


def all_settings(conn):
    out = {}
    for r in conn.execute("SELECT key, value FROM settings").fetchall():
        try:
            out[r["key"]] = json.loads(r["value"])
        except Exception:
            out[r["key"]] = r["value"]
    return out


def get_user_settings(conn, user_id):
    out = {}
    for r in conn.execute(
        "SELECT key, value FROM user_settings WHERE user_id=?", (user_id,)
    ).fetchall():
        try:
            out[r["key"]] = json.loads(r["value"])
        except Exception:
            out[r["key"]] = r["value"]
    return out


def set_user_settings(conn, user_id, values: dict):
    for k, v in values.items():
        conn.execute(
            """INSERT INTO user_settings (user_id, key, value) VALUES (?,?,?)
               ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value""",
            (user_id, str(k), json_dump(v)),
        )
    conn.commit()


# ---------------------------------------------------------------- 审计 / 用量
def audit(conn, user_id, action, detail="", actor=None, ip=None):
    try:
        conn.execute(
            "INSERT INTO audit_logs (user_id, actor, action, detail, ip) VALUES (?,?,?,?,?)",
            (user_id, actor, action, str(detail)[:2000], ip),
        )
        conn.commit()
    except sqlite3.Error:
        pass


def list_audit(conn, limit=100, offset=0):
    rows = conn.execute(
        """SELECT a.*, u.username FROM audit_logs a
           LEFT JOIN users u ON u.id=a.user_id
           ORDER BY a.id DESC LIMIT ? OFFSET ?""",
        (int(limit), int(offset)),
    ).fetchall()
    return [dict(r) for r in rows]


def add_ai_usage(conn, user_id, kind, engine, model, prompt_tokens=0,
                 completion_tokens=0, est_cost=0.0):
    try:
        conn.execute(
            """INSERT INTO ai_usage
               (user_id, kind, engine, model, prompt_tokens, completion_tokens, est_cost)
               VALUES (?,?,?,?,?,?,?)""",
            (user_id, kind, engine, model, int(prompt_tokens or 0),
             int(completion_tokens or 0), float(est_cost or 0)),
        )
        conn.commit()
    except sqlite3.Error:
        pass


def usage_summary(conn, user_id=None, days=14):
    where = "created_at >= date('now','localtime', ?)"
    args: list = [f"-{int(days)} days"]
    if user_id:
        where += " AND user_id=?"
        args.append(user_id)
    rows = conn.execute(
        f"""SELECT date(created_at) d, COUNT(*) calls,
                   COALESCE(SUM(prompt_tokens),0) pt,
                   COALESCE(SUM(completion_tokens),0) ct,
                   COALESCE(SUM(est_cost),0) cost
            FROM ai_usage WHERE {where} GROUP BY d ORDER BY d""",
        args,
    ).fetchall()
    total = conn.execute(
        f"""SELECT COUNT(*) calls, COALESCE(SUM(est_cost),0) cost,
                   COALESCE(SUM(prompt_tokens+completion_tokens),0) tokens
            FROM ai_usage WHERE {where}""",
        args,
    ).fetchone()
    return {
        "days": [dict(r) for r in rows],
        "total_calls": total["calls"],
        "total_cost": round(total["cost"], 4),
        "total_tokens": total["tokens"],
    }


# ---------------------------------------------------------------- 用户
def get_user_row(conn, user_id):
    r = conn.execute(
        """SELECT id, username, nickname, is_admin, plan, daily_limit, is_active,
                  token_version, created_at, last_login_at
           FROM users WHERE id=?""",
        (user_id,),
    ).fetchone()
    return dict(r) if r else None


def update_user(conn, user_id, **fields):
    allowed = ("nickname", "is_admin", "plan", "daily_limit", "is_active", "last_login_at")
    sets, args = [], []
    for k, v in fields.items():
        if k in allowed and v is not None:
            sets.append(f"{k}=?")
            args.append(v)
    if not sets:
        return False
    conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", args + [user_id])
    conn.commit()
    return True


def bump_token_version(conn, user_id):
    conn.execute(
        "UPDATE users SET token_version = COALESCE(token_version,0) + 1 WHERE id=?",
        (user_id,),
    )
    conn.commit()


def count_users(conn):
    return conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]


def list_users(conn, q=None, limit=50, offset=0):
    where, args = "", []
    if q:
        where = "WHERE username LIKE ? OR COALESCE(nickname,'') LIKE ?"
        args = [f"%{q}%", f"%{q}%"]
    rows = conn.execute(
        f"""SELECT u.id, u.username, u.nickname, u.is_admin, u.plan, u.daily_limit,
                   u.is_active, u.created_at, u.last_login_at,
                   (SELECT COUNT(*) FROM questions q2
                    WHERE q2.user_id=u.id AND q2.status!='deleted') questions,
                   (SELECT COUNT(*) FROM questions q3
                    WHERE q3.user_id=u.id AND q3.created_at>=?) questions_today
            FROM users u {where} ORDER BY u.id LIMIT ? OFFSET ?""",
        [today_str()] + args + [int(limit), int(offset)],
    ).fetchall()
    total = conn.execute(f"SELECT COUNT(*) c FROM users u {where}", args).fetchone()["c"]
    return [dict(r) for r in rows], total


def delete_user_data(conn, user_id):
    """彻底删除一个用户的全部数据（合规：注销即删除）。"""
    card_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM review_cards WHERE user_id=?", (user_id,)
    ).fetchall()]
    if card_ids:
        ph = ",".join("?" * len(card_ids))
        conn.execute(f"DELETE FROM review_logs WHERE card_id IN ({ph})", card_ids)
    conn.execute("DELETE FROM review_logs WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM review_cards WHERE user_id=?", (user_id,))
    qids = [r["id"] for r in conn.execute(
        "SELECT id FROM questions WHERE user_id=?", (user_id,)
    ).fetchall()]
    if qids:
        ph = ",".join("?" * len(qids))
        conn.execute(f"DELETE FROM question_kp WHERE question_id IN ({ph})", qids)
        conn.execute(f"DELETE FROM exam_items WHERE question_id IN ({ph})", qids)
    conn.execute("DELETE FROM questions WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM exam_sessions WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM knowledge_points WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM subjects WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM user_settings WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM ai_usage WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM audit_logs WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    conn.commit()


# ---------------------------------------------------------------- 导出
def export_user(conn, user_id):
    user = get_user_row(conn, user_id) or {}
    subjects = [dict(r) for r in conn.execute(
        "SELECT id, name, created_at FROM subjects WHERE user_id=?", (user_id,)
    ).fetchall()]
    kps = [dict(r) for r in conn.execute(
        """SELECT k.id, k.name, k.aliases, k.review_count, k.lapse_count,
                  COALESCE(s.name,'未分类') subject
           FROM knowledge_points k LEFT JOIN subjects s ON s.id=k.subject_id
           WHERE k.user_id=?""", (user_id,)
    ).fetchall()]
    questions = []
    for r in conn.execute(
        """SELECT q.*, s.name as subject FROM questions q
           LEFT JOIN subjects s ON s.id=q.subject_id
           WHERE q.user_id=? ORDER BY q.id""", (user_id,)
    ).fetchall():
        q = _row_to_question(r, None)
        q["options"] = _loads(r["options"], [])
        q["knowledge_points"] = [
            x["name"] for x in conn.execute(
                """SELECT k.name FROM question_kp qk
                   JOIN knowledge_points k ON k.id=qk.kp_id
                   WHERE qk.question_id=? AND k.user_id=?""",
                (r["id"], user_id),
            ).fetchall()
        ]
        questions.append(q)
    cards = [dict(r) for r in conn.execute(
        "SELECT * FROM review_cards WHERE user_id=? ORDER BY id", (user_id,)
    ).fetchall()]
    logs = [dict(r) for r in conn.execute(
        """SELECT l.* FROM review_logs l JOIN review_cards c ON c.id=l.card_id
           WHERE c.user_id=? ORDER BY l.id""", (user_id,)
    ).fetchall()]
    sessions = [dict(r) for r in conn.execute(
        "SELECT * FROM exam_sessions WHERE user_id=? ORDER BY id", (user_id,)
    ).fetchall()]
    for s in sessions:
        s["scope"] = _loads(s.get("scope"), [])
        s["items"] = [dict(r) for r in conn.execute(
            "SELECT * FROM exam_items WHERE session_id=? ORDER BY id", (s["id"],)
        ).fetchall()]
    return {
        "app_version": config.APP_VERSION,
        "exported_at": now_str(),
        "user": user,
        "subjects": subjects,
        "knowledge_points": kps,
        "questions": questions,
        "review_cards": cards,
        "review_logs": logs,
        "exam_sessions": sessions,
        "settings": get_user_settings(conn, user_id),
    }
