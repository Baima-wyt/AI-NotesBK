"""账号体系：注册 / 登录 / 令牌 / 密码策略。

零第三方依赖：
  - 密码用 PBKDF2-HMAC-SHA256（260k 迭代）加盐存储；
  - 令牌为 HS256 JWT（hmac + base64url 手写实现），带 ``ver`` 版本号，
    改密 / 登出 / 管理员禁用会 +1，使旧令牌立即失效；
  - 服务端签名密钥：优先环境变量 EXAM_SECRET_KEY，否则自动生成并持久化到
    data_dir/secret.key（重启不掉线，多 worker 竞争安全）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time

from . import config

_ITERATIONS = 260_000
_TOKEN_DAYS = 30
_USERNAME_RE = re.compile(r"^[\w\u4e00-\u9fa5.@\-]{3,32}$")
_WEAK_PASSWORDS = {
    "12345678", "123456789", "password", "password1", "passw0rd", "11111111",
    "00000000", "qwerty123", "abc12345", "admin123", "iloveyou", "88888888",
    "a1234567", "1qaz2wsx", "zxcvbnm1", "woaini1314", "5201314520",
}


# ---------------------------------------------------------------- 密码
def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode(), _ITERATIONS)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, dk_hex = stored.split("$", 1)
    except (ValueError, AttributeError):
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode(), _ITERATIONS)
    return hmac.compare_digest(dk.hex(), dk_hex)


def validate_password(password: str) -> str:
    """返回规范化后的密码；不合规抛 ValueError（中文提示，前端可直接展示）。"""
    pwd = password or ""
    if len(pwd) < 8:
        raise ValueError("密码至少 8 位")
    if len(pwd) > 72:
        raise ValueError("密码最多 72 位")
    if pwd.lower() in _WEAK_PASSWORDS:
        raise ValueError("密码过于简单，请更换更复杂的密码")
    if not re.search(r"[A-Za-z\u4e00-\u9fa5]", pwd) or not re.search(r"[0-9]", pwd):
        raise ValueError("密码需同时包含字母和数字")
    return pwd


def validate_username(username: str) -> str:
    name = (username or "").strip()
    if not _USERNAME_RE.match(name):
        raise ValueError("用户名需 3-32 位，仅支持中英文、数字、下划线、点、@、连字符")
    return name


# ---------------------------------------------------------------- 令牌
def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(msg: bytes, secret: str) -> str:
    return _b64url(hmac.new(secret.encode(), msg, hashlib.sha256).digest())


def create_token(user_id: int, secret: str, days: int = _TOKEN_DAYS, version: int = 0) -> str:
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(
        json.dumps(
            {"uid": int(user_id), "ver": int(version), "iat": now,
             "exp": now + int(days) * 86400, "jti": secrets.token_hex(8)}
        ).encode()
    )
    msg = f"{header}.{payload}".encode()
    return f"{header}.{payload}.{_sign(msg, secret)}"


def decode_token(token: str, secret: str) -> dict | None:
    try:
        header, payload, sig = token.split(".")
        if not hmac.compare_digest(sig, _sign(f"{header}.{payload}".encode(), secret)):
            return None
        data = json.loads(_b64url_decode(payload))
        if int(data.get("exp", 0)) < time.time():
            return None
        int(data["uid"])
        return data
    except Exception:
        return None


def verify_token(token: str, secret: str) -> int | None:
    data = decode_token(token, secret)
    return int(data["uid"]) if data else None


def get_secret() -> str:
    cfg = config.get_config()
    if cfg.get("secret_key"):
        return cfg["secret_key"]
    key_file = os.path.join(cfg["data_dir"], "secret.key")
    if os.path.exists(key_file):
        with open(key_file, encoding="utf-8") as f:
            value = f.read().strip()
        if value:
            return value
    key = secrets.token_hex(32)
    try:
        # O_EXCL 保证多 worker 同时启动时只有一个写入者，其余读取
        fd = os.open(key_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(key)
        return key
    except FileExistsError:
        with open(key_file, encoding="utf-8") as f:
            return f.read().strip() or key


def token_ttl_days() -> int:
    try:
        return max(1, min(180, int(os.environ.get("EXAM_TOKEN_DAYS", _TOKEN_DAYS))))
    except ValueError:
        return _TOKEN_DAYS


# ---------------------------------------------------------------- 用户 CRUD
def create_user(conn: sqlite3.Connection, username: str, password: str) -> int:
    username = validate_username(username)
    password = validate_password(password)
    row = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if row:
        raise ValueError("用户名已存在")
    pwd_hash = hash_password(password)
    try:
        # BEGIN IMMEDIATE 让"检查是否首个用户 + 插入"成为原子操作：
        # 多 worker / 并发注册时不会出现两个管理员，也不会因唯一约束崩溃。
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if row:
            conn.rollback()
            raise ValueError("用户名已存在")
        is_admin = 1 if conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] == 0 else 0
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, is_admin) VALUES (?,?,?)",
            (username, pwd_hash, is_admin),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ValueError("用户名已存在") from exc
    return cur.lastrowid


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> int | None:
    row = conn.execute(
        "SELECT id, password_hash, is_active FROM users WHERE username=?",
        (username,),
    ).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        return None
    if not row["is_active"]:
        return None
    return row["id"]


def get_user(conn: sqlite3.Connection, user_id: int) -> dict | None:
    row = conn.execute(
        """SELECT id, username, nickname, is_admin, plan, daily_limit, is_active,
                  created_at, last_login_at
           FROM users WHERE id=?""",
        (user_id,),
    ).fetchone()
    return dict(row) if row else None


def change_password(conn: sqlite3.Connection, user_id: int, old_password: str,
                    new_password: str) -> bool:
    row = conn.execute(
        "SELECT password_hash FROM users WHERE id=?", (user_id,)
    ).fetchone()
    if not row or not verify_password(old_password, row["password_hash"]):
        return False
    new_password = validate_password(new_password)
    conn.execute(
        """UPDATE users SET password_hash=?, token_version=COALESCE(token_version,0)+1
           WHERE id=?""",
        (hash_password(new_password), user_id),
    )
    conn.commit()
    return True


def admin_reset_password(conn: sqlite3.Connection, user_id: int, new_password: str) -> bool:
    new_password = validate_password(new_password)
    cur = conn.execute(
        """UPDATE users SET password_hash=?, token_version=COALESCE(token_version,0)+1
           WHERE id=?""",
        (hash_password(new_password), user_id),
    )
    conn.commit()
    return cur.rowcount > 0


def ensure_admin(conn: sqlite3.Connection, username: str, password: str,
                 reset_password: bool = False) -> int | None:
    """按环境变量预置管理员。

    - 账号不存在：创建并设为管理员；
    - 账号已存在：提升为管理员/启用，但**默认不覆盖密码**，避免每次重启
      把用户在后台修改过的新密码又重置回 .env 里的旧值；
    - 忘记密码时，设置 EXAM_ADMIN_RESET_PASSWORD=true 重启一次即可强制同步。

    多 worker 同时启动时可能并发创建同一个账号：这里捕获竞态后重新查询，
    绝不让 IntegrityError 把 worker 打挂。
    """
    try:
        username = validate_username(username)
    except ValueError:
        return None
    row = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    created = False
    if not row:
        try:
            create_user(conn, username, password)
            created = True
        except ValueError:
            row = conn.execute(
                "SELECT id FROM users WHERE username=?", (username,)
            ).fetchone()
            if not row:
                return None
    row = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        return None
    if created or reset_password:
        conn.execute(
            "UPDATE users SET is_admin=1, is_active=1, password_hash=? WHERE id=?",
            (hash_password(password), row["id"]),
        )
    else:
        conn.execute(
            "UPDATE users SET is_admin=1, is_active=1 WHERE id=?", (row["id"],)
        )
    conn.commit()
    return row["id"]
