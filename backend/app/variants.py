"""举一反三引擎：检索优先 + LLM 生成 + 跨用户缓存。

成本策略：
  1. 先从用户自己的题库检索同知识点的旧题（免费，质量最可信）；
  2. 数量不足再调便宜文本模型生成；
  3. 生成结果按题面 hash 存入跨用户缓存——同一道题全平台只生成一次。
"""
from __future__ import annotations

import hashlib

from . import ai_ingest as ai, config, db, prompts


def _qhash(stem: str) -> str:
    return hashlib.sha256(" ".join((stem or "").split()).encode("utf-8")).hexdigest()


def retrieve_from_bank(conn, user_id: int, question: dict, exclude_ids: set, limit: int = 3):
    """从该用户题库中检索同知识点的其他题目（免费，质量最可信）。"""
    kp_rows = conn.execute(
        "SELECT kp_id FROM question_kp WHERE question_id=?", (question["id"],)
    ).fetchall()
    kp_ids = [r["kp_id"] for r in kp_rows]
    if not kp_ids:
        return []
    ph = ",".join("?" * len(kp_ids))
    ex = list(exclude_ids) or [0]
    rows = conn.execute(
        f"""SELECT DISTINCT q.id FROM questions q
            JOIN question_kp qk ON qk.question_id = q.id AND qk.kp_id IN ({ph})
            WHERE q.user_id=? AND q.status!='deleted'
              AND q.id NOT IN ({','.join('?' * len(ex))})
            ORDER BY q.created_at DESC LIMIT ?""",
        kp_ids + [user_id] + ex + [limit],
    ).fetchall()
    out = []
    for r in rows:
        q = db.get_question(conn, r["id"], user_id)
        if q:
            out.append(q)
    return out


def _mock_variants(question: dict, n: int) -> list[dict]:
    out = []
    for i in range(n):
        out.append(
            {
                "qtype": question.get("qtype") or "essay",
                "stem": f"【变式 {i + 1}】基于「{(question.get('stem') or '')[:24]}…」的同知识点练习（mock）",
                "options": [],
                "answer": "示例答案",
                "analysis": "mock 模式生成的变式题，仅用于演示与测试。",
                "difficulty": 3,
            }
        )
    return out


def generate_with_llm(conn, user_id: int, question: dict, n: int):
    """LLM 生成 n 道变式（带跨用户缓存）。返回 (variants, from_cache)。"""
    cfg = config.get_config()
    key = _qhash(question.get("stem") or "")
    cached = db.get_variants_cache(conn, key)
    if cached:
        return cached[:n], True

    if config.mock_ai_enabled(cfg):
        return _mock_variants(question, n), False
    if not config.ai_available(cfg):
        raise ai.AIError("未配置 AI 密钥，无法生成变式题")

    prompt = prompts.render(
        prompts.VARIANTS_PROMPT,
        n=n,
        stem=question.get("stem") or "",
        answer=question.get("answer") or "略",
        analysis=question.get("analysis") or "略",
        kps="、".join(question.get("knowledge_points") or []) or "未标注",
    )
    parsed, usage = ai.chat_json(cfg, cfg.get("text_model", cfg["model"]), prompt, temperature=0.8)
    ai._record_usage(conn, user_id, "variants", "text",
                     cfg.get("text_model", cfg["model"]), *usage, cfg)
    variants = [
        v for v in (parsed.get("variants") or [])
        if isinstance(v, dict) and str(v.get("stem") or "").strip()
    ]
    for v in variants:
        v["qtype"] = str(v.get("qtype") or "essay").lower()
        if v["qtype"] not in ("choice", "fill", "essay"):
            v["qtype"] = "essay"
        v["options"] = [str(o) for o in (v.get("options") or []) if str(o).strip()]
        try:
            v["difficulty"] = max(1, min(5, int(v.get("difficulty") or 3)))
        except (TypeError, ValueError):
            v["difficulty"] = 3
    if variants:
        db.save_variants_cache(conn, key, variants, "llm")
    return variants[:n], False
