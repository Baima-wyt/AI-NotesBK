"""知识点掌握度建模、薄弱点诊断与预测分。

掌握度（0~1）综合：
  - 复习回忆成功率（grade>=3 占比，带 Laplace 平滑，避免小样本虚高）；
  - 难度因子 ease（越高越稳）；
  - 遗忘次数惩罚（lapses）；
  - 长期未复习的时间衰减；
  - 模考/练习在对应知识点上的正确率（有足够样本时按 30% 权重融合）。

未复习过的知识点给保守默认值，并标为「待测」，不虚抬预测分。
"""
from __future__ import annotations

import math
from datetime import datetime

from . import db


def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def _days_since(ts: str | None) -> float:
    if not ts:
        return 999.0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(str(ts)[:19], fmt)
            return max(0.0, (datetime.now() - dt).total_seconds() / 86400.0)
        except ValueError:
            continue
    return 999.0


def _kp_mastery(conn, kp_id: int, user_id: int) -> dict:
    cards = conn.execute(
        "SELECT id, ease, lapses, repetitions, last_reviewed, due FROM review_cards "
        "WHERE kp_id=? AND user_id=? AND suspended=0",
        (kp_id, user_id),
    ).fetchall()
    qcount = conn.execute(
        """SELECT COUNT(*) c FROM question_kp qk
           JOIN questions q ON q.id = qk.question_id AND q.user_id=? AND q.status!='deleted'
           WHERE qk.kp_id=?""",
        (user_id, kp_id),
    ).fetchone()["c"]

    if not cards:
        return {
            "mastery": 0.45, "reviews": 0, "lapses": 0, "qcount": qcount,
            "status": "untested", "exam_acc": None, "exam_n": 0,
        }

    card_ids = [c["id"] for c in cards]
    placeholders = ",".join("?" * len(card_ids))
    logs = conn.execute(
        f"SELECT grade FROM review_logs WHERE card_id IN ({placeholders})", card_ids
    ).fetchall()
    reviews = len(logs)
    total_lapses = sum(int(c["lapses"] or 0) for c in cards)
    avg_ease = sum(float(c["ease"] or 2.5) for c in cards) / len(cards)

    # 模考表现（有 3 题以上样本才融合）
    exam = conn.execute(
        """SELECT COUNT(*) n, COALESCE(SUM(ei.correct),0) ok
           FROM exam_items ei
           JOIN questions q ON q.id=ei.question_id AND q.user_id=?
           JOIN question_kp qk ON qk.question_id=q.id AND qk.kp_id=?
           JOIN exam_sessions es ON es.id=ei.session_id AND es.status='submitted'
           WHERE ei.pending=0""",
        (user_id, kp_id),
    ).fetchone()
    exam_n = int(exam["n"] or 0)
    exam_acc = (float(exam["ok"]) / exam_n) if exam_n else None

    if reviews == 0:
        base = 0.4 + 0.08 * _clamp((avg_ease - 1.3) / 1.2)
        if exam_acc is not None:
            base = 0.5 * base + 0.5 * exam_acc
        return {
            "mastery": _clamp(base), "reviews": 0, "lapses": total_lapses,
            "qcount": qcount, "status": "new", "exam_acc": exam_acc, "exam_n": exam_n,
        }

    success = sum(1 for r in logs if int(r["grade"]) >= 3)
    retention = (success + 1.0) / (reviews + 2.0)
    ease_factor = _clamp(avg_ease / 2.5, 0.55, 1.15)
    lapse_penalty = min(total_lapses * 0.035, 0.25)
    newest = max((c["last_reviewed"] or "" for c in cards), default="")
    decay = math.exp(-_days_since(newest) / 120.0) if newest else 1.0
    srs = retention * (0.65 + 0.35 * ease_factor) - lapse_penalty
    srs = _clamp(srs * (0.85 + 0.15 * decay))

    if exam_acc is not None and exam_n >= 3:
        mastery = 0.7 * srs + 0.3 * exam_acc
    elif exam_acc is not None:
        mastery = 0.85 * srs + 0.15 * exam_acc
    else:
        mastery = srs

    if mastery >= 0.8:
        status = "mastered"
    elif mastery >= 0.6:
        status = "ok"
    else:
        status = "weak"
    return {
        "mastery": _clamp(mastery), "reviews": reviews, "lapses": total_lapses,
        "qcount": qcount, "status": status, "exam_acc": exam_acc, "exam_n": exam_n,
    }


