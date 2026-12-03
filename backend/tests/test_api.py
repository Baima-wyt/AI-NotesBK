"""API 端到端测试（TestClient + mock AI，不联网）。

覆盖：账号、鉴权失效、录入（文本/图片/批量）、题库 CRUD、复习、模考、
导出、账号注销、管理员、配额、限流、公开配置、错误处理。
"""
from __future__ import annotations

import io
import json

from PIL import Image

from backend.app import db, images, ratelimit

from .helpers import register


def _png(w=600, h=400, color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_questions(client, headers, n=3):
    ids = []
    for i in range(n):
        resp = client.post(
            "/api/questions",
            headers=headers,
            json={
                "stem": f"第 {i + 1} 题：请计算 {i + 1} + 1 的值。",
                "qtype": "fill",
                "answer": str(i + 2),
                "analysis": "直接相加。",
                "difficulty": 2,
                "subject": "数学",
                "knowledge_points": [f"加法{i}"],
                "status": "confirmed",
            },
        )
        assert resp.status_code == 200, resp.text
        ids.append(resp.json()["question_id"])
    return ids


# ---------------------------------------------------------------- 账号
def test_register_login_me_logout(client):
    data, headers = register(client, "alice_01", "secret66")
    assert data["is_admin"] == 1  # 首个用户自动管理员

    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["username"] == "alice_01"
    assert me.json()["quota_limit"] >= 1

    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    # 旧令牌立即失效（token_version 自增）
    assert client.get("/api/auth/me", headers=headers).status_code == 401

    login = client.post("/api/auth/login", json={"username": "alice_01", "password": "secret66"})
    assert login.status_code == 200
    assert login.json()["token"]


def test_login_failure_and_duplicate_register(client):
    register(client, "bob_01", "secret66")
    bad = client.post("/api/auth/login", json={"username": "bob_01", "password": "wrongpass1"})
    assert bad.status_code == 401
    dup = client.post(
        "/api/auth/register",
        json={"username": "bob_01", "password": "secret66", "invite_code": ""},
    )
    assert dup.status_code == 400
    weak = client.post(
        "/api/auth/register",
        json={"username": "weak_01", "password": "12345678", "invite_code": ""},
    )
    assert weak.status_code == 400


def test_password_change_keeps_user_logged_in(client):
    _, headers = register(client, "carol_01", "secret66")
    resp = client.post(
        "/api/auth/password",
        headers=headers,
        json={"old_password": "secret66", "new_password": "newpass77"},
    )
    assert resp.status_code == 200
    new_headers = {"Authorization": "Bearer " + resp.json()["token"]}
    assert client.get("/api/auth/me", headers=new_headers).status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 401


def test_invite_code_required(client, conn):
    db.set_setting(conn, "invite_code", "VIP2026")
    bad = client.post(
        "/api/auth/register",
        json={"username": "dave_01", "password": "secret66", "invite_code": "nope"},
    )
    assert bad.status_code == 403
    ok = client.post(
        "/api/auth/register",
        json={"username": "dave_01", "password": "secret66", "invite_code": "VIP2026"},
    )
    assert ok.status_code == 200


def test_unauthorized_access(client):
    assert client.get("/api/stats").status_code == 401
    assert client.get("/api/questions").status_code == 401
    assert client.get("/api/stats", headers={"Authorization": "Bearer bad.token.here"}).status_code == 401


# ---------------------------------------------------------------- 录入
def test_ingest_text_mock_flow(client):
    _, headers = register(client)
    resp = client.post("/api/ingest/text", headers=headers, json={"text": "1 + 1 = ?"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["count"] == 1 and data["source"] == "mock"
    qid = data["questions"][0]["question_id"]

    listing = client.get("/api/questions", headers=headers).json()
    assert listing["total"] == 1
    assert listing["items"][0]["status"] == "draft"

    detail = client.get(f"/api/questions/{qid}", headers=headers).json()
    assert detail["sr_cards"], "应自动生成复习卡"

    assert client.post(f"/api/questions/{qid}/confirm", headers=headers).status_code == 200
    assert client.get(f"/api/questions/{qid}", headers=headers).json()["status"] == "confirmed"

    # 二级缓存：同文本第二次不再调用模型
    again = client.post("/api/ingest/text", headers=headers, json={"text": "1 + 1 = ?"}).json()
    assert again["source"] == "cache"


def test_image_upload_and_validation(client):
    _, headers = register(client)
    resp = client.post(
        "/api/ingest/image",
        headers=headers,
        files={"file": ("q.png", _png(), "image/png")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["count"] == 1
    qid = data["questions"][0]["question_id"]

    img = client.get(f"/api/questions/{qid}/image", headers=headers)
    assert img.status_code == 200
    assert img.headers["content-type"].startswith("image/jpeg")

    # 非图片被拒
    bad = client.post(
        "/api/ingest/image", headers=headers,
        files={"file": ("x.png", b"not an image at all", "image/png")},
    )
    assert bad.status_code == 400

    # 超限被拒（把上限改成 1MB）
    db.set_setting(db.connect(), "max_upload_mb", 1)
    big = client.post(
        "/api/ingest/image", headers=headers,
        files={"file": ("big.png", b"\x89PNG\r\n\x1a\n" + b"0" * (2 * 1024 * 1024), "image/png")},
    )
    assert big.status_code == 413


def test_batch_upload(client):
    _, headers = register(client)
    files = [
        ("files", (f"p{i}.png", _png(), "image/png")) for i in range(2)
    ]
    resp = client.post("/api/ingest/batch", headers=headers, files=files)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["processed"] == 2
    assert data["total_questions"] >= 2
    assert not data["errors"]


def test_image_isolation(client):
    _, headers_a = register(client, "img_a", "secret66")
    _, headers_b = register(client, "img_b", "secret66")
    resp = client.post(
        "/api/ingest/image", headers=headers_a,
        files={"file": ("q.png", _png(), "image/png")},
    )
    qid = resp.json()["questions"][0]["question_id"]
    assert client.get(f"/api/questions/{qid}/image", headers=headers_b).status_code == 404
    assert client.get(f"/api/questions/{qid}", headers=headers_b).status_code == 404


# ---------------------------------------------------------------- 题库
def test_manual_question_crud_and_search(client):
    _, headers = register(client)
    ids = _make_questions(client, headers, 3)
    listing = client.get("/api/questions", headers=headers).json()
    assert listing["total"] == 3

    # 分页
    page1 = client.get("/api/questions?limit=2&offset=0", headers=headers).json()
    page2 = client.get("/api/questions?limit=2&offset=2", headers=headers).json()
    assert len(page1["items"]) == 2 and len(page2["items"]) == 1

    # 搜索
    found = client.get("/api/search?q=第 2 题", headers=headers).json()
    assert found["total"] >= 1

    # 修改 + 知识点
    qid = ids[0]
    patch = client.patch(
        f"/api/questions/{qid}", headers=headers,
        json={"stem": "改过的题干", "knowledge_points": ["改后知识点"], "starred": 1},
    )
    assert patch.status_code == 200
    body = patch.json()
    assert body["stem"] == "改过的题干"
    assert "改后知识点" in body["knowledge_points"]

    # 分类树
    cats = client.get("/api/categories", headers=headers).json()
    assert cats and cats[0]["subject"] == "数学"
    assert any(k["name"] == "改后知识点" for k in cats[0]["kps"])

    # 知识点重命名 / 合并 / 删除
    kps = client.get("/api/knowledge-points", headers=headers).json()
    target = next(k for k in kps if k["name"] == "改后知识点")
    assert client.patch(f"/api/knowledge-points/{target['id']}", headers=headers,
                        json={"name": "新名字"}).status_code == 200
    assert client.patch(f"/api/knowledge-points/{target['id']}", headers=headers,
                        json={"name": "新名字"}).status_code == 200
    assert client.delete(f"/api/knowledge-points/{target['id']}", headers=headers).status_code == 200

    # 批量标星 / 删除（题目已是 confirmed，confirm 不会重复计数）
    bulk = client.post("/api/questions/bulk", headers=headers,
                       json={"ids": ids, "action": "star"}).json()
    assert bulk["affected"] == 3
    assert client.post("/api/questions/bulk", headers=headers,
                       json={"ids": ids, "action": "confirm"}).json()["affected"] == 0
    assert client.post("/api/questions/bulk", headers=headers,
                       json={"ids": ids[:1], "action": "delete"}).json()["affected"] == 1
    assert client.get(f"/api/questions/{ids[0]}", headers=headers).json()["status"] == "deleted"


def test_variants_endpoint(client):
    _, headers = register(client)
    ids = _make_questions(client, headers, 2)
    resp = client.get(f"/api/questions/{ids[0]}/variants?n=2", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["question_id"] == ids[0]
    assert len(data["variants"]) >= 1
    ai_variant = next((v for v in data["variants"] if v["source"] == "ai"), None)
    assert ai_variant is not None
    saved = client.post("/api/questions/save-variant", headers=headers, json={
        "stem": ai_variant["stem"], "qtype": "essay", "options": [],
        "answer": "示例答案", "analysis": "解析", "difficulty": 3,
        "knowledge_points": ["加法0"], "subject": "数学",
    })
    assert saved.status_code == 200


# ---------------------------------------------------------------- 复习
def test_review_flow(client):
    _, headers = register(client)
    client.post("/api/ingest/text", headers=headers, json={"text": "复习测试题"})
    due = client.get("/api/review/due", headers=headers).json()
    assert len(due) == 1
    card = due[0]
    graded = client.post(f"/api/review/{card['id']}/grade", headers=headers, json={"grade": 4})
    assert graded.status_code == 200
    assert graded.json()["next_due"]
    assert graded.json()["remaining"] == 0

    forecast = client.get("/api/review/forecast", headers=headers).json()
    assert "days" in forecast and "overdue" in forecast

    stats = client.get("/api/review/stats", headers=headers).json()
    assert stats["today_reviews"] == 1

    undo = client.post("/api/review/undo", headers=headers, params={"card_id": card["id"]})
    assert undo.status_code == 200
    assert len(client.get("/api/review/due", headers=headers).json()) == 1


# ---------------------------------------------------------------- 模考
def test_exam_flow_with_self_grade(client):
    _, headers = register(client)
    ids = []
    for i, (qtype, answer) in enumerate([("choice", "A. 1"), ("fill", "42"), ("essay", "标准答案")]):
        resp = client.post("/api/questions", headers=headers, json={
            "stem": f"模考题 {i + 1}", "qtype": qtype,
            "options": ["A. 1", "B. 2"] if qtype == "choice" else [],
            "answer": answer, "analysis": "解析", "difficulty": 3,
            "subject": "综合", "knowledge_points": [f"考点{i}"], "status": "confirmed",
        })
        ids.append(resp.json()["question_id"])

    gen = client.post("/api/exam/generate", headers=headers,
                      json={"n": 3, "mode": "all", "time_limit_sec": 600})
    assert gen.status_code == 200
    gdata = gen.json()
    assert gdata["total"] == 3 and gdata["expires_at"]
    sid = gdata["session_id"]
    questions = {q["id"]: q for q in gdata["questions"]}
    assert ids[0] in questions

    # 续考接口
    resume = client.get(f"/api/exam/{sid}", headers=headers).json()
    assert resume["submitted"] is False and len(resume["questions"]) == 3

    answers = {}
    answers[str(ids[0])] = "A"           # 正确
    answers[str(ids[1])] = "43"          # 错误
    answers[str(ids[2])] = "我的作答"     # 主观题 → 待自评
    submit = client.post("/api/exam/submit", headers=headers, json={
        "session_id": sid, "answers": answers, "duration_sec": 120,
    })
    assert submit.status_code == 200, submit.text
    result = submit.json()
    assert result["total"] == 3
    assert len(result["pending"]) == 1
    assert result["correct"] == 1 and result["graded"] == 2

    # 重复交卷幂等
    again = client.post("/api/exam/submit", headers=headers, json={
        "session_id": sid, "answers": answers,
    }).json()
    assert again["correct"] == result["correct"]

    # 自评通过 → 分数更新
    sg = client.post(f"/api/exam/{sid}/self-grade", headers=headers,
                     json={"grades": {str(ids[2]): True}})
    assert sg.status_code == 200
    assert sg.json()["pending"] == []
    assert sg.json()["correct"] == 2

    history = client.get("/api/exam/history", headers=headers).json()
    assert history and history[0]["score"] > 0


def test_exam_requires_questions(client):
    _, headers = register(client)
    gen = client.post("/api/exam/generate", headers=headers, json={"n": 5, "mode": "weak"})
    assert gen.status_code == 200
    assert gen.json()["total"] == 0
    assert client.get("/api/exam/999999", headers=headers).status_code == 404


def test_exam_resume_and_active(client):
    _, headers = register(client)
    _make_questions(client, headers, 2)
    gen = client.post("/api/exam/generate", headers=headers,
                      json={"n": 2, "mode": "all", "time_limit_sec": 300}).json()
    sid = gen["session_id"]

    active = client.get("/api/exam/active", headers=headers).json()
    assert active["session"]["id"] == sid
    assert active["expires_at"]

    resume = client.get(f"/api/exam/{sid}", headers=headers).json()
    assert resume["submitted"] is False
    assert len(resume["questions"]) == 2

    # 通过 API 放弃（空答案交卷）后不再出现在进行中列表
    client.post("/api/exam/submit", headers=headers, json={"session_id": sid, "answers": {}})
    assert client.get("/api/exam/active", headers=headers).json()["session"] is None


def test_review_preview_and_undo_endpoint(client):
    _, headers = register(client)
    client.post("/api/ingest/text", headers=headers, json={"text": "预览测试"})
    card = client.get("/api/review/due", headers=headers).json()[0]
    preview = client.get(f"/api/review/{card['id']}/preview", headers=headers).json()
    assert len(preview["intervals"]) == 6
    assert client.get("/api/review/999999/preview", headers=headers).status_code == 404


def test_kp_merge_api(client):
    _, headers = register(client)
    client.post("/api/questions", headers=headers, json={
        "stem": "题一", "qtype": "fill", "answer": "1", "subject": "数学",
        "knowledge_points": ["极限"], "status": "confirmed",
    })
    client.post("/api/questions", headers=headers, json={
        "stem": "题二", "qtype": "fill", "answer": "2", "subject": "数学",
        "knowledge_points": ["无穷小"], "status": "confirmed",
    })
    kps = {k["name"]: k["id"] for k in client.get("/api/knowledge-points", headers=headers).json()}
    resp = client.post("/api/knowledge-points/merge", headers=headers,
                       json={"source_ids": [kps["无穷小"]], "target_id": kps["极限"]})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    names = {k["name"] for k in client.get("/api/knowledge-points", headers=headers).json()}
    assert "无穷小" not in names and "极限" in names
    # 目标不存在
    assert client.post("/api/knowledge-points/merge", headers=headers,
                       json={"source_ids": [999], "target_id": 999}).status_code == 404


def test_static_and_legal_pages(client):
    for path in ("/terms", "/privacy", "/robots.txt", "/manifest.json", "/sw.js",
                 "/static/math.js", "/static/style.css", "/static/icon-192.png"):
        assert client.get(path).status_code == 200, path
    manifest = client.get("/manifest.json").json()
    assert manifest["name"] and manifest["icons"]
    assert "user-scalable" not in client.get("/").text


def test_public_config_ai_flag(client):
    cfg = client.get("/api/public/config").json()
    assert "ai_available" in cfg and "register_open" in cfg
    assert "invite_code" not in cfg  # 邀请码不对外暴露
    assert "support_contact" in cfg


# ---------------------------------------------------------------- 导出
def test_export_endpoints(client):
    _, headers = register(client)
    client.post("/api/ingest/text", headers=headers, json={"text": "导出用题目"})
    for path, ctype in [
        ("/api/me/export", "application/json"),
        ("/api/me/export/markdown", "text/markdown"),
        ("/api/me/export/anki", "text/csv"),
        ("/api/me/export/csv", "text/csv"),
    ]:
        resp = client.get(path, headers=headers)
        assert resp.status_code == 200, path
        assert ctype in resp.headers["content-type"]
        assert "attachment" in resp.headers.get("content-disposition", "")


def test_delete_account(client):
    # 第一个用户是管理员：系统必须保留至少一个管理员，不允许自删
    _, admin_headers = register(client, "del_admin", "secret66")
    blocked = client.request("DELETE", "/api/me", headers=admin_headers,
                             json={"password": "secret66"})
    assert blocked.status_code == 400

    # 普通用户可以注销，注销后令牌立即失效
    _, headers = register(client, "del_user", "secret66")
    client.post("/api/ingest/text", headers=headers, json={"text": "待删除的题"})
    bad = client.request("DELETE", "/api/me", headers=headers, json={"password": "wrongpass"})
    assert bad.status_code == 401
    ok = client.request("DELETE", "/api/me", headers=headers, json={"password": "secret66"})
    assert ok.status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    login = client.post("/api/auth/login", json={"username": "del_user", "password": "secret66"})
    assert login.status_code == 401


# ---------------------------------------------------------------- 管理员 / 配额
def test_admin_flow(client, admin):
    admin_data, admin_headers = admin
    normal, normal_headers = register(client, "normal_01", "secret66")

    stats = client.get("/api/admin/stats", headers=admin_headers)
    assert stats.status_code == 200
    assert stats.json()["users_total"] == 2

    assert client.get("/api/admin/stats", headers=normal_headers).status_code == 403

    users = client.get("/api/admin/users", headers=admin_headers).json()
    assert users["total"] == 2
    target = next(u for u in users["items"] if u["username"] == "normal_01")

    patched = client.patch(f"/api/admin/users/{target['id']}", headers=admin_headers,
                           json={"plan": "pro", "daily_limit": 5})
    assert patched.status_code == 200
    assert patched.json()["user"]["plan"] == "pro"

    # 不能修改自己
    me_id = admin_data["user_id"]
    assert client.patch(f"/api/admin/users/{me_id}", headers=admin_headers,
                        json={"is_admin": 0}).status_code == 400

    reset = client.post(f"/api/admin/users/{target['id']}/reset-password",
                        headers=admin_headers, json={"new_password": "resetpass9"})
    assert reset.status_code == 200
    login = client.post("/api/auth/login", json={"username": "normal_01", "password": "resetpass9"})
    assert login.status_code == 200

    # 禁用用户后旧令牌失效
    client.patch(f"/api/admin/users/{target['id']}", headers=admin_headers, json={"is_active": 0})
    assert client.get("/api/auth/me", headers=normal_headers).status_code in (401, 403)

    # 运营设置
    put = client.put("/api/admin/settings", headers=admin_headers,
                     json={"values": {"announcement": "系统升级公告", "register_open": False}})
    assert put.status_code == 200 and put.json()["ok"]
    assert client.get("/api/public/config").json()["announcement"] == "系统升级公告"
    assert client.post("/api/auth/register", json={
        "username": "blocked_01", "password": "secret66", "invite_code": "",
    }).status_code == 403

    audit = client.get("/api/admin/audit", headers=admin_headers).json()
    assert audit["items"]


def test_quota_cache_hit_is_free(client, admin):
    _, admin_headers = admin
    normal, headers = register(client, "quota_cache_user", "secret66")
    client.patch(f"/api/admin/users/{normal['user_id']}", headers=admin_headers,
                 json={"daily_limit": 2})

    first = client.post("/api/ingest/text", headers=headers, json={"text": "缓存配额题"})
    assert first.status_code == 200 and first.json()["source"] == "mock"
    again = client.post("/api/ingest/text", headers=headers, json={"text": "缓存配额题"})
    assert again.status_code == 200 and again.json()["source"] == "cache"

    used = client.get("/api/stats", headers=headers).json()["quota_used"]
    assert used == 1, f"缓存命中不应消耗配额，实际 {used}"

    second = client.post("/api/ingest/text", headers=headers, json={"text": "第二道配额题"})
    assert second.status_code == 200
    assert client.get("/api/stats", headers=headers).json()["quota_used"] == 2
    blocked = client.post("/api/ingest/text", headers=headers, json={"text": "第三道配额题"})
    assert blocked.status_code == 429


def test_quota_enforced(client, admin):
    _, admin_headers = admin
    normal, headers = register(client, "quota_user", "secret66")
    client.patch(f"/api/admin/users/{normal['user_id']}", headers=admin_headers,
                 json={"daily_limit": 1})
    ok = client.post("/api/ingest/text", headers=headers, json={"text": "第一题"})
    assert ok.status_code == 200
    blocked = client.post("/api/ingest/text", headers=headers, json={"text": "第二题"})
    assert blocked.status_code == 429

    stats = client.get("/api/stats", headers=headers).json()
    assert stats["quota_limit"] == 1 and stats["quota_left"] == 0


def test_maintenance_mode(client, admin):
    _, admin_headers = admin
    _, headers = register(client, "maint_user", "secret66")
    client.put("/api/admin/settings", headers=admin_headers,
               json={"values": {"maintenance": True}})
    assert client.get("/api/stats", headers=headers).status_code == 503
    assert client.get("/api/stats", headers=admin_headers).status_code == 200
    client.put("/api/admin/settings", headers=admin_headers,
               json={"values": {"maintenance": False}})


def test_admin_usage_and_settings_read(client, admin):
    _, admin_headers = admin
    client.post("/api/ingest/text", headers=admin_headers, json={"text": "用量测试"})
    usage = client.get("/api/admin/usage?days=7", headers=admin_headers).json()
    assert "total_calls" in usage and "days" in usage
    settings_resp = client.get("/api/admin/settings", headers=admin_headers).json()
    assert "daily_limit_default" in settings_resp["values"]


# ---------------------------------------------------------------- 公共 / 基础
def test_public_config_health_ready(client):
    cfg = client.get("/api/public/config")
    assert cfg.status_code == 200
    assert cfg.json()["version"]
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/ready").json()["status"] == "ready"
    robots = client.get("/robots.txt")
    assert robots.status_code == 200 and "Disallow" in robots.text
    index = client.get("/")
    assert index.status_code == 200 and "备考" in index.text


def test_kp_merge_cannot_touch_other_users(client):
    _, headers_a = register(client, "kp_owner_a", "secret66")
    _, headers_b = register(client, "kp_owner_b", "secret66")
    qa = client.post("/api/questions", headers=headers_a, json={
        "stem": "A 的私密题", "qtype": "fill", "answer": "1", "subject": "数学",
        "knowledge_points": ["A私密"], "status": "confirmed",
    }).json()["question_id"]
    client.post("/api/questions", headers=headers_b, json={
        "stem": "B 的题", "qtype": "fill", "answer": "2", "subject": "数学",
        "knowledge_points": ["B目标"], "status": "confirmed",
    })
    kps_a = {k["name"]: k["id"] for k in client.get("/api/knowledge-points", headers=headers_a).json()}
    kps_b = {k["name"]: k["id"] for k in client.get("/api/knowledge-points", headers=headers_b).json()}

    resp = client.post("/api/knowledge-points/merge", headers=headers_b,
                       json={"source_ids": [kps_a["A私密"]], "target_id": kps_b["B目标"]})
    assert resp.status_code == 200
    assert resp.json()["moved"] == 0

    # A 的数据完全不受影响
    detail = client.get(f"/api/questions/{qa}", headers=headers_a).json()
    assert "A私密" in detail["knowledge_points"]
    assert any(k["name"] == "A私密" for k in client.get("/api/knowledge-points", headers=headers_a).json())
    # B 的目标知识点不会统计到 A 的题目
    b_cats = client.get("/api/categories", headers=headers_b).json()
    b_kp = next(k for c in b_cats for k in c["kps"] if k["name"] == "B目标")
    assert b_kp["count"] == 1


def test_static_path_traversal_blocked(client):
    for path in ("/static/../backend/app/main.py",
                 "/static/%2e%2e/backend/app/main.py",
                 "/static/..%2fbackend%2fapp%2fmain.py"):
        resp = client.get(path)
        assert resp.status_code in (400, 404), (path, resp.status_code)
    # 生产默认关闭接口文档
    assert client.get("/api/docs").status_code == 404


def test_validation_limits(client):
    _, headers = register(client, "limit_user", "secret66")
    too_long = client.post("/api/ingest/text", headers=headers,
                           json={"text": "x" * 20001})
    assert too_long.status_code == 422
    bad_grade = client.post("/api/review/999/grade", headers=headers, json={"grade": 6})
    assert bad_grade.status_code == 422
    bad_bulk = client.post("/api/questions/bulk", headers=headers,
                           json={"ids": [], "action": "confirm"})
    assert bad_bulk.status_code == 422
    bad_page = client.get("/api/questions?limit=999", headers=headers)
    assert bad_page.status_code == 422


def test_security_headers(client):
    resp = client.get("/api/health")
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "Content-Security-Policy" in resp.headers
    assert resp.headers["X-Request-ID"]


def test_validation_error_message(client):
    _, headers = register(client)
    resp = client.post("/api/ingest/text", headers=headers, json={"text": ""})
    assert resp.status_code == 422
    assert "参数错误" in resp.json()["detail"]


def test_rate_limit_module(conn):
    ok1, _ = ratelimit.hit(conn, "unit-key", 2, 60)
    ok2, _ = ratelimit.hit(conn, "unit-key", 2, 60)
    ok3, retry = ratelimit.hit(conn, "unit-key", 2, 60)
    assert ok1 and ok2 and not ok3 and retry >= 1
    ratelimit.clear(conn, "unit-key")
    assert ratelimit.hit(conn, "unit-key", 2, 60)[0] is True


def test_images_helpers():
    assert images.sniff(_png()) == "png"
    assert images.sniff(b"hello") is None
    data, ext, w, h = images.normalize(_png(3000, 2000))
    assert ext == "jpeg" and max(w, h) <= 1800
    try:
        images.normalize(b"not-image")
        assert False, "应当抛 ImageError"
    except images.ImageError:
        pass


def test_settings_validation(client, admin):
    _, admin_headers = admin
    resp = client.put("/api/admin/settings", headers=admin_headers,
                      json={"values": {"daily_limit_default": -5, "unknown_key": 1}})
    body = resp.json()
    assert body["errors"]
    assert body["values"]["daily_limit_default"] >= 1
