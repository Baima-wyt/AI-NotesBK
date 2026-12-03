"""核心引擎单元测试（无需联网 / 真实模型）。

运行：pytest backend/tests
"""
from __future__ import annotations

import sqlite3

import pytest

from backend.app import (
    auth,
    db,
    diagnosis,
    exam,
    local_ocr,
    review,
    variants as vmod,
)


def _make_user(conn, name="tester", pwd="secret66"):
    try:
        return auth.create_user(conn, name, pwd)
    except ValueError:
        return conn.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()["id"]


# ---------------------------------------------------------------- SM-2
def test_sm2_new_card():
    ease, interval, reps, lapses, due = review.schedule(5, 2.5, 0, 0, 0)
    assert reps == 1 and interval == 1 and ease > 2.5
    assert len(due) == 19 and due[4] == "-"  # YYYY-MM-DD HH:MM:SS


def test_sm2_second_review():
    ease, interval, reps, lapses, _ = review.schedule(5, 2.5, 1, 1, 0)
    assert reps == 2 and interval == 6


def test_sm2_lapse():
    ease, interval, reps, lapses, _ = review.schedule(1, 2.5, 10, 3, 0)
    assert reps == 0 and interval == 1 and lapses == 1 and ease < 2.5


def test_sm2_bounds_and_leech():
    ease, interval, reps, lapses, _ = review.schedule(5, 3.0, 300, 6, 0, fuzz=False)
    assert interval <= review.MAX_INTERVAL
    assert ease <= review.MAX_EASE
    # 顽固卡（lapses>=4）强制压回 3 天内
    _, interval2, _, _, _ = review.schedule(4, 2.5, 100, 8, 5, fuzz=False)
    assert interval2 <= 3


def test_sm2_preview():
    p = review.preview(2.5, 6, 2, 0)
    assert set(p.keys()) == set(range(6))
    assert p[5] > p[1]


# ---------------------------------------------------------------- 判分
def test_exam_check_choice():
    q = {"qtype": "choice", "options": ["A. 1", "B. 2"], "answer": "A. 1"}
    assert exam._check(q, "A") is True
    assert exam._check(q, "B") is False
    assert exam._check(q, "A. 1") is True
    q2 = {"qtype": "essay", "options": [], "answer": "x+1"}
    assert exam._check(q2, "x+1") is True
    assert exam._check(q2, "x + 1") is True  # 忽略空白
    assert exam._check(q2, "") is False


def test_exam_check_multichoice_and_alternatives():
    q = {"qtype": "choice", "options": ["A. 1", "B. 2", "C. 3", "D. 4"], "answer": "AC"}
    assert exam._check(q, "AC") is True
    assert exam._check(q, "CA") is True
    assert exam._check(q, "A") is False

    q2 = {"qtype": "fill", "options": [], "answer": "1/2 或 0.5"}
    assert exam._check(q2, "0.5") is True
    assert exam._check(q2, "1/2") is True
    assert exam._check(q2, "0.6") is False


def test_exam_check_numeric_tolerance():
    q = {"qtype": "fill", "options": [], "answer": "3.14159"}
    assert exam._check(q, "3.14159") is True
    assert exam._check(q, "3.14") is False


def test_exam_is_subjective():
    assert exam._is_subjective({"qtype": "essay"}) is True
    assert exam._is_subjective({"qtype": "choice"}) is False


# ---------------------------------------------------------------- 账号
def test_auth_password_and_token():
    h = auth.hash_password("secret66")
    assert auth.verify_password("secret66", h)
    assert not auth.verify_password("wrong", h)
    assert not auth.verify_password("secret66", "garbage")
    secret = "unit-test-secret"
    tok = auth.create_token(42, secret, version=3)
    claims = auth.decode_token(tok, secret)
    assert claims["uid"] == 42 and claims["ver"] == 3
    assert auth.verify_token(tok, secret) == 42
    assert auth.verify_token(tok, "bad-secret") is None
    assert auth.verify_token(tok + "x", secret) is None


def test_password_policy():
    with pytest.raises(ValueError):
        auth.validate_password("short1")
    with pytest.raises(ValueError):
        auth.validate_password("12345678")       # 弱口令
    with pytest.raises(ValueError):
        auth.validate_password("onlyletters")    # 缺数字
    assert auth.validate_password("goodpass88") == "goodpass88"


def test_username_validation():
    assert auth.validate_username("张三_01") == "张三_01"
    with pytest.raises(ValueError):
        auth.validate_username("a")
    with pytest.raises(ValueError):
        auth.validate_username("bad name!")