def diagnose(conn, user_id: int) -> dict:
    rows = conn.execute(
        """SELECT k.id, k.name, s.name as subject,
                  (SELECT COUNT(*) FROM question_kp qk
                   JOIN questions q ON q.id=qk.question_id AND q.status!='deleted'
                   WHERE qk.kp_id=k.id) qcount
           FROM knowledge_points k
           LEFT JOIN subjects s ON s.id = k.subject_id
           WHERE k.user_id=?
           ORDER BY k.name""",
        (user_id,),
    ).fetchall()

    points = []
    for r in rows:
        m = _kp_mastery(conn, r["id"], user_id)
        points.append(
            {
                "id": r["id"],
                "name": r["name"],
                "subject": r["subject"] or "未分类",
                "mastery": round(m["mastery"], 3),
                "reviews": m["reviews"],
                "lapses": m["lapses"],
                "qcount": m["qcount"],
                "status": m["status"],
                "exam_acc": round(m["exam_acc"], 3) if m["exam_acc"] is not None else None,
                "exam_n": m["exam_n"],
            }
        )

    # 薄弱点：掌握度 < 0.7，按「重要性（题量）× 缺口」排序
    weak = [p for p in points if p["mastery"] < 0.7 and p["qcount"] > 0]
    for p in weak:
        p["priority"] = round((1 - p["mastery"]) * math.log1p(p["qcount"]), 3)
    weak.sort(key=lambda x: (-x["priority"], x["mastery"]))

    total_q = sum(p["qcount"] for p in points) or 1
    weighted = sum(p["mastery"] * p["qcount"] for p in points) / total_q
    predicted = round(weighted * 100, 1)
    untouched = [
        p for p in points if p["status"] in ("untested", "new") and p["qcount"] > 0
    ]
    reviewed_points = [p for p in points if p["reviews"] > 0]

    # 各科目掌握度
    by_subject: dict[str, dict] = {}
    for p in points:
        s = p["subject"]
        bucket = by_subject.setdefault(s, {"sum": 0.0, "q": 0, "points": 0, "weak": 0})
        bucket["sum"] += p["mastery"] * p["qcount"]
        bucket["q"] += p["qcount"]
        bucket["points"] += 1
        bucket["weak"] += 1 if p["mastery"] < 0.6 else 0
    subjects = sorted(
        [
            {
                "subject": s,
                "mastery": round(v["sum"] / v["q"], 3) if v["q"] else 0.0,
                "qcount": v["q"],
                "points": v["points"],
                "weak": v["weak"],
            }
            for s, v in by_subject.items()
        ],
        key=lambda x: -x["qcount"],
    )

    recommendations = []
    for p in weak[:3]:
        recommendations.append(
            f"「{p['name']}」掌握度 {round(p['mastery'] * 100)}%，有 {p['qcount']} 道题，建议优先复习。"
        )
    if untouched:
        recommendations.append(
            f"有 {len(untouched)} 个知识点尚未复习，先从「{untouched[0]['name']}」开始建立记忆。"
        )
    if not points:
        recommendations.append("还没有知识点数据，先去「录入」上传几道题吧。")

    return {
        "points": points,
        "weak_points": weak[:20],
        "predicted_score": predicted,
        "subjects": subjects,
        "total_kp": len(points),
        "reviewed_kp": len(reviewed_points),
        "untested_kp": len(untouched),
        "coverage": round(len(reviewed_points) / len(points), 3) if points else 0.0,
        "avg_mastery": round(
            sum(p["mastery"] for p in points) / len(points), 3
        ) if points else 0.0,
        "recommendations": recommendations[:3],
    }
