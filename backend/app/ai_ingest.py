"""AI 录入微服务：图片/文本 -> 结构化题目（支持一图多题）-> 落库。

降本与容错：
  1. sha256 去重缓存命中 → 0 成本直接复用历史解析结果；
  2. 本地 OCR 预筛（RapidOCR）：纯文字题 → 只调便宜文本模型（约视觉模型 1/10 成本）；
  3. 低置信度 / 含公式 → 视觉大模型（质量兜底）；
  4. **未配置 API Key 时不报错**：自动降级为「人工草稿」（题干保留 OCR/原文），
     应用仍可用，配置密钥后即可开启自动识别；
  5. 调用带超时与指数退避重试；记录 token 用量与估算成本，供后台成本看板。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from pathlib import Path

from . import config, db, local_ocr, prompts

MAX_QUESTIONS_PER_IMAGE = 10


class AIError(RuntimeError):
    """AI 服务错误（对外可读，不含密钥）。"""


# ---------------------------------------------------------------- 客户端
def _client(cfg):
    if not config.ai_configured(cfg):
        raise AIError("未配置 AI 密钥")
    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover
        raise AIError("缺少 openai 依赖，请执行 pip install -r backend/requirements.txt") from exc
    return OpenAI(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        timeout=float(cfg.get("ai_timeout", 90)),
        max_retries=0,
    )


def _usage_of(resp) -> tuple[int, int]:
    usage = getattr(resp, "usage", None)
    if not usage:
        return 0, 0
    return int(getattr(usage, "prompt_tokens", 0) or 0), int(
        getattr(usage, "completion_tokens", 0) or 0
    )


def _retryable(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(exc, "http_status", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    if status is None:
        return True  # 网络超时 / 连接错误 → 可重试
    return status == 429 or status >= 500


def _chat(cfg, model: str, messages, temperature=0.2, json_mode=True):
    """带重试的 chat 调用；返回 (content_text, usage)。"""
    client = _client(cfg)
    retries = int(cfg.get("ai_retries", 2))
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            kwargs = dict(model=model, messages=messages, temperature=temperature)
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            try:
                resp = client.chat.completions.create(**kwargs)
            except Exception as exc:
                # 某些兼容接口不支持 response_format：去掉后重试一次
                if json_mode and not _retryable(exc):
                    kwargs.pop("response_format", None)
                    resp = client.chat.completions.create(**kwargs)
                else:
                    raise
            content = (resp.choices[0].message.content or "").strip()
            pt, ct = _usage_of(resp)
            return content, (pt, ct)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt >= retries or not _retryable(exc):
                break
            time.sleep(min(6.0, 1.2 * (2 ** attempt)))
    raise AIError(_explain_error(last_exc, model))


def _explain_error(exc: Exception | None, model: str) -> str:
    """把上游错误翻译成可执行的中文提示（不泄露密钥）。"""
    if exc is None:
        return "模型调用失败：未知错误"
    status = getattr(exc, "status_code", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    text = str(exc)
    low = text.lower()
    if status == 404 or "model_not_found" in low or "model not exist" in low:
        return (
            f"模型“{model}”不存在或未开通。请检查 EXAM_VISION_MODEL / "
            "EXAM_TEXT_MODEL 是否与服务商控制台中的模型 ID 完全一致；"
            "可运行 python tools/check_ai.py 查看当前 Key 可用的模型列表。"
        )
    if status in (401, 403) or "invalid_api_key" in low or "unauthorized" in low:
        return "鉴权失败：请检查 EXAM_API_KEY 是否有效、是否有该模型的调用权限。"
    if status == 429 or "rate" in low or "quota" in low or "limit" in low:
        return "模型限流或额度不足：请稍后重试，或到服务商控制台检查额度/并发限制。"
    return f"模型调用失败：{text[:180]}"


# ---------------------------------------------------------------- JSON 解析
def parse_json_loose(content: str):
    """容忍模型把 JSON 包在 ```json 围栏或前后说明文字里。"""
    text = (content or "").strip()
    if not text:
        raise AIError("模型返回为空")
    if "```" in text:
        for part in reversed(text.split("```")):
            part = part.strip()
            if part.lower().startswith("json"):
                part = part[4:].strip()
            if part.startswith("{") or part.startswith("["):
                text = part
                break
    start_brace, start_bracket = text.find("{"), text.find("[")
    if start_brace < 0 and start_bracket < 0:
        raise AIError("模型未返回 JSON")
    if start_brace >= 0 and (start_bracket < 0 or start_brace < start_bracket):
        end = text.rfind("}")
        text = text[start_brace:end + 1]
    else:
        end = text.rfind("]")
        text = text[start_bracket:end + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 常见瑕疵：尾逗号、注释式说明
        cleaned = re.sub(r",\s*([}\]])", r"\1", text)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise AIError(f"模型返回的 JSON 无法解析：{exc.msg}") from exc


def _as_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        return [s.strip() for s in re.split(r"[，,、;；]", value) if s.strip()]
    return []


def normalize_questions(parsed) -> list[dict]:
    """把模型返回统一成题目列表（兼容单题 / 多题 / 纯数组三种形态）。"""
    if isinstance(parsed, list):
        raw = parsed
        base_subject = ""
    elif isinstance(parsed, dict):
        if isinstance(parsed.get("questions"), list):
            raw = parsed["questions"]
        elif parsed.get("stem"):
            raw = [parsed]
        else:
            raw = []
        base_subject = str(parsed.get("subject") or "").strip()
    else:
        raw = []
        base_subject = ""

    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        stem = str(item.get("stem") or item.get("markdown") or "").strip()
        if not stem:
            continue
        qtype = str(item.get("qtype") or "essay").lower()
        if qtype not in ("choice", "fill", "essay"):
            qtype = "essay"
        try:
            difficulty = int(item.get("difficulty") or 3)
        except (TypeError, ValueError):
            difficulty = 3
        difficulty = max(1, min(5, difficulty))
        options = [str(o) for o in _as_list(item.get("options")) if str(o).strip()]
        cards = []
        for c in item.get("sr_cards") or []:
            if isinstance(c, dict) and str(c.get("q") or "").strip():
                cards.append({"q": str(c["q"]).strip(), "a": str(c.get("a") or "").strip()})
            elif isinstance(c, str) and c.strip():
                cards.append({"q": c.strip(), "a": ""})
        out.append(
            {
                "subject": str(item.get("subject") or base_subject or "未分类").strip(),
                "qtype": qtype,
                "stem": stem,
                "options": options,
                "answer": str(item.get("answer") or "").strip(),
                "analysis": str(item.get("analysis") or "").strip(),
                "difficulty": difficulty,
                "knowledge_points": [str(k).strip() for k in _as_list(item.get("knowledge_points")) if str(k).strip()],
                "sr_cards": cards[:5],
            }
        )
        if len(out) >= MAX_QUESTIONS_PER_IMAGE:
            break
    return out


# ---------------------------------------------------------------- 成本
def _record_usage(conn, user_id, kind, engine, model, pt, ct, cfg):
    cost = (pt / 1000.0) * float(cfg.get("price_in_per_1k", 0.002)) + (
        ct / 1000.0
    ) * float(cfg.get("price_out_per_1k", 0.006))
    db.add_ai_usage(conn, user_id, kind, engine, model, pt, ct, round(cost, 6))


def _content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def chat_json(cfg, model: str, prompt: str, temperature: float = 0.2):
    """公开的文本 JSON 调用（供举一反三等模块复用）。返回 (parsed, usage)。"""
    content, usage = _chat(
        cfg, model, [{"role": "user", "content": prompt}], temperature=temperature
    )
    return parse_json_loose(content), usage


# ---------------------------------------------------------------- 手工降级
def manual_question(text: str = "", note: str = "") -> dict:
    stem = (text or "").strip() or "【待补充题干】请对照图片手动录入这道题。"
    return {
        "subject": "未分类",
        "qtype": "essay",
        "stem": stem,
        "options": [],
        "answer": "",
        "analysis": note,
        "difficulty": 3,
        "knowledge_points": ["待归类"],
        "sr_cards": [],
    }


def mock_questions(text: str = "") -> list[dict]:
    """测试 / 演示用的确定性假模型（EXAM_AI_MODE=mock）。"""
    stem = (text or "").strip() or "示例题目：1 + 1 = ?"
    return [
        {
            "subject": "数学",
            "qtype": "fill",
            "stem": stem,
            "options": [],
            "answer": "42",
            "analysis": "示例解析（mock 模式生成，仅用于演示与测试）。",
            "difficulty": 3,
            "knowledge_points": ["示例知识点"],
            "sr_cards": [{"q": stem[:60], "a": "42"}],
        }
    ]


# ---------------------------------------------------------------- 图片录入
def _vision_questions(cfg, image_path: str, prompt: str) -> list[dict]:
    img = Path(image_path)
    b64 = base64.b64encode(img.read_bytes()).decode("utf-8")
    mime = "jpeg" if img.suffix.lower() in (".jpg", ".jpeg") else img.suffix.lstrip(".").lower() or "png"
    data_url = f"data:image/{mime};base64,{b64}"
    content, usage = _chat(
        cfg,
        cfg["model"],
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        temperature=0.15,
    )
    return normalize_questions(parse_json_loose(content)), usage


def _text_questions(cfg, text: str) -> tuple[list[dict], tuple[int, int]]:
    content, usage = _chat(
        cfg,
        cfg.get("text_model", cfg["model"]),
        [{"role": "user", "content": prompts.render(prompts.TEXT_PROMPT, text=text)}],
        temperature=0.2,
    )
    return normalize_questions(parse_json_loose(content)), usage


def process_image(conn, image_path: str, user_id: int, cfg: dict | None = None) -> dict:
    """识别一张图片并入库。返回 {questions, count, source, warning, ocr_reason}。"""
    cfg = cfg or config.get_config()
    data = Path(image_path).read_bytes()
    content_hash = _content_hash(data)
    warnings: list[str] = []

    # 1) 去重缓存命中：0 成本
    cached = db.get_cached_parse(conn, content_hash)
    if cached:
        questions = normalize_questions(cached)
        if questions:
            ids = [
                db.save_question(conn, q, user_id, source_type="image",
                                 image_path=image_path, ai_engine="cache")
                for q in questions
            ]
            return {
                "questions": [{"question_id": i, "parsed": q} for i, q in zip(ids, questions)],
                "count": len(ids),
                "source": "cache",
                "warning": None,
                "ocr_reason": None,
            }

    # 2) 本地 OCR 预筛
    ocr = None
    if cfg.get("local_ocr", "auto") != "off" and local_ocr.available():
        ocr = local_ocr.extract(image_path)
    ocr_text = (ocr or {}).get("text", "") if ocr else ""

    # 3) 选择识别通道
    parsed: list[dict] = []
    engine = "manual"
    warning = None
    if config.mock_ai_enabled(cfg):
        parsed = mock_questions(ocr_text or "示例题目：1 + 1 = ?")
        engine = "mock"
    elif not config.ai_available(cfg):
        parsed = [manual_question(ocr_text, "未配置 AI 密钥，已保存为人工草稿。")]
        warning = "未配置 AI 密钥，图片已保存为人工草稿；到「设置 → AI 服务」配置后即可自动识别。"
    else:
        use_vision, reason = local_ocr.should_use_vision(
            ocr, cfg.get("local_ocr_min_conf", 0.85)
        )
        try:
            if use_vision:
                parsed, usage = _vision_questions(cfg, image_path, prompts.INGEST_PROMPT)
                engine = "vision"
                model = cfg["model"]
            else:
                parsed, usage = _text_questions(cfg, ocr_text)
                engine = "local_ocr"
                model = cfg.get("text_model", cfg["model"])
            _record_usage(conn, user_id, "ingest", engine, model, *usage, cfg)
        except AIError as exc:
            if ocr_text.strip():
                parsed = [manual_question(ocr_text, f"AI 识别失败：{exc}")]
                warning = f"AI 识别失败（{exc}），已用本地 OCR 文本保存草稿，可手动补充。"
            else:
                raise
        if not parsed:
            parsed = [manual_question(ocr_text, "模型未识别到题目。")]
            warning = "模型未识别到清晰题目，已建草稿，请手动补充。"
            engine = "manual"

    if engine in ("vision", "local_ocr", "mock"):
        db.save_cache(conn, content_hash, {"questions": parsed}, engine)

    ids = [
        db.save_question(conn, q, user_id, source_type="image",
                         image_path=image_path, ai_engine=engine)
        for q in parsed
    ]
    return {
        "questions": [{"question_id": i, "parsed": q} for i, q in zip(ids, parsed)],
        "count": len(ids),
        "source": engine,
        "warning": warning,
        "ocr_reason": None if engine != "vision" else "auto_route",
    }


# ---------------------------------------------------------------- 文本录入
def process_text(conn, text: str, user_id: int, cfg: dict | None = None) -> dict:
    cfg = cfg or config.get_config()
    text = (text or "").strip()
    if not text:
        raise AIError("内容为空")
    max_chars = int(cfg.get("max_text_chars", 12000))
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars]
    content_hash = _content_hash(" ".join(text.split()).encode("utf-8"))

    cached = db.get_cached_parse(conn, content_hash)
    if cached:
        questions = normalize_questions(cached)
        if questions:
            ids = [
                db.save_question(conn, q, user_id, source_type="text", ai_engine="cache")
                for q in questions
            ]
            return {
                "questions": [{"question_id": i, "parsed": q} for i, q in zip(ids, questions)],
                "count": len(ids),
                "source": "cache",
                "warning": "内容过长已截断" if truncated else None,
            }

    warning = "内容过长，仅处理前 %d 字" % max_chars if truncated else None
    if config.mock_ai_enabled(cfg):
        parsed = mock_questions(text)
        engine = "mock"
    elif not config.ai_available(cfg):
        parsed = [manual_question(text, "未配置 AI 密钥，已保存为人工草稿。")]
        engine = "manual"
        warning = warning or "未配置 AI 密钥，已保存为人工草稿；配置后即可自动结构化。"
    else:
        try:
            parsed, usage = _text_questions(cfg, text)
            engine = "text"
            _record_usage(conn, user_id, "ingest", engine,
                          cfg.get("text_model", cfg["model"]), *usage, cfg)
        except AIError as exc:
            parsed = [manual_question(text, f"AI 整理失败：{exc}")]
            engine = "manual"
            warning = f"AI 整理失败（{exc}），已原文保存为草稿。"
        if not parsed:
            parsed = [manual_question(text, "模型未识别到题目。")]
            warning = "模型未识别到题目，已原文保存为草稿。"
            engine = "manual"

    if engine in ("text", "local_ocr", "mock"):
        db.save_cache(conn, content_hash, {"questions": parsed}, engine)

    ids = [
        db.save_question(conn, q, user_id, source_type="text", ai_engine=engine)
        for q in parsed
    ]
    return {
        "questions": [{"question_id": i, "parsed": q} for i, q in zip(ids, parsed)],
        "count": len(ids),
        "source": engine,
        "warning": warning,
    }