def test_change_password_bumps_token_version(conn):
    uid = _make_user(conn)
    before = db.get_user_row(conn, uid)["token_version"]
    assert auth.change_password(conn, uid, "wrongpw", "newpass77") is False
    assert auth.change_password(conn, uid, "secret66", "newpass77") is True
    after = db.get_user_row(conn, uid)["token_version"]
    assert after > before
    assert auth.authenticate(conn, "tester", "newpass77") == uid
    assert auth.authenticate(conn, "tester", "secret66") is None


# ---------------------------------------------------------------- 数据层
def test_save_diagnose_and_isolation(conn):
    uid = _make_user(conn)
    uid2 = _make_user(conn, "other_user1", "secret77")
    qid = db.save_question(
        conn,
        {
            "subject": "数学",
            "qtype": "choice",
            "stem": "求导",
            "options": ["A. 1", "B. 2"],
            "answer": "A. 1",
            "analysis": "略",
            "difficulty": 3,
            "knowledge_points": ["导数"],
            "sr_cards": [{"q": "导数定义", "a": "极限"}],
        },
        uid,
        source_type="text",
    )
    assert qid > 0
    q = db.get_question(conn, qid, uid)
    assert "导数" in q["knowledge_points"]
    assert q["sr_cards"][0]["q"] == "导数定义"
    # 数据隔离：其他用户不可见
    assert db.get_question(conn, qid, uid2) is None
    assert db.list_questions(conn, uid2) == []

    card = conn.execute(
        "SELECT c.id FROM review_cards c JOIN questions q ON q.id=c.question_id WHERE q.id=?",
        (qid,),
    ).fetchone()
    assert db.grade_card(conn, card["id"], 5, uid)
    # 越权打分应失败
    assert db.grade_card(conn, card["id"], 5, uid2) is None

    d = diagnosis.diagnose(conn, uid)
    assert d["total_kp"] >= 1
    assert any(p["name"] == "导数" for p in d["points"])
    assert diagnosis.diagnose(conn, uid2)["total_kp"] == 0


def test_undo_grade(conn):
    uid = _make_user(conn)
    qid = db.save_question(
        conn, {"subject": "数学", "stem": "题", "answer": "1", "knowledge_points": ["A"]}, uid
    )
    card = conn.execute(
        "SELECT id, due FROM review_cards WHERE question_id=?", (qid,)
    ).fetchone()
    original_due = card["due"]
    due = db.grade_card(conn, card["id"], 5, uid)
    assert due != original_due
    undone = db.undo_grade(conn, uid, card_id=card["id"])
    assert undone and undone["card_id"] == card["id"]
    row = conn.execute("SELECT due, repetitions FROM review_cards WHERE id=?", (card["id"],)).fetchone()
    assert row["due"] == original_due and row["repetitions"] == 0
    # 再次撤销应失败
    assert db.undo_grade(conn, uid, card_id=card["id"]) is None


def test_quota_counts_only_ai_engines(conn):
    uid = _make_user(conn)
    before = db.user_question_count_today(conn, uid)
    db.save_question(conn, {"subject": "英语", "stem": "s", "answer": "a"}, uid,
                     ai_engine="text")
    assert db.user_question_count_today(conn, uid) == before + 1
    # 人工草稿 / 变式 / 缓存不算 AI 配额
    db.save_question(conn, {"subject": "英语", "stem": "m", "answer": ""}, uid,
                     ai_engine="manual")
    db.save_question(conn, {"subject": "英语", "stem": "v", "answer": "a"}, uid,
                     ai_engine="variant")
    assert db.user_question_count_today(conn, uid) == before + 1


def test_category_filter_by_kp(conn):
    uid = _make_user(conn)
    qid = db.save_question(
        conn, {"subject": "数学", "stem": "定积分题", "answer": "1",
               "knowledge_points": ["定积分"]},
        uid,
    )
    kp = conn.execute(
        "SELECT k.id FROM knowledge_points k WHERE k.user_id=? AND k.name='定积分'", (uid,)
    ).fetchone()
    rows = db.list_questions(conn, uid, kp_id=kp["id"])
    assert any(r["id"] == qid for r in rows)
    assert db.list_questions(conn, uid, kp_id=999999) == []


def test_local_ocr_heuristics():
    clean = {
        "text": "下列关于电磁感应现象的说法中正确的是，请结合物理规律分析并说明理由，本题共十分。",
        "confidence": 0.95, "lines": 3,
    }
    use, _ = local_ocr.should_use_vision(clean)
    assert use is False

    formula = {
        "text": "已知函数 f(x)=\\frac{x^2}{x-1}，求 f(x) 的单调区间并证明 ∑ 结论成立。",
        "confidence": 0.96, "lines": 3,
    }
    use, reason = local_ocr.should_use_vision(formula)
    assert use is True and reason == "formula_detected"

    assert local_ocr.should_use_vision({"text": "ab", "confidence": 0.6, "lines": 1})[0] is True
    assert local_ocr.should_use_vision(None)[0] is True
    assert local_ocr.looks_like_formula("普通一段文字，没有公式符号") is False


