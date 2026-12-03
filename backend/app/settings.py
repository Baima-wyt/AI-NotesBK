"""运行时运营设置（存 SQLite settings 表，管理员可在后台热改，无需重启）。

优先级：数据库设置 > 环境变量/config.json 默认值。
适用于"运营可调"的参数；密钥、路径等部署期参数仍由 config.py 管理。
"""
from __future__ import annotations

from . import config, db

# key -> (默认值, 类型, 中文说明, 是否公开给前端)
DEFAULTS: dict[str, tuple] = {
    "site_name": (config.APP_NAME, str, "站点名称", True),
    "register_open": (True, bool, "是否开放注册", True),
    "invite_code": ("", str, "注册邀请码（留空则不校验）", False),
    "daily_limit_default": (60, int, "每用户每日 AI 录入上限", True),
    "plan_limits": ({"free": 30, "pro": 200, "max": 1000}, dict, "各套餐每日录入上限", False),
    "ai_enabled": (True, bool, "是否启用 AI 识别（关闭后仅人工录入）", True),
    "max_upload_mb": (8, int, "单图上传上限（MB）", True),
    "announcement": ("", str, "站内公告（留空不显示）", True),
    "maintenance": (False, bool, "维护模式（仅管理员可用）", True),
    "support_contact": ("", str, "客服联系方式", True),
}


def _coerce(value, typ):
    try:
        if typ is bool:
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in ("1", "true", "yes", "on")
        if typ is int:
            return int(value)
        if typ is dict:
            return dict(value or {})
        return str(value)
    except (TypeError, ValueError):
        return None


def get(conn, key):
    """取单个设置：DB > config 回退 > 默认值。"""
    default, typ, _, _ = DEFAULTS[key]
    value = db.get_setting(conn, key, None)
    if value is not None:
        coerced = _coerce(value, typ)
        if coerced is not None:
            return coerced
    cfg = config.get_config()
    if key == "daily_limit_default":
        return cfg["daily_ingest_limit"]
    if key == "max_upload_mb":
        return cfg["max_upload_mb"]
    if key == "invite_code":
        return cfg.get("invite_code", "") or default
    if key == "register_open":
        return cfg.get("register_open", default)
    if key == "plan_limits":
        plans = cfg.get("plan_limits")
        return plans if isinstance(plans, dict) and plans else default
    return default


def all_values(conn, public_only=False):
    out = {}
    for key, (_, _, _, public) in DEFAULTS.items():
        if public_only and not public:
            continue
        out[key] = get(conn, key)
    return out


def set_many(conn, values: dict):
    """管理员批量更新；返回 (updated, errors)。"""
    updated, errors = [], []
    for key, raw in (values or {}).items():
        if key not in DEFAULTS:
            errors.append(f"未知设置项: {key}")
            continue
        _, typ, label, _ = DEFAULTS[key]
        coerced = _coerce(raw, typ)
        if coerced is None:
            errors.append(f"{label} 取值非法")
            continue
        if key == "daily_limit_default":
            coerced = max(1, min(100000, coerced))
        if key == "max_upload_mb":
            coerced = max(1, min(50, coerced))
        if key == "plan_limits":
            clean = {}
            for plan, limit in coerced.items():
                if str(plan) in ("free", "pro", "max"):
                    try:
                        clean[str(plan)] = max(1, min(100000, int(limit)))
                    except (TypeError, ValueError):
                        pass
            coerced = clean or DEFAULTS["plan_limits"][0]
        db.set_setting(conn, key, coerced, commit=False)
        updated.append(key)
    conn.commit()
    return updated, errors


def daily_limit_for(conn, user_row: dict | None) -> int:
    """用户实际每日配额：管理员不限 > 用户自定义 > 套餐 > 全局默认。"""
    if not user_row:
        return get(conn, "daily_limit_default")
    if user_row.get("is_admin"):
        return 100000
    custom = int(user_row.get("daily_limit") or 0)
    if custom > 0:
        return custom
    plan = (user_row.get("plan") or "free").lower()
    limits = get(conn, "plan_limits")
    return int(limits.get(plan) or get(conn, "daily_limit_default"))


def public_config(conn):
    cfg = config.get_config()
    data = all_values(conn, public_only=True)
    data.update(
        {
            "version": config.APP_VERSION,
            "api_version": config.API_VERSION,
            "ai_available": config.ai_available(cfg),
            "max_batch_files": cfg["max_batch_files"],
            "max_text_chars": cfg["max_text_chars"],
            "pricing": {
                "price_in_per_1k": cfg["price_in_per_1k"],
                "price_out_per_1k": cfg["price_out_per_1k"],
            },
        }
    )
    return data
