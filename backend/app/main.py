"""FastAPI 应用：多用户鉴权 + 本地优先后端 + 移动端 H5/PWA 静态托管。

本地启动：python -m backend.app.main
生产启动：uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 2

分层：
  中间件（请求 ID / 安全响应头 / 访问日志 / GZip / CORS）
  → 依赖（连接 / 身份 / 管理员 / 配额 / 限流）
  → 业务路由（账号、录入、题库、复习、诊断、模考、运营后台、导出）
  → 静态前端（H5/PWA）
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import (
    ai_ingest,
    auth,
    config,
    db,
    diagnosis,
    exam as exam_mod,
    export as export_mod,
    images,
    notify,
    ratelimit,
    review as review_engine,
    settings as settings_mod,
    variants as variants_mod,
)
from .schemas import (
    AdminResetPassword,
    AdminSettingsIn,
    AdminUserPatch,
    BulkAction,
    DeleteAccountIn,
    ExamGenerate,
    ExamSubmit,
    GradeIn,
    KpMerge,
    KpPatch,
    PasswordChange,
    ProfilePatch,
    QuestionCreate,
    QuestionPatch,
    SelfGradeIn,
    TextIngest,
    UserCreate,
    UserLogin,
    VariantSave,
)

CFG = config.get_config()
FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
_VERSION = config.APP_VERSION
_STARTED_AT = time.time()

logging.basicConfig(
    level=os.environ.get("EXAM_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("examnotes")


# ---------------------------------------------------------------- 生命周期
@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = db.connect()
    try:
        db.init_db(conn)
        removed = db.cleanup_old_data(conn)
        ratelimit.cleanup(conn)
        if removed.get("audit_logs") or removed.get("rate_limits"):
            log.info("启动清理：%s", removed)
        admin_user = os.environ.get("EXAM_ADMIN_USERNAME", "")
        admin_pwd = os.environ.get("EXAM_ADMIN_PASSWORD", "")
        if admin_user and admin_pwd:
            reset = str(os.environ.get("EXAM_ADMIN_RESET_PASSWORD", "")).lower() in (
                "1", "true", "yes", "on",
            )
            admin_id = auth.ensure_admin(conn, admin_user, admin_pwd, reset_password=reset)
            if admin_id:
                log.info("已确保管理员账号 %s 存在（reset_password=%s）", admin_user, reset)
            else:
                log.warning("预置管理员失败：请检查 EXAM_ADMIN_USERNAME/PASSWORD 是否符合规范")
        if not config.ai_configured(CFG):
            log.warning(
                "未配置 EXAM_API_KEY：AI 识别将降级为人工草稿（应用仍可正常使用）"
            )
        log.info(
            "启动完成 version=%s data_dir=%s ai=%s",
            _VERSION, CFG["data_dir"], config.ai_available(CFG),
        )
    finally:
        conn.close()
    yield
    log.info("服务已停止")


app = FastAPI(
    title="备考 AI 笔记系统",
    version=_VERSION,
    description="AI 录入错题 · 间隔重复复习 · 知识点图谱 · 薄弱点诊断 · 智能模考",
    docs_url="/api/docs" if CFG.get("enable_docs") else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if CFG.get("enable_docs") else None,
    lifespan=lifespan,
)

if CFG.get("cors_origins"):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CFG["cors_origins"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
app.add_middleware(GZipMiddleware, minimum_size=1024)


# ---------------------------------------------------------------- 中间件
@app.middleware("http")
async def security_and_trace(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    request.state.request_id = rid
    started = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - started) * 1000

    response.headers["X-Request-ID"] = rid
    response.headers["X-Process-Time"] = f"{elapsed_ms:.0f}ms"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy", "geolocation=(), microphone=(), camera=(self)"
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; "
        "connect-src 'self'; font-src 'self' data:; object-src 'none'; "
        "base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
    )
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    if CFG.get("access_log") and not request.url.path.startswith("/api/health"):
        log.info(
            "%s %s %s %.0fms rid=%s",
            request.method, request.url.path, response.status_code, elapsed_ms, rid,
        )
    return response


# ---------------------------------------------------------------- 异常处理
@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    first = (exc.errors() or [{}])[0]
    loc = ".".join(str(x) for x in first.get("loc", []) if x not in ("body", "query"))
    msg = first.get("msg", "参数不合法")
    return JSONResponse(
        status_code=422,
        content={"detail": f"参数错误（{loc}）：{msg}", "request_id": getattr(request.state, "request_id", "")},
    )


@app.exception_handler(StarletteHTTPException)
async def http_handler(request: Request, exc: StarletteHTTPException):
    headers = getattr(exc, "headers", None) or {}
    detail = exc.detail
    if not isinstance(detail, str):
        detail = str(detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": detail, "request_id": getattr(request.state, "request_id", "")},
        headers=headers,
    )


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception):
    rid = getattr(request.state, "request_id", "")
    log.exception("未处理异常 rid=%s path=%s", rid, request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "detail": "服务器内部错误，请稍后重试或联系管理员",
            "request_id": rid,
        },
    )


# ---------------------------------------------------------------- 依赖
def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


@dataclass
class Ctx:
    conn: object
    uid: int
    request: Request
    user: dict

    @property
    def ip(self) -> str:
        forwarded = self.request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
        return (self.request.client.host if self.request.client else "")[:64]


def _extract_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[7:].strip()
    return request.query_params.get("token", "")


def current_user(request: Request, conn=Depends(get_conn)) -> int:
    token = _extract_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="未登录")
    claims = auth.decode_token(token, auth.get_secret())
    if not claims:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    uid = int(claims["uid"])
    row = db.get_user_row(conn, uid)
    if not row:
        raise HTTPException(status_code=401, detail="账号不存在")
    if not row.get("is_active"):
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员")
    if int(claims.get("ver") or 0) != int(row.get("token_version") or 0):
        raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录")
    return uid


def ctx(request: Request, conn=Depends(get_conn), uid: int = Depends(current_user)) -> Ctx:
    user = db.get_user_row(conn, uid) or {}
    if settings_mod.get(conn, "maintenance") and not user.get("is_admin"):
        raise HTTPException(status_code=503, detail="系统维护中，请稍后再试")
    return Ctx(conn=conn, uid=uid, request=request, user=user)


def admin_ctx(c: Ctx = Depends(ctx)) -> Ctx:
    if not c.user.get("is_admin"):
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return c


def _rate(conn, key: str, limit: int, window: int, action: str = "操作"):
    if not CFG.get("rate_limit", True):
        return
    ok, retry = ratelimit.hit(conn, key, limit, window)
    if not ok:
        raise HTTPException(
            status_code=429,
            detail=f"{action}过于频繁，请 {retry} 秒后再试",
            headers={"Retry-After": str(retry)},
        )


def _quota_limit(conn, uid: int) -> int:
    return settings_mod.daily_limit_for(conn, db.get_user_row(conn, uid))


def _reserve_quota(conn, uid: int, amount: int = 1) -> tuple[int, int]:
    """原子预占配额；失败抛 429。返回 (limit, used)。"""
    limit = _quota_limit(conn, uid)
    ok, used = db.reserve_quota(conn, uid, limit, amount)
    if not ok:
        raise HTTPException(
            status_code=429,
            detail=f"今日 AI 录入已达上限（{limit} 题），明日再来或联系管理员提额",
        )
    return limit, used


def _try_reserve_quota(conn, uid: int, amount: int = 1) -> tuple[bool, int, int]:
    limit = _quota_limit(conn, uid)
    ok, used = db.reserve_quota(conn, uid, limit, amount)
    return ok, limit, used


def _settle_quota(conn, uid: int, source: str, count: int, reserved: int = 1) -> None:
    """处理后结算：缓存/人工草稿返还预占；一图多题补记差额。"""
    count = int(count or 0)
    if source in ("cache", "manual") or count <= 0:
        db.release_quota(conn, uid, reserved)
        return
    extra = count - reserved
    if extra:
        db.adjust_quota(conn, uid, extra)


def _cfg_for_ai(conn) -> dict:
    """管理员可一键关闭 AI（成本熔断）。"""
    cfg = dict(config.get_config())
    if not settings_mod.get(conn, "ai_enabled"):
        cfg["ai_mode"] = "off"
    return cfg


def _client_token(uid: int, conn) -> dict:
    user = db.get_user_row(conn, uid) or {}
    return {
        "token": auth.create_token(
            uid, auth.get_secret(), auth.token_ttl_days(), int(user.get("token_version") or 0)
        ),
        "user_id": uid,
        "username": user.get("username"),
        "is_admin": int(user.get("is_admin") or 0),
        "plan": user.get("plan") or "free",
    }


# ---------------------------------------------------------------- 健康检查
@app.get("/api/health")
def health():
    return {"status": "ok", "version": _VERSION, "uptime_sec": int(time.time() - _STARTED_AT)}


@app.get("/api/ready")
def ready(conn=Depends(get_conn)):
    try:
        conn.execute("SELECT 1").fetchone()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"数据库不可用: {exc}") from exc
    return {"status": "ready", "db": "ok", "version": _VERSION}


@app.get("/api/public/config")
def public_config(conn=Depends(get_conn)):
    return settings_mod.public_config(conn)


# ---------------------------------------------------------------- 账号
@app.post("/api/auth/register")
def register(body: UserCreate, request: Request, conn=Depends(get_conn)):
    ip = (request.client.host if request.client else "")[:64]
    _rate(conn, f"reg:{ip}", 5, 3600, "注册")
    if not settings_mod.get(conn, "register_open"):
        raise HTTPException(status_code=403, detail="当前未开放注册，请联系管理员获取邀请码")
    invite = settings_mod.get(conn, "invite_code")
    if invite and body.invite_code.strip() != str(invite):
        raise HTTPException(status_code=403, detail="邀请码错误")
    try:
        uid = auth.create_user(conn, body.username, body.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.update_user(conn, uid, last_login_at=db.now_str())
    db.audit(conn, uid, "register", f"username={body.username}", ip=ip)
    return _client_token(uid, conn)


@app.post("/api/auth/login")
def login(body: UserLogin, request: Request, conn=Depends(get_conn)):
    ip = (request.client.host if request.client else "")[:64]
    _rate(conn, f"login:{ip}", 60, 600, "登录")
    fail_key = f"loginfail:{ip}:{body.username}"
    if not ratelimit.peek(conn, fail_key, 5, 900):
        raise HTTPException(status_code=429, detail="失败次数过多，请 15 分钟后再试")
    uid = auth.authenticate(conn, body.username, body.password)
    if uid is None:
        ratelimit.hit(conn, fail_key, 5, 900)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    ratelimit.clear(conn, fail_key)
    db.update_user(conn, uid, last_login_at=db.now_str())
    db.audit(conn, uid, "login", "", ip=ip)
    return _client_token(uid, conn)


@app.post("/api/auth/logout")
def logout(c: Ctx = Depends(ctx)):
    db.bump_token_version(c.conn, c.uid)
    db.audit(c.conn, c.uid, "logout", "", ip=c.ip)
    return {"ok": True}


@app.post("/api/auth/refresh")
def refresh(c: Ctx = Depends(ctx)):
    return {"token": auth.create_token(c.uid, auth.get_secret(),
                                       auth.token_ttl_days(),
                                       int(c.user.get("token_version") or 0))}


@app.post("/api/auth/password")
def change_password(body: PasswordChange, c: Ctx = Depends(ctx)):
    try:
        ok = auth.change_password(c.conn, c.uid, body.old_password, body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=401, detail="当前密码错误")
    db.audit(c.conn, c.uid, "change_password", "", ip=c.ip)
    # 改密后旧令牌全部失效，直接返回新令牌避免前端掉线
    user = db.get_user_row(c.conn, c.uid) or {}
    return {
        "ok": True,
        "token": auth.create_token(c.uid, auth.get_secret(), auth.token_ttl_days(),
                                   int(user.get("token_version") or 0)),
    }


@app.get("/api/auth/me")
def me(c: Ctx = Depends(ctx)):
    limit = settings_mod.daily_limit_for(c.conn, c.user)
    used = db.get_quota_used(c.conn, c.uid)
    return {
        **{k: c.user.get(k) for k in
           ("id", "username", "nickname", "is_admin", "plan", "daily_limit",
            "created_at", "last_login_at")},
        "quota_limit": limit,
        "quota_used": used,
        "quota_left": max(0, limit - used),
        "settings": db.get_user_settings(c.conn, c.uid),
        "ai_available": config.ai_available(CFG),
    }


@app.patch("/api/auth/me")
def patch_me(body: ProfilePatch, c: Ctx = Depends(ctx)):
    if body.nickname is not None:
        db.update_user(c.conn, c.uid, nickname=body.nickname.strip()[:32])
    if body.settings:
        allowed = ("theme", "daily_goal", "timezone", "auto_play", "font_size")
        clean = {k: v for k, v in body.settings.items() if k in allowed}
        if clean:
            db.set_user_settings(c.conn, c.uid, clean)
    return {"ok": True}


# ---------------------------------------------------------------- 概览
@app.get("/api/stats")
def stats(c: Ctx = Depends(ctx)):
    s = db.stats(c.conn, c.uid)
    limit = settings_mod.daily_limit_for(c.conn, c.user)
    used = db.get_quota_used(c.conn, c.uid)
    s["quota_limit"] = limit
    s["quota_used"] = used
    s["quota_left"] = max(0, limit - used)
    s["ai_available"] = config.ai_available(CFG)
    s["plan"] = c.user.get("plan") or "free"
    s["forecast"] = db.forecast(c.conn, c.uid, days=7)
    s["announcement"] = settings_mod.get(c.conn, "announcement")
    return s


# ---------------------------------------------------------------- AI 录入
def _persist_image(uid: int, data: bytes, max_mb: int) -> tuple[str, Path]:
    if len(data) > max_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"图片超过 {max_mb}MB 限制")
    try:
        normalized, _, _, _ = images.normalize(
            data, CFG["max_image_pixels"], CFG["image_max_side"]
        )
    except images.ImageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    rel, _ = images.save_bytes(normalized, uid, CFG["upload_dir"])
    path = images.resolve(CFG["upload_dir"], rel)
    if not path:
        raise HTTPException(status_code=500, detail="图片保存失败")
    return rel, path


@app.post("/api/ingest/image")
async def ingest_image(request: Request, file: UploadFile = File(...),
                       c: Ctx = Depends(ctx)):
    _rate(c.conn, f"ingest:{c.uid}", 20, 600, "上传")
    _reserve_quota(c.conn, c.uid)
    reserved = True
    try:
        max_mb = settings_mod.get(c.conn, "max_upload_mb")
        data = await file.read()
        rel, path = await run_in_threadpool(_persist_image, c.uid, data, max_mb)
        cfg = _cfg_for_ai(c.conn)
        try:
            result = await run_in_threadpool(
                ai_ingest.process_image, c.conn, str(path), c.uid, cfg
            )
        except ai_ingest.AIError as exc:
            await run_in_threadpool(images.remove, CFG["upload_dir"], rel)
            raise HTTPException(status_code=502, detail=f"AI 识别失败：{exc}") from exc
        except Exception as exc:  # noqa: BLE001
            await run_in_threadpool(images.remove, CFG["upload_dir"], rel)
            log.exception("图片录入失败")
            raise HTTPException(status_code=500, detail="识别服务异常，请稍后重试") from exc
        _settle_quota(c.conn, c.uid, result.get("source", ""), result.get("count", 0))
        reserved = False
        notify.notify_async(f"已识别 {result['count']} 道题，进入待确认队列。")
        first_id = result["questions"][0]["question_id"] if result.get("questions") else None
        return {
            **result,
            "image_path": rel,
            "image_url": f"/api/questions/{first_id}/image" if first_id else None,
        }
    except Exception:
        if reserved:
            db.release_quota(c.conn, c.uid)
        raise


@app.post("/api/ingest/batch")
async def ingest_batch(request: Request, files: list[UploadFile] = File(...),
                       c: Ctx = Depends(ctx)):
    max_files = int(CFG.get("max_batch_files", 6))
    if len(files) > max_files:
        raise HTTPException(status_code=400, detail=f"一次最多上传 {max_files} 张图片")
    _rate(c.conn, f"ingest:{c.uid}", 20, 600, "上传")
    cfg = _cfg_for_ai(c.conn)

    results, errors = [], []
    max_mb = settings_mod.get(c.conn, "max_upload_mb")
    for file in files:
        ok, limit, used = _try_reserve_quota(c.conn, c.uid)
        if not ok:
            errors.append({"filename": file.filename,
                           "error": f"今日配额已用完（{used}/{limit}），剩余图片未处理"})
            continue
        data = await file.read()
        try:
            rel, path = await run_in_threadpool(_persist_image, c.uid, data, max_mb)
        except HTTPException as exc:
            db.release_quota(c.conn, c.uid)
            errors.append({"filename": file.filename, "error": str(exc.detail)})
            continue
        except Exception as exc:  # noqa: BLE001
            db.release_quota(c.conn, c.uid)
            log.exception("批量上传图片处理失败")
            errors.append({"filename": file.filename, "error": str(exc)[:160]})
            continue
        try:
            r = await run_in_threadpool(ai_ingest.process_image, c.conn, str(path), c.uid, cfg)
            _settle_quota(c.conn, c.uid, r.get("source", ""), r.get("count", 0))
            results.append({"filename": file.filename, **r})
        except Exception as exc:  # noqa: BLE001
            await run_in_threadpool(images.remove, CFG["upload_dir"], rel)
            db.release_quota(c.conn, c.uid)
            errors.append({"filename": file.filename, "error": str(exc)[:160]})
    if results:
        total = sum(r.get("count", 0) for r in results)
        notify.notify_async(f"批量识别完成：{len(results)} 张图 / {total} 道题。")
    return {
        "results": results,
        "errors": errors,
        "total_questions": sum(r.get("count", 0) for r in results),
        "processed": len(results),
    }


@app.post("/api/ingest/text")
def ingest_text(body: TextIngest, c: Ctx = Depends(ctx)):
    _rate(c.conn, f"ingest:{c.uid}", 20, 600, "录入")
    _reserve_quota(c.conn, c.uid)
    try:
        result = ai_ingest.process_text(c.conn, body.text, c.uid, _cfg_for_ai(c.conn))
    except ai_ingest.AIError as exc:
        db.release_quota(c.conn, c.uid)
        raise HTTPException(status_code=502, detail=f"AI 整理失败：{exc}") from exc
    except Exception:
        db.release_quota(c.conn, c.uid)
        raise
    _settle_quota(c.conn, c.uid, result.get("source", ""), result.get("count", 0))
    notify.notify_async(f"已整理 {result.get('count', 0)} 道题，进入待确认队列。")
    return result


# ---------------------------------------------------------------- 手动建题
@app.post("/api/questions")
def create_question(body: QuestionCreate, c: Ctx = Depends(ctx)):
    data = body.model_dump()
    data["knowledge_points"] = data.get("knowledge_points") or ["待归类"]
    qid = db.save_question(
        c.conn, data, c.uid, source_type="manual", ai_engine="manual",
        status=body.status,
    )
    db.audit(c.conn, c.uid, "create_question", f"qid={qid}", ip=c.ip)
    return {"question_id": qid, "status": body.status}


# ---------------------------------------------------------------- 分类 / 搜索
@app.get("/api/categories")
def categories(c: Ctx = Depends(ctx)):
    """科目 -> 知识点 分类树（含题量、掌握度），支撑"分门别类展示"。"""
    kps = db.list_kps(c.conn, c.uid)
    mastery = {p["id"]: p for p in diagnosis.diagnose(c.conn, c.uid)["points"]}
    subj_counts = {
        r["subj"]: r["c"]
        for r in c.conn.execute(
            """SELECT s.name subj, COUNT(*) c FROM questions q
               JOIN subjects s ON s.id=q.subject_id
               WHERE q.user_id=? AND q.status!='deleted' GROUP BY s.name""",
            (c.uid,),
        ).fetchall()
    }
    tree: dict = {}
    for k in kps:
        subj = k["subject"] or "未分类"
        tree.setdefault(subj, [])
        m = mastery.get(k["id"], {})
        tree[subj].append(
            {
                "id": k["id"],
                "name": k["name"],
                "count": k["qcount"],
                "mastery": m.get("mastery", 0.45),
                "status": m.get("status", "untested"),
            }
        )
    out = [
        {
            "subject": s,
            "count": subj_counts.get(s, 0),
            "kps": sorted(v, key=lambda k: (-k["count"], k["name"])),
        }
        for s, v in tree.items()
    ]
    out.sort(key=lambda x: -x["count"])
    return out


@app.get("/api/search")
def search(q: str = Query(..., min_length=1, max_length=100), c: Ctx = Depends(ctx)):
    questions = db.list_questions(c.conn, c.uid, q=q, limit=20)
    kps = [
        k for k in db.list_kps(c.conn, c.uid)
        if q.lower() in str(k["name"]).lower()
    ][:10]
    return {"questions": questions, "knowledge_points": kps, "total": len(questions)}


# ---------------------------------------------------------------- 题目
@app.get("/api/questions")
def questions(
    subject: str | None = None,
    status: str | None = Query(None, pattern="^(draft|confirmed)$"),
    kp_id: int | None = None,
    q: str | None = Query(None, max_length=100),
    starred: int | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=1_000_000),
    order: str = Query("created", pattern="^(created|difficulty)$"),
    c: Ctx = Depends(ctx),
):
    items = db.list_questions(
        c.conn, c.uid, subject=subject, status=status, kp_id=kp_id, q=q,
        starred=starred, limit=limit, offset=offset, order=order,
    )
    total = db.count_questions(
        c.conn, c.uid, subject=subject, status=status, kp_id=kp_id, q=q, starred=starred
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.get("/api/questions/{qid}")
def question_detail(qid: int, c: Ctx = Depends(ctx)):
    q = db.get_question(c.conn, qid, c.uid)
    if not q:
        raise HTTPException(status_code=404, detail="题目不存在")
    q["image_url"] = f"/api/questions/{qid}/image" if q.get("image_path") else None
    q["preview"] = db.card_preview(c.conn, qid, c.uid)
    return q


@app.get("/api/questions/{qid}/image")
def question_image(qid: int, c: Ctx = Depends(ctx)):
    q = db.get_question(c.conn, qid, c.uid)
    if not q or not q.get("image_path"):
        raise HTTPException(status_code=404, detail="图片不存在")
    path = images.resolve(CFG["upload_dir"], q["image_path"])
    if not path:
        raise HTTPException(status_code=404, detail="图片文件已丢失")
    ext = path.suffix.lower()
    media = {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    }.get(ext, "image/jpeg")
    return FileResponse(
        str(path), media_type=media,
        headers={"Cache-Control": "private, max-age=86400"},
    )


@app.patch("/api/questions/{qid}")
def patch_question(qid: int, body: QuestionPatch, c: Ctx = Depends(ctx)):
    q = db.get_question(c.conn, qid, c.uid)
    if not q:
        raise HTTPException(status_code=404, detail="题目不存在")
    fields = {k: v for k, v in body.model_dump().items()
              if v is not None and k != "knowledge_points"}
    if fields:
        db.set_question_fields(c.conn, qid, c.uid, fields)
    if body.knowledge_points is not None:
        db.set_question_kps(c.conn, qid, c.uid, q["subject_id"], body.knowledge_points)
    return db.get_question(c.conn, qid, c.uid)


@app.post("/api/questions/{qid}/confirm")
def confirm_question(qid: int, c: Ctx = Depends(ctx)):
    q = db.get_question(c.conn, qid, c.uid)
    if not q:
        raise HTTPException(status_code=404, detail="题目不存在")
    db.set_question_fields(c.conn, qid, c.uid, {"status": "confirmed"})
    return {"ok": True, "status": "confirmed"}


@app.delete("/api/questions/{qid}")
def delete_question(qid: int, c: Ctx = Depends(ctx)):
    q = db.get_question(c.conn, qid, c.uid)
    if not q:
        raise HTTPException(status_code=404, detail="题目不存在")
    db.delete_question(c.conn, qid, c.uid)
    if q.get("image_path"):
        still_used = c.conn.execute(
            "SELECT COUNT(*) c FROM questions WHERE image_path=? AND status!='deleted'",
            (q["image_path"],),
        ).fetchone()["c"]
        if not still_used:
            images.remove(CFG["upload_dir"], q["image_path"])
    return {"ok": True}


@app.post("/api/questions/bulk")
def bulk_questions(body: BulkAction, c: Ctx = Depends(ctx)):
    n = db.bulk_questions(c.conn, c.uid, body.ids, body.action)
    return {"ok": True, "affected": n}


@app.get("/api/questions/{qid}/variants")
def question_variants(qid: int, n: int = Query(3, ge=1, le=5), c: Ctx = Depends(ctx)):
    """检索优先（免费）+ LLM 补充（跨用户缓存）。生成计一次 AI 成本。"""
    q = db.get_question(c.conn, qid, c.uid)
    if not q:
        raise HTTPException(status_code=404, detail="题目不存在")
    _rate(c.conn, f"variants:{c.uid}", 30, 600, "举一反三")

    bank = variants_mod.retrieve_from_bank(c.conn, c.uid, q, {qid}, limit=n)
    ai_list, from_cache, warning = [], True, None
    need = n - len(bank)
    if need > 0:
        _reserve_quota(c.conn, c.uid)
        try:
            ai_list, from_cache = variants_mod.generate_with_llm(c.conn, c.uid, q, need)
        except Exception as exc:  # noqa: BLE001
            db.release_quota(c.conn, c.uid)
            warning = f"变式生成失败：{str(exc)[:120]}"
            if not bank:
                raise HTTPException(status_code=502, detail=warning) from exc
            ai_list, from_cache = [], False
        else:
            # 缓存命中或没有生成结果时返还预占额度（无 AI 成本）
            if not ai_list or from_cache:
                db.release_quota(c.conn, c.uid)
    result = (
        [
            {
                "source": "bank", "id": b["id"], "qtype": b["qtype"], "stem": b["stem"],
                "options": b.get("options") or [], "difficulty": b["difficulty"],
                "knowledge_points": b.get("knowledge_points") or [],
            }
            for b in bank
        ]
        + [{"source": "ai", **v} for v in ai_list]
    )
    return {
        "question_id": qid, "variants": result, "from_bank": len(bank),
        "ai_generated": len(ai_list), "from_cache": from_cache, "warning": warning,
    }


@app.post("/api/questions/save-variant")
def save_variant(body: VariantSave, c: Ctx = Depends(ctx)):
    """把变式题存入错题本（不调 AI，自动挂同一知识点并生成复习卡）。"""
    data = body.model_dump()
    if not data["knowledge_points"]:
        data["knowledge_points"] = ["未分类"]
    qid = db.save_question(c.conn, data, c.uid, source_type="variant", ai_engine="variant")
    return {"question_id": qid, "status": "draft"}


# ---------------------------------------------------------------- 知识点维护
@app.get("/api/knowledge-points")
def knowledge_points(c: Ctx = Depends(ctx)):
    return db.list_kps(c.conn, c.uid)


@app.patch("/api/knowledge-points/{kp_id}")
def rename_kp(kp_id: int, body: KpPatch, c: Ctx = Depends(ctx)):
    try:
        ok = db.rename_kp(c.conn, c.uid, kp_id, body.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="知识点不存在")
    return {"ok": True}


@app.post("/api/knowledge-points/merge")
def merge_kp(body: KpMerge, c: Ctx = Depends(ctx)):
    if not db.kp_exists(c.conn, c.uid, body.target_id):
        raise HTTPException(status_code=404, detail="目标知识点不存在")
    moved = db.merge_kps(c.conn, c.uid, body.source_ids, body.target_id)
    return {"ok": True, "moved": moved}


@app.delete("/api/knowledge-points/{kp_id}")
def delete_kp(kp_id: int, c: Ctx = Depends(ctx)):
    if not db.delete_kp(c.conn, c.uid, kp_id):
        raise HTTPException(status_code=404, detail="知识点不存在")
    return {"ok": True}


# ---------------------------------------------------------------- 复习
@app.get("/api/review/due")
def review_due(limit: int = Query(50, ge=1, le=200), c: Ctx = Depends(ctx)):
    return db.due_cards(c.conn, c.uid, limit=limit)


@app.get("/api/review/{card_id}/preview")
def review_preview(card_id: int, c: Ctx = Depends(ctx)):
    row = c.conn.execute(
        """SELECT c.* FROM review_cards c
           JOIN questions q ON q.id=c.question_id AND q.user_id=?
           WHERE c.id=?""",
        (c.uid, card_id),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="卡片不存在")
    return {
        "intervals": {
            str(g): days
            for g, days in review_engine.preview(
                row["ease"], row["interval"], row["repetitions"], row["lapses"]
            ).items()
        },
        "ease": row["ease"],
        "interval": row["interval"],
        "repetitions": row["repetitions"],
        "lapses": row["lapses"],
    }


@app.post("/api/review/{card_id}/grade")
def grade(card_id: int, body: GradeIn, c: Ctx = Depends(ctx)):
    due = db.grade_card(c.conn, card_id, body.grade, c.uid)
    if due is None:
        raise HTTPException(status_code=404, detail="卡片不存在")
    card = c.conn.execute(
        "SELECT ease, interval, repetitions, lapses FROM review_cards WHERE id=?",
        (card_id,),
    ).fetchone()
    preview = (
        {
            str(g): days
            for g, days in review_engine.preview(
                card["ease"], card["interval"], card["repetitions"], card["lapses"]
            ).items()
        }
        if card else {}
    )
    left = c.conn.execute(
        """SELECT COUNT(*) c FROM review_cards c2
           JOIN questions q ON q.id=c2.question_id AND q.status!='deleted'
           WHERE c2.user_id=? AND c2.due<=datetime('now','localtime') AND c2.suspended=0""",
        (c.uid,),
    ).fetchone()["c"]
    return {"ok": True, "next_due": due, "preview": preview, "remaining": left}


@app.post("/api/review/undo")
def undo_review(card_id: int | None = None, c: Ctx = Depends(ctx)):
    result = db.undo_grade(c.conn, c.uid, card_id=card_id)
    if not result:
        raise HTTPException(status_code=404, detail="没有可撤销的复习记录（仅支持 15 分钟内）")
    return {"ok": True, **result}


@app.get("/api/review/forecast")
def review_forecast(days: int = Query(14, ge=1, le=60), c: Ctx = Depends(ctx)):
    return db.forecast(c.conn, c.uid, days=days)


@app.get("/api/review/stats")
def review_stats(days: int = Query(90, ge=7, le=365), c: Ctx = Depends(ctx)):
    return db.review_stats(c.conn, c.uid, days=days)


# ---------------------------------------------------------------- 图谱 + 诊断
@app.get("/api/graph")
def graph(c: Ctx = Depends(ctx)):
    kps = db.list_kps(c.conn, c.uid)
    mastery = {p["id"]: p["mastery"] for p in diagnosis.diagnose(c.conn, c.uid)["points"]}
    nodes = [
        {
            "id": f"kp:{r['id']}",
            "kp_id": r["id"],
            "label": r["name"],
            "group": r["subject"] or "未分类",
            "count": r["qcount"],
            "mastery": mastery.get(r["id"], 0.45),
        }
        for r in kps
    ]
    rows = c.conn.execute(
        """SELECT qk1.kp_id a, qk2.kp_id b, COUNT(DISTINCT qk1.question_id) w
           FROM question_kp qk1
           JOIN question_kp qk2 ON qk2.question_id = qk1.question_id AND qk2.kp_id > qk1.kp_id
           JOIN questions q ON q.id = qk1.question_id AND q.user_id=? AND q.status!='deleted'
           GROUP BY qk1.kp_id, qk2.kp_id""",
        (c.uid,),
    ).fetchall()
    edges = [
        {"source": f"kp:{r['a']}", "target": f"kp:{r['b']}", "weight": r["w"]}
        for r in rows
    ]
    return {"nodes": nodes, "edges": edges}


@app.get("/api/diagnosis")
def diagnose(c: Ctx = Depends(ctx)):
    return diagnosis.diagnose(c.conn, c.uid)


# ---------------------------------------------------------------- 模考
@app.post("/api/exam/generate")
def exam_generate(body: ExamGenerate, c: Ctx = Depends(ctx)):
    _rate(c.conn, f"exam:{c.uid}", 30, 600, "组卷")
    return exam_mod.generate(
        c.conn, c.uid, kp_ids=body.kp_ids, n=body.n, mode=body.mode,
        time_limit_sec=body.time_limit_sec, qtypes=body.qtypes, subject=body.subject,
    )


@app.get("/api/exam/history")
def exam_history(limit: int = Query(20, ge=1, le=100), c: Ctx = Depends(ctx)):
    return db.exam_history(c.conn, c.uid, limit=limit)


@app.get("/api/exam/active")
def exam_active(c: Ctx = Depends(ctx)):
    session = db.latest_active_exam(c.conn, c.uid)
    if not session:
        return {"session": None}
    return {
        "session": session,
        "expires_at": exam_mod._expires_at(session),
        "total": session["total"],
    }


@app.get("/api/exam/{session_id}")
def exam_get(session_id: int, c: Ctx = Depends(ctx)):
    data = exam_mod.get_session(c.conn, session_id, c.uid)
    if not data:
        raise HTTPException(status_code=404, detail="考试会话不存在")
    return data


@app.post("/api/exam/submit")
def exam_submit(body: ExamSubmit, c: Ctx = Depends(ctx)):
    result = exam_mod.submit(
        c.conn, body.session_id, c.uid, body.answers,
        duration_sec=body.duration_sec, ai_grade=body.ai_grade,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="考试会话不存在")
    notify.notify_async(
        f"模考完成：{result['correct']}/{result['graded']}，得分 {result['score']}"
    )
    return result


@app.post("/api/exam/{session_id}/self-grade")
def exam_self_grade(session_id: int, body: SelfGradeIn, c: Ctx = Depends(ctx)):
    result = exam_mod.self_grade(c.conn, session_id, c.uid, body.grades)
    if result is None:
        raise HTTPException(status_code=404, detail="考试会话不存在")
    return result


# ---------------------------------------------------------------- 导出 / 注销
@app.get("/api/me/export")
def export_json(c: Ctx = Depends(ctx)):
    _rate(c.conn, f"export:{c.uid}", 10, 600, "导出")
    data = db.export_user(c.conn, c.uid)
    payload = export_mod.json_export(data)
    disposition = export_mod.content_disposition("json", str(c.user.get("username") or "user"))
    return Response(
        payload, media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": disposition},
    )


@app.get("/api/me/export/markdown")
def export_markdown(c: Ctx = Depends(ctx)):
    _rate(c.conn, f"export:{c.uid}", 10, 600, "导出")
    data = db.export_user(c.conn, c.uid)
    payload = export_mod.markdown_export(data)
    disposition = export_mod.content_disposition(
        "markdown", str(c.user.get("username") or "user")
    )
    return Response(
        payload, media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": disposition},
    )


@app.get("/api/me/export/anki")
def export_anki(c: Ctx = Depends(ctx)):
    _rate(c.conn, f"export:{c.uid}", 10, 600, "导出")
    data = db.export_user(c.conn, c.uid)
    payload = export_mod.anki_csv(data)
    disposition = export_mod.content_disposition("anki", str(c.user.get("username") or "user"))
    return Response(
        payload, media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": disposition},
    )


@app.get("/api/me/export/csv")
def export_csv(c: Ctx = Depends(ctx)):
    _rate(c.conn, f"export:{c.uid}", 10, 600, "导出")
    data = db.export_user(c.conn, c.uid)
    payload = export_mod.questions_csv(data)
    disposition = export_mod.content_disposition("csv", str(c.user.get("username") or "user"))
    return Response(
        payload, media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": disposition},
    )


@app.delete("/api/me")
def delete_account(body: DeleteAccountIn, c: Ctx = Depends(ctx)):
    if not auth.authenticate(c.conn, c.user["username"], body.password):
        raise HTTPException(status_code=401, detail="密码错误")
    if c.user.get("is_admin"):
        others = c.conn.execute(
            "SELECT COUNT(*) c FROM users WHERE is_admin=1 AND is_active=1 AND id!=?",
            (c.uid,),
        ).fetchone()["c"]
        if not others:
            raise HTTPException(
                status_code=400,
                detail="系统至少需要保留一个可用管理员，请先设置其他管理员再注销",
            )
    username = c.user["username"]
    db.delete_user_data(c.conn, c.uid)
    c.conn.execute(
        "INSERT INTO audit_logs (user_id, action, detail, ip) VALUES (NULL,?,?,?)",
        ("delete_account", f"username={username}", c.ip),
    )
    c.conn.commit()
    images.cleanup_user_dir(CFG["upload_dir"], c.uid)
    return {"ok": True}


# ---------------------------------------------------------------- 管理员
@app.get("/api/admin/stats")
def admin_stats(c: Ctx = Depends(admin_ctx)):
    conn = c.conn
    users_total = db.count_users(conn)
    users_today = conn.execute(
        "SELECT COUNT(*) c FROM users WHERE created_at>=date('now','localtime')"
    ).fetchone()["c"]
    users_7d = conn.execute(
        "SELECT COUNT(*) c FROM users WHERE created_at>=date('now','-6 days')"
    ).fetchone()["c"]
    q_total = conn.execute(
        "SELECT COUNT(*) c FROM questions WHERE status!='deleted'"
    ).fetchone()["c"]
    q_today = conn.execute(
        "SELECT COUNT(*) c FROM questions WHERE created_at>=date('now','localtime')"
    ).fetchone()["c"]
    active_7d = conn.execute(
        "SELECT COUNT(DISTINCT user_id) c FROM questions WHERE created_at>=date('now','-6 days')"
    ).fetchone()["c"]
    daily_q = conn.execute(
        """SELECT date(created_at) d, COUNT(*) c FROM questions
           WHERE created_at>=date('now','-13 days') GROUP BY d ORDER BY d"""
    ).fetchall()
    daily_u = conn.execute(
        """SELECT date(created_at) d, COUNT(*) c FROM users
           WHERE created_at>=date('now','-13 days') GROUP BY d ORDER BY d"""
    ).fetchall()
    qmap = {r["d"]: r["c"] for r in daily_q}
    umap = {r["d"]: r["c"] for r in daily_u}
    dates = sorted(set(qmap) | set(umap))
    daily = [
        {"date": d, "questions": qmap.get(d, 0), "new_users": umap.get(d, 0)}
        for d in dates
    ]
    top_users = conn.execute(
        """SELECT u.username, u.plan, COUNT(q.id) total,
                  SUM(CASE WHEN q.created_at>=date('now','-6 days') THEN 1 ELSE 0 END) last7d
           FROM users u LEFT JOIN questions q ON q.user_id=u.id AND q.status!='deleted'
           GROUP BY u.id ORDER BY total DESC LIMIT 10"""
    ).fetchall()
    engines = {
        r["e"]: r["c"]
        for r in conn.execute(
            """SELECT COALESCE(ai_engine,'vision') e, COUNT(*) c FROM questions
               WHERE created_at>=date('now','localtime') GROUP BY e"""
        ).fetchall()
    }
    usage = db.usage_summary(conn, days=14)
    return {
        "users_total": users_total,
        "users_today": users_today,
        "users_7d": users_7d,
        "active_7d": active_7d,
        "questions_total": q_total,
        "questions_today": q_today,
        "today_engines": engines,
        "daily": daily,
        "top_users": [dict(r) for r in top_users],
        "ai_usage": usage,
        "ai_available": config.ai_available(CFG),
        "settings": settings_mod.all_values(conn),
        "uptime_sec": int(time.time() - _STARTED_AT),
    }


@app.get("/api/admin/users")
def admin_users(
    q: str | None = Query(None, max_length=64),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    c: Ctx = Depends(admin_ctx),
):
    items, total = db.list_users(c.conn, q=q, limit=limit, offset=offset)
    return {"items": items, "total": total}


@app.patch("/api/admin/users/{user_id}")
def admin_patch_user(user_id: int, body: AdminUserPatch, c: Ctx = Depends(admin_ctx)):
    if user_id == c.uid:
        raise HTTPException(status_code=400, detail="不能修改自己的管理员/禁用状态")
    fields = body.model_dump(exclude_none=True)
    if not db.get_user_row(c.conn, user_id):
        raise HTTPException(status_code=404, detail="用户不存在")
    db.update_user(c.conn, user_id, **fields)
    if fields.get("is_active") == 0:
        db.bump_token_version(c.conn, user_id)
    db.audit(c.conn, user_id, "admin_update_user", str(fields), actor=c.user["username"], ip=c.ip)
    return {"ok": True, "user": db.get_user_row(c.conn, user_id)}


@app.post("/api/admin/users/{user_id}/reset-password")
def admin_reset_password(user_id: int, body: AdminResetPassword, c: Ctx = Depends(admin_ctx)):
    if not db.get_user_row(c.conn, user_id):
        raise HTTPException(status_code=404, detail="用户不存在")
    try:
        auth.admin_reset_password(c.conn, user_id, body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.audit(c.conn, user_id, "admin_reset_password", "", actor=c.user["username"], ip=c.ip)
    return {"ok": True}


@app.delete("/api/admin/users/{user_id}")
def admin_delete_user(user_id: int, c: Ctx = Depends(admin_ctx)):
    if user_id == c.uid:
        raise HTTPException(status_code=400, detail="不能删除自己")
    if not db.get_user_row(c.conn, user_id):
        raise HTTPException(status_code=404, detail="用户不存在")
    username = (db.get_user_row(c.conn, user_id) or {}).get("username")
    db.delete_user_data(c.conn, user_id)
    c.conn.execute(
        "INSERT INTO audit_logs (user_id, action, detail, ip) VALUES (NULL,?,?,?)",
        ("admin_delete_user", f"username={username}", c.ip),
    )
    c.conn.commit()
    images.cleanup_user_dir(CFG["upload_dir"], user_id)
    return {"ok": True}


@app.get("/api/admin/settings")
def admin_get_settings(c: Ctx = Depends(admin_ctx)):
    return {"values": settings_mod.all_values(c.conn)}


@app.put("/api/admin/settings")
def admin_put_settings(body: AdminSettingsIn, c: Ctx = Depends(admin_ctx)):
    updated, errors = settings_mod.set_many(c.conn, body.values)
    db.audit(c.conn, c.uid, "admin_update_settings", str(body.values)[:1000],
             actor=c.user["username"], ip=c.ip)
    return {"ok": not errors, "updated": updated, "errors": errors,
            "values": settings_mod.all_values(c.conn)}


@app.get("/api/admin/audit")
def admin_audit(limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                c: Ctx = Depends(admin_ctx)):
    return {"items": db.list_audit(c.conn, limit=limit, offset=offset)}


@app.get("/api/admin/usage")
def admin_usage(days: int = Query(14, ge=1, le=90), user_id: int | None = None,
                c: Ctx = Depends(admin_ctx)):
    return db.usage_summary(c.conn, user_id=user_id, days=days)


# ---------------------------------------------------------------- 静态前端
def _cached(path: Path, media_type: str | None = None):
    return FileResponse(
        str(path), media_type=media_type,
        headers={"Cache-Control": "public, max-age=604800, immutable"},
    )


@app.get("/static/{path:path}")
def static_file(path: str):
    target = (FRONTEND_DIR / path).resolve()
    try:
        target.relative_to(FRONTEND_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    # index.html / sw.js 必须拿最新的；其余静态资源可长期缓存
    if target.name in ("sw.js", "index.html"):
        return FileResponse(str(target), headers={"Cache-Control": "no-cache"})
    return _cached(target)


@app.get("/")
def index():
    path = FRONTEND_DIR / "index.html"
    if not path.exists():
        raise HTTPException(status_code=500, detail="前端资源缺失")
    return FileResponse(str(path), media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})


@app.get("/sw.js")
def service_worker():
    path = FRONTEND_DIR / "sw.js"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(str(path), media_type="application/javascript; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
def manifest():
    path = FRONTEND_DIR / "manifest.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(str(path), media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
def favicon():
    path = FRONTEND_DIR / "favicon.ico"
    if path.exists():
        return _cached(path, "image/x-icon")
    return Response(status_code=204)


@app.get("/robots.txt")
def robots():
    return Response("User-agent: *\nDisallow: /api/\n", media_type="text/plain")


@app.get("/terms")
@app.get("/privacy")
def legal_pages(request: Request):
    name = "terms.html" if request.url.path == "/terms" else "privacy.html"
    path = FRONTEND_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(str(path), media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    import socket

    import uvicorn

    host = os.environ.get("EXAM_HOST", "0.0.0.0")
    port = int(os.environ.get("EXAM_PORT", "8000"))
    ip = "127.0.0.1"
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
    except OSError:
        pass
    print()
    print(f"  本机访问:   http://127.0.0.1:{port}")
    print(f"  局域网访问: http://{ip}:{port}  (手机连同一 WiFi)")
    print("  提示: 0.0.0.0 是监听地址，不能直接粘贴到浏览器地址栏")
    print()
    uvicorn.run(app, host=host, port=port)