def test_ingest_dedup_cache(conn):
    uid = _make_user(conn)
    parsed = {"subject": "数学", "stem": "缓存测试题", "answer": "42",
              "knowledge_points": ["缓存"], "sr_cards": [{"q": "q", "a": "a"}]}
    h = "a" * 64
    assert db.get_cached_parse(conn, h) is None
    db.save_cache(conn, h, parsed, "local_ocr")
    assert db.get_cached_parse(conn, h) == parsed

    qid = db.save_question(conn, db.get_cached_parse(conn, h), uid,
                           source_type="image", ai_engine="cache")
    row = conn.execute("SELECT ai_engine FROM questions WHERE id=?", (qid,)).fetchone()
    assert row["ai_engine"] == "cache"


def test_variants_retrieval_and_cache(conn):
    uid = _make_user(conn)
    q1 = db.save_question(
        conn, {"subject": "数学", "stem": "原题：求定积分", "answer": "1",
               "knowledge_points": ["定积分"]}, uid,
    )
    q2 = db.save_question(
        conn, {"subject": "数学", "stem": "旧题：定积分应用", "answer": "2",
               "knowledge_points": ["定积分"]}, uid,
    )
    q = db.get_question(conn, q1, uid)
    bank = vmod.retrieve_from_bank(conn, uid, q, {q1}, limit=3)
    assert any(x["id"] == q2 for x in bank)
    assert all(x["id"] != q1 for x in bank)

    key = "b" * 64
    assert db.get_variants_cache(conn, key) is None
    db.save_variants_cache(conn, key, [{"stem": "变式题", "answer": "9"}], "llm")
    assert db.get_variants_cache(conn, key) == [{"stem": "变式题", "answer": "9"}]


def test_knowledge_point_merge(conn):
    uid = _make_user(conn)
    q1 = db.save_question(conn, {"subject": "数学", "stem": "题一", "answer": "1",
                                 "knowledge_points": ["极限"]}, uid)
    q2 = db.save_question(conn, {"subject": "数学", "stem": "题二", "answer": "2",
                                 "knowledge_points": ["无穷小"]}, uid)
    kps = {k["name"]: k["id"] for k in db.list_kps(conn, uid)}
    moved = db.merge_kps(conn, uid, [kps["无穷小"]], kps["极限"])
    assert moved >= 0
    names = {k["name"] for k in db.list_kps(conn, uid)}
    assert "无穷小" not in names and "极限" in names
    assert "极限" in db.get_question(conn, q1, uid)["knowledge_points"]
    assert "极限" in db.get_question(conn, q2, uid)["knowledge_points"]


def test_delete_question_removes_cards(conn):
    uid = _make_user(conn)
    qid = db.save_question(conn, {"subject": "数学", "stem": "题", "answer": "1",
                                  "knowledge_points": ["A"]}, uid)
    assert db.get_question(conn, qid, uid)
    assert db.delete_question(conn, qid, uid)
    assert db.get_question(conn, qid, uid)["status"] == "deleted"
    cards = conn.execute("SELECT COUNT(*) c FROM review_cards WHERE question_id=?", (qid,)).fetchone()["c"]
    assert cards == 0
    assert db.stats(conn, uid)["due"] == 0


def test_export_user_structure(conn):
    uid = _make_user(conn)
    db.save_question(conn, {"subject": "数学", "stem": "导出题", "answer": "1",
                            "knowledge_points": ["导出"]}, uid)
    data = db.export_user(conn, uid)
    assert data["user"]["id"] == uid
    assert len(data["questions"]) == 1
    assert data["questions"][0]["subject"] == "数学"
    assert data["questions"][0]["knowledge_points"] == ["导出"]
    assert len(data["review_cards"]) == 1
    assert data["app_version"]


def test_prompt_render_is_brace_safe():
    from backend.app import prompts

    text = "已知 $f(x)=\\frac{1}{2}$，求导"
    rendered = prompts.render(prompts.TEXT_PROMPT, text=text)
    assert text in rendered
    assert "{{TEXT}}" not in rendered
    # LaTeX 花括号不能被当成占位符（历史 bug：str.format 会 KeyError）
    variants = prompts.render(
        prompts.VARIANTS_PROMPT, n=2, stem="x^{2}", answer="1", analysis="略", kps="导数"
    )
    assert "x^{2}" in variants
    assert "{{STEM}}" not in variants


