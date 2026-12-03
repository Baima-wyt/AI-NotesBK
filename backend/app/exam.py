"""智能组卷 / 模拟考：按薄弱知识点优先出题，限时作答，自动批改 + 主观题自评。

设计要点：
  - 组卷时就把题目写入 exam_items（顺序固定），因此可断点续考、可幂等交卷；
  - 选择题/填空题自动批改；主观题先标记 pending，交卷后由用户自评或 AI 批改；
  - 交卷重复提交返回同一结果（不会重复累加），避免双击/断网重试造成脏数据。
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta

from . import ai_ingest, config, db
from . import diagnosis as diag

MAX_EXAM_N = 100


# ---------------------------------------------------------------- 判分
_PUNCT = " \t\r\n，,。．.；;：:！!？?\"'“”‘’（）()[]【】<>《》$\\"


def _normalize(s) -> str:
    text = str(s or "")
    return (
        text.strip()
        .strip(_PUNCT)
        .replace("$", "")
        .replace(" ", "")
        .replace("\u3000", "")
        .lower()
    )


def _letters(s: str) -> str:
    """从 "A" / "A. xxx" / "答案：AB" / "CA" 中提取选项字母（支持多选）。"""
    import re

    text = str(s or "").strip()
    # 纯字母作答（最多 6 个字母 + 分隔符），如 "AC" / "A,C" / "A C"
    if text and len(text) <= 12 and re.fullmatch(r"[A-Ha-h][A-Ha-h\s,，、/;；]*", text):
        return "".join(dict.fromkeys(ch.upper() for ch in text if ch.isalpha()))
    found = re.findall(r"(?<![A-Za-z])([A-Ha-h])", text)
    return "".join(dict.fromkeys(x.upper() for x in found))


def _numbers(s: str) -> list[float]:
    import re

    out = []
    for m in re.findall(r"-?\d+(?:\.\d+)?", str(s or "")):
        try:
            out.append(float(m))
        except ValueError:
            pass
    return out


def _alternatives(answer: str) -> list[str]:
    import re

    parts = re.split(r"(?:\s*\|\s*|；|;|\s或\s|\s或者\s)", str(answer or ""))
    return [p for p in (x.strip() for x in parts) if p]


def _check(q, selected) -> bool:
    """自动判分（选择题 / 填空题）。主观题仅做严格等价匹配。"""
    if selected is None or str(selected).strip() == "":
        return False
    ans = str(q.get("answer") or "").strip()
    if not ans:
        return False

    qtype = (q.get("qtype") or "essay").lower()
    options = q.get("options") or []

    if qtype == "choice":
        corr = _letters(ans)
        sel = _letters(selected)
        if corr and sel and set(sel) == set(corr):
            return True
        # 答案直接写选项文本：比较文本
        if _normalize(selected) == _normalize(ans):
            return True
        for opt in options:
            if _normalize(opt) == _normalize(selected) and _normalize(opt) == _normalize(ans):
                return True
        # 答案形如 "A. 1" 而学生只给 "1"
        if corr and sel and len(sel) == 1:
            for opt in options:
                if _letters(str(opt)) == corr and _normalize(opt).endswith(_normalize(selected)):
                    return True
        return False

    sel_n = _normalize(selected)
    for alt in _alternatives(ans) or [ans]:
        if sel_n == _normalize(alt):
            return True
    # 数值题容差
    a_nums, s_nums = _numbers(ans), _numbers(selected)
    if a_nums and s_nums and len(a_nums) == len(s_nums):
        if all(abs(a - b) <= max(1e-6, abs(a) * 1e-4) for a, b in zip(a_nums, s_nums)):
            return True
    return False


def _is_subjective(q) -> bool:
    return (q.get("qtype") or "essay").lower() == "essay"


# ---------------------------------------------------------------- 组卷
def generate(conn, user_id, kp_ids=None, n=10, mode="weak", time_limit_sec=None,
             qtypes=None, subject=None):
    """mode: weak（薄弱点优先）/ all（全库随机）/ wrong（历史错题）/ starred（收藏）。"""
    n = max(1, min(MAX_EXAM_N, int(n or 10)))
    cfg = config.get_config()

    where = ["q.user_id=?", "q.status!='deleted'"]
    args: list = [user_id]
    if subject:
        where.append("s.name=?")
        args.append(subject)

    if kp_ids:
        ph = ",".join("?" * len(kp_ids))
        where.append(f"q.id IN (SELECT question_id FROM question_kp WHERE kp_id IN ({ph}))")
        args.extend(int(k) for k in kp_ids)
    elif mode == "weak":
        d = diag.diagnose(conn, user_id)
        weak_ids = [p["id"] for p in d["weak_points"]]
        if weak_ids:
            ph = ",".join("?" * len(weak_ids))
            where.append(
                f"q.id IN (SELECT question_id FROM question_kp WHERE kp_id IN ({ph}))"
            )
            args.extend(weak_ids)
    elif mode == "wrong":
        where.append(
            """q.id IN (SELECT ei.question_id FROM exam_items ei
                        JOIN exam_sessions es ON es.id=ei.session_id
                        WHERE es.user_id=? AND ei.correct=0 AND ei.pending=0)"""
        )
        args.append(user_id)
    elif mode == "starred":
        where.append("q.starred=1")

    if qtypes:
        kinds = [k for k in qtypes if k in ("choice", "fill", "essay")]
        if kinds:
            where.append(f"q.qtype IN ({','.join('?' * len(kinds))})")
            args.extend(kinds)

    sql = f"""SELECT DISTINCT q.id FROM questions q
              LEFT JOIN subjects s ON s.id=q.subject_id
              WHERE {' AND '.join(where)}"""
    ids = [r["id"] for r in conn.execute(sql, args).fetchall()]

    if not ids and mode == "weak":
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM questions WHERE user_id=? AND status!='deleted'", (user_id,)
        ).fetchall()]
    if len(ids) > n:
        ids = random.sample(ids, n)
    else:
        random.shuffle(ids)

    if time_limit_sec is None:
        time_limit_sec = min(3600, n * 120)
    time_limit_sec = max(0, min(7200, int(time_limit_sec or 0)))

    questions = []
    valid_ids = []
    for qid in ids:
        q = db.get_question(conn, qid, user_id)
        if not q:
            continue
        valid_ids.append(qid)
        questions.append(
            {
                "id": q["id"],
                "qtype": q["qtype"],
                "stem": q["stem"],
                "options": q["options"],
                "difficulty": q["difficulty"],
                "knowledge_points": q["knowledge_points"],
                "image_path": q.get("image_path"),
            }
        )

    sid = db.create_exam_session(conn, user_id, mode, kp_ids or [], valid_ids, time_limit_sec)
    expires_at = None
    if time_limit_sec:
        expires_at = (datetime.now() + timedelta(seconds=time_limit_sec)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    return {
        "session_id": sid,
        "questions": questions,
        "total": len(questions),
        "time_limit_sec": time_limit_sec,
        "expires_at": expires_at,
        "mode": mode,
        "ai_grading": config.ai_available(cfg),
    }


# ---------------------------------------------------------------- 续考
def get_session(conn, session_id, user_id):
    session = db.get_exam_session(conn, session_id, user_id)
    if not session:
        return None
    if session["status"] != "active":
        return {"session": session, "submitted": True, "result": result_payload(conn, session_id, user_id)}
    items = db.get_exam_items(conn, session_id)
    questions = []
    selected = {}
    for it in items:
        q = db.get_question(conn, it["question_id"], user_id)
        if not q:
            continue
        questions.append(
            {
                "id": q["id"],
                "qtype": q["qtype"],
                "stem": q["stem"],
                "options": q["options"],
                "difficulty": q["difficulty"],
                "knowledge_points": q["knowledge_points"],
                "image_path": q.get("image_path"),
            }
        )
        if it.get("selected"):
            selected[str(q["id"])] = it["selected"]
    return {
        "session": session,
        "submitted": False,
        "questions": questions,
        "answers": selected,
        "expires_at": _expires_at(session),
    }


def _expires_at(session) -> str | None:
    limit = int(session.get("time_limit_sec") or 0)
    created = session.get("created_at") or ""
    if not limit or not created:
        return None
    try:
        started = datetime.strptime(str(created)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return (started + timedelta(seconds=limit)).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 交卷
def submit(conn, session_id, user_id, answers: dict, duration_sec=0, ai_grade=False):
    """批改并落库。返回结果；会话不存在返回 None。"""
    session = db.get_exam_session(conn, session_id, user_id)
    if not session:
        return None
    if session["status"] == "submitted":
        return result_payload(conn, session_id, user_id)

    items = db.get_exam_items(conn, session_id)
    cfg = config.get_config()
    if not isinstance(answers, dict):
        answers = {}

    correct = 0
    pending = 0
    details = []
    for it in items:
        qid = it["question_id"]
        q = db.get_question(conn, qid, user_id)
        if not q:
            continue
        selected = answers.get(str(qid), answers.get(qid))
        selected = None if selected is None else str(selected)

        if _is_subjective(q) and selected and selected.strip():
            grade = ai_ingest.grade_essay(conn, user_id, q, selected, cfg) if ai_grade else None
            if grade is not None:
                ok = grade["score"] >= 0.7
                db.set_exam_item(conn, it["id"], selected, 1 if ok else 0, 0, grade)
                if ok:
                    correct += 1
                details.append(_detail(q, selected, ok, None, grade))
                continue
            # 无法自动批改 → 待自评
            db.set_exam_item(conn, it["id"], selected, 0, 1)
            pending += 1
            details.append(_detail(q, selected, None, True, None))
            continue

        ok = _check(q, selected)
        db.set_exam_item(conn, it["id"], selected, 1 if ok else 0, 0)
        if ok:
            correct += 1
        details.append(_detail(q, selected, ok, False, None))

    db.finish_exam_session(
        conn, session_id, correct, 0.0, int(duration_sec or 0), status="submitted"
    )
    recompute_score(conn, session_id)
    return result_payload(conn, session_id, user_id)


def self_grade(conn, session_id, user_id, grades: dict):
    """主观题自评：grades = {question_id: true/false}。返回最新结果。"""
    session = db.get_exam_session(conn, session_id, user_id)
    if not session:
        return None
    for it in db.get_exam_items(conn, session_id):
        if not it["pending"]:
            continue
        key = str(it["question_id"])
        if key not in grades and it["question_id"] not in grades:
            continue
        value = grades.get(key, grades.get(it["question_id"]))
        db.set_exam_item(
            conn, it["id"], it["selected"], 1 if value else 0, 0
        )
    recompute_score(conn, session_id)
    return result_payload(conn, session_id, user_id)


def recompute_score(conn, session_id):
    items = db.get_exam_items(conn, session_id)
    total = len(items)
    correct = sum(1 for i in items if i["correct"] and not i["pending"])
    graded = sum(1 for i in items if not i["pending"])
    score = round(correct / graded * 100, 1) if graded else 0.0
    db.update_exam_score(conn, session_id, correct, score)
    return correct, score


def result_payload(conn, session_id, user_id):
    session = db.get_exam_session(conn, session_id, user_id)
    if not session:
        return None
    items = db.get_exam_items(conn, session_id)
    details = []
    pending = []
    for it in items:
        q = db.get_question(conn, it["question_id"], user_id)
        if not q:
            continue
        ok = bool(it["correct"]) if not it["pending"] else None
        feedback = it.get("ai_feedback")
        if isinstance(feedback, str):
            try:
                feedback = json.loads(feedback)
            except (ValueError, TypeError):
                feedback = None
        d = _detail(q, it["selected"], ok, bool(it["pending"]), feedback)
        details.append(d)
        if it["pending"]:
            pending.append({"question_id": q["id"], "stem": q["stem"]})
    graded = sum(1 for i in items if not i["pending"])
    correct = sum(1 for i in items if i["correct"] and not i["pending"])
    return {
        "session_id": session_id,
        "mode": session["mode"],
        "total": len(items),
        "graded": graded,
        "correct": correct,
        "score": round(correct / graded * 100, 1) if graded else 0.0,
        "pending": pending,
        "duration_sec": session.get("duration_sec") or 0,
        "time_limit_sec": session.get("time_limit_sec") or 0,
        "details": details,
        "submitted_at": session.get("submitted_at"),
    }


def _detail(q, selected, ok, pending, ai_feedback):
    return {
        "id": q["id"],
        "qtype": q.get("qtype"),
        "stem": q["stem"],
        "options": q.get("options") or [],
        "image_path": q.get("image_path"),
        "your_answer": selected,
        "correct_answer": q.get("answer"),
        "analysis": q.get("analysis"),
        "is_correct": ok,
        "pending": bool(pending),
        "ai_feedback": ai_feedback,
        "knowledge_points": q.get("knowledge_points") or [],
    }
