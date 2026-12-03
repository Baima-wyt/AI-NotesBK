"""配置层：环境变量 > 数据库设置 > config.json > 默认值。

设计要点（商业化）：
  - 支持项目根目录 `.env`（零依赖解析），本地直接 `python -m backend.app.main`
    也能读到密钥，避免"只配了 .env 却不生效"的坑；
  - 所有数值配置统一做类型转换与边界校验，坏配置不会让进程崩在启动阶段；
  - 密钥不进仓库：`EXAM_API_KEY` / `EXAM_SECRET_KEY` 优先从环境变量注入；
  - 提供 `reload()` 便于测试与运行时热加载（管理员改配置后无需重启）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

# backend/app -> backend -> 项目根
ROOT = Path(__file__).resolve().parent.parent.parent

APP_NAME = "备考 AI 笔记"
APP_VERSION = "3.0.4"
API_VERSION = "3"

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_VISION_MODEL = "qwen3-vl-plus"
DEFAULT_TEXT_MODEL = "qwen-plus"

_ENV_FILE_LOADED = False


# ---------------------------------------------------------------- .env 解析
def load_dotenv(path: str | Path | None = None) -> None:
    """极简 .env 加载器：KEY=VALUE，支持 # 注释、引号、export 前缀。

    已存在的真实环境变量优先，不会被文件覆盖（生产环境用 systemd EnvironmentFile
    或容器环境变量时行为一致）。
    """
    global _ENV_FILE_LOADED
    target = Path(path) if path else (ROOT / ".env")
    if not target.exists():
        return
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except Exception:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        else:
            # 行内注释：仅在空白 + # 的情况下截断（避免误伤 # 号本身）
            for i, ch in enumerate(value):
                if ch == "#" and i > 0 and value[i - 1] in (" ", "\t"):
                    value = value[:i].rstrip()
                    break
        if key not in os.environ:
            os.environ[key] = value
    _ENV_FILE_LOADED = True


# ---------------------------------------------------------------- 类型工具
def _env(key: str, default=None):
    v = os.environ.get(key)
    return default if v is None or v == "" else v


def _as_int(value, default: int, lo: int | None = None, hi: int | None = None) -> int:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _as_float(value, default: float, lo: float | None = None, hi: float | None = None) -> float:
    try:
        n = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _as_bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")


# ---------------------------------------------------------------- 配置加载
def load_config() -> dict:
    """读取并归一化配置。返回值是普通 dict，方便测试与传递。"""
    if not _ENV_FILE_LOADED and not os.environ.get("EXAM_SKIP_DOTENV"):
        load_dotenv()

    cfg: dict = {}
    cfg_path = ROOT / "config.json"
    if cfg_path.exists():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = {}

    # ---- AI 服务（兼容 OpenAI 协议）----
    cfg["api_key"] = _env("EXAM_API_KEY", cfg.get("api_key", "")) or ""
    cfg["base_url"] = _env("EXAM_BASE_URL", cfg.get("base_url", DEFAULT_BASE_URL))
    cfg["model"] = _env("EXAM_VISION_MODEL", cfg.get("model", DEFAULT_VISION_MODEL))
    cfg["text_model"] = _env("EXAM_TEXT_MODEL", cfg.get("text_model", DEFAULT_TEXT_MODEL))
    cfg["ai_mode"] = str(_env("EXAM_AI_MODE", cfg.get("ai_mode", "auto"))).lower()
    cfg["ai_timeout"] = _as_int(_env("EXAM_AI_TIMEOUT", cfg.get("ai_timeout", 90)), 90, 10, 300)
    cfg["ai_retries"] = _as_int(_env("EXAM_AI_RETRIES", cfg.get("ai_retries", 2)), 2, 0, 5)

    # 成本估算单价（元 / 千 token），用于管理后台成本看板
    cfg["price_in_per_1k"] = _as_float(
        _env("EXAM_PRICE_IN_PER_1K", cfg.get("price_in_per_1k", 0.002)), 0.002, 0.0, 100.0
    )
    cfg["price_out_per_1k"] = _as_float(
        _env("EXAM_PRICE_OUT_PER_1K", cfg.get("price_out_per_1k", 0.006)), 0.006, 0.0, 100.0
    )

    # ---- 推送 ----
    cfg["notify_type"] = _env("EXAM_NOTIFY_TYPE", cfg.get("notify_type", "none"))
    cfg["notify_token"] = _env("EXAM_NOTIFY_TOKEN", cfg.get("notify_token", ""))

    # ---- 安全 / 运营 ----
    cfg["secret_key"] = _env("EXAM_SECRET_KEY", cfg.get("secret_key", ""))
    cfg["invite_code"] = _env("EXAM_INVITE_CODE", cfg.get("invite_code", ""))
    cfg["daily_ingest_limit"] = _as_int(
        _env("EXAM_DAILY_LIMIT", cfg.get("daily_ingest_limit", 60)), 60, 1, 100000
    )
    cfg["max_upload_mb"] = _as_int(
        _env("EXAM_MAX_UPLOAD_MB", cfg.get("max_upload_mb", 8)), 8, 1, 50
    )
    cfg["max_text_chars"] = _as_int(
        _env("EXAM_MAX_TEXT_CHARS", cfg.get("max_text_chars", 12000)), 12000, 200, 100000
    )
    cfg["max_batch_files"] = _as_int(
        _env("EXAM_MAX_BATCH_FILES", cfg.get("max_batch_files", 6)), 6, 1, 20
    )
    cfg["max_image_pixels"] = _as_int(
        _env("EXAM_MAX_IMAGE_PIXELS", cfg.get("max_image_pixels", 40_000_000)), 40_000_000, 1_000_000, 200_000_000
    )
    cfg["image_max_side"] = _as_int(
        _env("EXAM_IMAGE_MAX_SIDE", cfg.get("image_max_side", 1800)), 1800, 600, 4000
    )
    _cors_default = cfg.get("cors_origins") or []
    if isinstance(_cors_default, str):
        _cors_default = [_cors_default]
    elif not isinstance(_cors_default, list):
        _cors_default = []
    cfg["cors_origins"] = [
        o.strip()
        for o in str(_env("EXAM_CORS_ORIGINS", ",".join(str(x) for x in _cors_default))).split(",")
        if o.strip()
    ]
    cfg["access_log"] = _as_bool(_env("EXAM_ACCESS_LOG", cfg.get("access_log", True)), True)
    cfg["enable_docs"] = _as_bool(_env("EXAM_ENABLE_DOCS", cfg.get("enable_docs", False)), False)
    cfg["register_open"] = _as_bool(
        _env("EXAM_REGISTER_OPEN", cfg.get("register_open", True)), True
    )
    cfg["rate_limit"] = _as_bool(
        _env("EXAM_RATE_LIMIT", cfg.get("rate_limit", True)), True
    )
    plans = cfg.get("plan_limits")
    cfg["plan_limits"] = plans if isinstance(plans, dict) and plans else {
        "free": 30, "pro": 200, "max": 1000,
    }

    # ---- 本地 OCR 预筛（降本）----
    cfg["local_ocr"] = str(_env("EXAM_LOCAL_OCR", cfg.get("local_ocr", "auto"))).lower()
    cfg["local_ocr_min_conf"] = _as_float(
        _env("EXAM_LOCAL_OCR_MIN_CONF", cfg.get("local_ocr_min_conf", 0.85)), 0.85, 0.0, 1.0
    )

    # ---- 路径 ----
    # 相对路径统一相对项目根（ROOT）解析，不依赖进程启动目录，Windows/Linux 行为一致
    data_dir = _env("EXAM_DATA_DIR", cfg.get("data_dir", str(ROOT / "backend" / "data")))
    data_path = Path(data_dir).expanduser()
    if not data_path.is_absolute():
        data_path = (ROOT / data_path).resolve()
    data_path.mkdir(parents=True, exist_ok=True)
    cfg["data_dir"] = str(data_path)
    db_path = _env("EXAM_DB_PATH", cfg.get("db_path", str(data_path / "exam_notes.db")))
    db_p = Path(db_path).expanduser()
    if not db_p.is_absolute():
        db_p = (ROOT / db_p).resolve()
    db_p.parent.mkdir(parents=True, exist_ok=True)
    cfg["db_path"] = str(db_p)
    cfg["upload_dir"] = str(data_path / "uploads")
    Path(cfg["upload_dir"]).mkdir(parents=True, exist_ok=True)
    cfg["kp_aliases"] = cfg.get("kp_aliases") if isinstance(cfg.get("kp_aliases"), dict) else {}
    return cfg


_CONFIG: dict | None = None


def get_config() -> dict:
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = load_config()
    return _CONFIG


def reload() -> dict:
    """清空缓存并重新读取（测试 / 热更新用）。"""
    global _CONFIG
    _CONFIG = None
    return get_config()


def ai_configured(cfg: dict | None = None) -> bool:
    """是否配置了可用的模型密钥（占位符不算）。"""
    cfg = cfg or get_config()
    key = (cfg.get("api_key") or "").strip()
    return bool(key) and key not in ("YOUR_API_KEY", "your_api_key_here", "填你的模型APIKey")


def ai_available(cfg: dict | None = None) -> bool:
    """当前是否应该调用真实模型。

    ai_mode: auto（默认，有 key 就调）/ mock（测试与演示用的确定性假模型）/
             off（完全关闭 AI，仅人工录入草稿）。
    """
    cfg = cfg or get_config()
    mode = cfg.get("ai_mode", "auto")
    if mode in ("off", "mock"):
        return False
    return ai_configured(cfg)


def mock_ai_enabled(cfg: dict | None = None) -> bool:
    cfg = cfg or get_config()
    return cfg.get("ai_mode") == "mock"


__all__ = [
    "ROOT", "APP_NAME", "APP_VERSION", "API_VERSION",
    "get_config", "load_config", "reload", "load_dotenv",
    "ai_configured", "ai_available", "mock_ai_enabled",
]