def test_prompt_render_is_single_pass():
    from backend.app import prompts

    # 用户内容里出现占位符字样时，不应被二次替换
    out = prompts.render("Q: {{TEXT}} A: {{ANSWER}}", text="包含 {{ANSWER}} 字样", answer="42")
    assert "包含 {{ANSWER}} 字样" in out
    assert "A: 42" in out


def test_merge_kps_rejects_foreign_source(conn):
    uid_a = _make_user(conn, "merge_a", "secret66")
    uid_b = _make_user(conn, "merge_b", "secret66")
    qa = db.save_question(conn, {"subject": "数学", "stem": "A 的题", "answer": "1",
                                 "knowledge_points": ["A私密知识点"]}, uid_a)
    db.save_question(conn, {"subject": "数学", "stem": "B 的题", "answer": "2",
                            "knowledge_points": ["B目标知识点"]}, uid_b)
    kps_a = {k["name"]: k["id"] for k in db.list_kps(conn, uid_a)}
    kps_b = {k["name"]: k["id"] for k in db.list_kps(conn, uid_b)}

    # B 试图把 A 的知识点合并到自己的目标上：必须什么都不做
    moved = db.merge_kps(conn, uid_b, [kps_a["A私密知识点"]], kps_b["B目标知识点"])
    assert moved == 0
    assert "A私密知识点" in {k["name"] for k in db.list_kps(conn, uid_a)}
    assert "A私密知识点" in db.get_question(conn, qa, uid_a)["knowledge_points"]
    b_target = next(k for k in db.list_kps(conn, uid_b) if k["name"] == "B目标知识点")
    assert b_target["qcount"] == 1


def test_images_resolve_stays_inside_upload_dir(tmp_path):
    from backend.app import images

    upload = tmp_path / "uploads"
    upload.mkdir()
    inside = upload / "u1" / "a.jpg"
    inside.parent.mkdir()
    inside.write_bytes(b"x")
    outside = tmp_path / "secret.txt"
    outside.write_bytes(b"secret")

    assert images.resolve(str(upload), "u1/a.jpg") == inside.resolve()
    assert images.resolve(str(upload), str(inside)) == inside.resolve()
    assert images.resolve(str(upload), "../secret.txt") is None
    assert images.resolve(str(upload), str(outside)) is None


def test_rate_limit_is_atomic(conn):
    from concurrent.futures import ThreadPoolExecutor

    from backend.app import ratelimit

    def one(_):
        c = db.connect()
        try:
            return ratelimit.hit(c, "atomic-key", 20, 60)[0]
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(one, range(40)))
    # 并发下必须精确放行 20 次，不能超发
    assert sum(1 for r in results if r) == 20


def test_reserve_quota_is_atomic(conn):
    from concurrent.futures import ThreadPoolExecutor

    uid = _make_user(conn, "quota_atomic", "secret66")

    def one(_):
        c = db.connect()
        try:
            return db.reserve_quota(c, uid, 2, 1)[0]
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(one, range(10)))
    assert sum(1 for r in results if r) == 2
    assert db.get_quota_used(conn, uid) == 2
    # 返还后可以再次预占
    db.release_quota(conn, uid, 1)
    assert db.reserve_quota(conn, uid, 2, 1)[0] is True


def test_ensure_admin_does_not_reset_password_by_default(conn):
    uid = auth.ensure_admin(conn, "boot_admin", "oldpass99")
    assert uid
    assert auth.authenticate(conn, "boot_admin", "oldpass99") == uid

    # 用户在后台改密后，普通重启不应被 .env 里的旧密码覆盖
    assert auth.change_password(conn, uid, "oldpass99", "newpass99") is True
    assert auth.ensure_admin(conn, "boot_admin", "oldpass99") == uid
    assert auth.authenticate(conn, "boot_admin", "newpass99") == uid
    assert auth.authenticate(conn, "boot_admin", "oldpass99") is None

    # 显式 reset 时才强制同步（找回密码场景）
    assert auth.ensure_admin(conn, "boot_admin", "oldpass99", reset_password=True) == uid
    assert auth.authenticate(conn, "boot_admin", "oldpass99") == uid


def test_forecast_and_review_stats(conn):
    uid = _make_user(conn)
    qid = db.save_question(conn, {"subject": "数学", "stem": "题", "answer": "1",
                                  "knowledge_points": ["A"]}, uid)
    card = conn.execute("SELECT id FROM review_cards WHERE question_id=?", (qid,)).fetchone()
    db.grade_card(conn, card["id"], 4, uid)
    stats = db.review_stats(conn, uid)
    assert stats["today_reviews"] == 1
    assert stats["streak_days"] >= 1
    forecast = db.forecast(conn, uid, days=30)
    assert forecast["overdue"] == 0
    assert isinstance(forecast["days"], list)
