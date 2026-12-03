"""数据库限流器（多 worker / 多实例安全）。

用于：登录防爆破、注册频率、AI 调用分钟级限流、上传频率。
固定窗口计数（window_sec 内最多 limit 次），窗口滑动时自动重置。

与进程内字典相比的优点：uvicorn --workers 2 时多个进程共享同一份计数，
不会出现"每个 worker 各放行 N 次"的漏洞。
"""
from __future__ import annotations

import sqlite3
import time

from . import db


def hit(conn, key: str, limit: int, window_sec: int) -> tuple[bool, int]:
    """记一次访问。返回 (是否放行, 需等待秒数)。

    使用单条 UPSERT + RETURNING 原子自增，多个 worker / 并发请求下
    不会出现“两个请求同时读到 count=limit-1 都放行”的超发问题。
    """
    now = int(time.time())
    window = max(1, int(window_sec))
    start = now - (now % window)
    try:
        cur = conn.execute(
            """INSERT INTO rate_limits (key, window_start, count) VALUES (?,?,1)
               ON CONFLICT(key) DO UPDATE SET
                 count = CASE WHEN rate_limits.window_start = excluded.window_start
                              THEN rate_limits.count + 1 ELSE 1 END,
                 window_start = excluded.window_start
               RETURNING window_start, count""",
            (key, start),
        )
        row = cur.fetchone()
        conn.commit()
    except sqlite3.OperationalError:
        # 极老版本 SQLite（<3.35）不支持 RETURNING：退化为两步写法
        return _hit_legacy(conn, key, limit, window, now, start)
    if row and int(row["window_start"]) == start and int(row["count"]) > int(limit):
        return False, max(1, start + window - now)
    return True, 0


def _hit_legacy(conn, key, limit, window, now, start):
    row = conn.execute(
        "SELECT window_start, count FROM rate_limits WHERE key=?", (key,)
    ).fetchone()
    if row and int(row["window_start"]) == start:
        if int(row["count"]) >= int(limit):
            return False, max(1, start + window - now)
        conn.execute("UPDATE rate_limits SET count=count+1 WHERE key=?", (key,))
    else:
        conn.execute(
            """INSERT INTO rate_limits (key, window_start, count) VALUES (?,?,1)
               ON CONFLICT(key) DO UPDATE SET window_start=excluded.window_start,
                                              count=1""",
            (key, start),
        )
    conn.commit()
    return True, 0


def peek(conn, key: str, limit: int, window_sec: int) -> bool:
    """只读检查是否已超限（不计数）。"""
    now = int(time.time())
    window = max(1, int(window_sec))
    start = now - (now % window)
    row = conn.execute(
        "SELECT window_start, count FROM rate_limits WHERE key=?", (key,)
    ).fetchone()
    if row and int(row["window_start"]) == start:
        return int(row["count"]) < int(limit)
    return True


def clear(conn, key: str):
    conn.execute("DELETE FROM rate_limits WHERE key=?", (key,))
    conn.commit()


def cleanup(conn, older_than_sec: int = 86400):
    """清理过期窗口，避免表无限增长。"""
    cutoff = int(time.time()) - int(older_than_sec)
    conn.execute("DELETE FROM rate_limits WHERE window_start < ?", (cutoff,))
    conn.commit()