# ---------------------------------------------------------------- 主观题批改
def grade_essay(conn, user_id: int, question: dict, response: str,
                cfg: dict | None = None) -> dict | None:
    """AI 批改主观题。未配置 AI 时返回 None（由前端让用户自评）。"""
    cfg = cfg or config.get_config()
    response = (response or "").strip()
    if not response:
        return {"score": 0.0, "verdict": "空答", "feedback": "未作答。", "missing_points": []}
    if config.mock_ai_enabled(cfg):
        return {"score": 0.6, "verdict": "部分正确", "feedback": "mock 模式评分。",
                "missing_points": []}
    if not config.ai_available(cfg):
        return None
    prompt = prompts.render(
        prompts.ESSAY_GRADE_PROMPT,
        stem=question.get("stem", ""),
        answer=question.get("answer", ""),
        analysis=question.get("analysis", ""),
        response=response,
    )
    try:
        content, usage = _chat(
            cfg, cfg.get("text_model", cfg["model"]),
            [{"role": "user", "content": prompt}], temperature=0.1,
        )
        _record_usage(conn, user_id, "grade", "text",
                      cfg.get("text_model", cfg["model"]), *usage, cfg)
        data = parse_json_loose(content)
        score = data.get("score", 0)
        try:
            score = max(0.0, min(1.0, float(score)))
        except (TypeError, ValueError):
            score = 0.0
        return {
            "score": score,
            "verdict": str(data.get("verdict") or ""),
            "feedback": str(data.get("feedback") or ""),
            "missing_points": [str(x) for x in _as_list(data.get("missing_points"))][:5],
        }
    except AIError:
        return None
