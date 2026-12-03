"""后端全量验收脚本（94 项检查）。

⚠️ 仅用于**全新的测试实例/测试数据库**：脚本会注册用户、修改运营设置、
   执行并发写入与管理操作。请勿直接对生产环境运行。

用法：
    # 1) 启动一个 mock 模式的测试服务（独立数据目录）
    EXAM_SKIP_DOTENV=1 EXAM_DATA_DIR=.testdata/check EXAM_AI_MODE=mock \
    EXAM_RATE_LIMIT=off python -m uvicorn backend.app.main:app --port 8160 --workers 2

    # 2) 运行
    python tools/backend_check.py --base http://127.0.0.1:8160 --yes

覆盖：健康检查/静态资源、账号、题库、知识点、录入（文本/图片/批量/配额）、
复习、模考、导出、管理后台、安全（越权/路径穿越/安全头/校验）、并发。
"""
import argparse
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests
from PIL import Image, ImageDraw

parser = argparse.ArgumentParser()
parser.add_argument("--base", default="http://127.0.0.1:8000", help="测试实例地址")
parser.add_argument("--yes", action="store_true", help="确认这是全新测试实例")
args = parser.parse_args()
if not args.yes:
    print("该脚本会创建用户并修改测试实例的设置，请加 --yes 确认这是全新测试库。", file=sys.stderr)
    sys.exit(2)
BASE = args.base.rstrip("/")

PASS = FAIL = 0
FAILED = []

def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  FAIL  {name}  {detail}")

def H(tok):
    return {"Authorization": "Bearer " + tok}

def jpost(path, payload, headers=None, expected=200):
    r = requests.post(BASE + path, json=payload, headers=headers or {}, timeout=60)
    if r.status_code != expected:
        raise AssertionError(f"POST {path} -> {r.status_code}: {r.text[:300]}")
    return r

def jget(path, headers=None, expected=200):
    r = requests.get(BASE + path, headers=headers or {}, timeout=60)
    if r.status_code != expected:
        raise AssertionError(f"GET {path} -> {r.status_code}: {r.text[:300]}")
    return r

def png(w=320, h=200, color=(255,255,255)):
    buf = io.BytesIO()
    img = Image.new("RGB", (w, h), color)
    ImageDraw.Draw(img).text((10, 10), "1 + 1 = ?", fill=(0,0,0))
    img.save(buf, "PNG")
    return buf.getvalue()

def upload(path, data, name="q.png", ctype="image/png", tok=None, expected=200):
    r = requests.post(BASE + path, headers=H(tok) if tok else {},
                      files={"file": (name, data, ctype)}, timeout=180)
    if r.status_code != expected:
        raise AssertionError(f"upload {path} -> {r.status_code}: {r.text[:300]}")
    return r

print("=== 基础/健康 ===")
check("health", jget("/api/health").json()["status"] == "ok")
check("ready", jget("/api/ready").json()["status"] == "ready")
pub = jget("/api/public/config").json()
check("public config", "ai_available" in pub and "invite_code" not in pub)
check("静态首页", requests.get(BASE + "/", timeout=10).status_code == 200)
check("robots", requests.get(BASE + "/robots.txt", timeout=10).status_code == 200)
check("docs 默认关闭", requests.get(BASE + "/api/docs", timeout=10).status_code == 404)

print("=== 账号 ===")
A = jpost("/api/auth/register", {"username":"probe_admin","password":"secret66","invite_code":""}).json()
B = jpost("/api/auth/register", {"username":"probe_user_b","password":"secret66","invite_code":""}).json()
C = jpost("/api/auth/register", {"username":"probe_user_c","password":"secret66","invite_code":""}).json()
check("首个用户是管理员", A.get("is_admin") == 1)
check("后续用户非管理员", B.get("is_admin") == 0)
ha, hb, hc = H(A["token"]), H(B["token"]), H(C["token"])
me = jget("/api/auth/me", ha).json()
check("me 字段", me["username"] == "probe_admin" and me["quota_limit"] >= 1 and me["quota_left"] >= 0)
jpost("/api/auth/login", {"username":"probe_admin","password":"wrongpass1"}, expected=401)
jpost("/api/auth/register", {"username":"probe_admin","password":"secret66","invite_code":""}, expected=400)
jpost("/api/auth/register", {"username":"weak_user","password":"12345678","invite_code":""}, expected=400)
jpost("/api/auth/register", {"username":"a b","password":"secret66","invite_code":""}, expected=400)
r = requests.patch(BASE+"/api/auth/me", headers=ha, json={"nickname":"管理员","settings":{"theme":"dark"}}, timeout=20)
check("修改昵称/设置", r.status_code == 200)
check("设置生效", jget("/api/auth/me", ha).json()["settings"].get("theme") == "dark")
ref = jpost("/api/auth/refresh", {}, ha).json()
check("刷新令牌", bool(ref.get("token")))
r = requests.post(BASE+"/api/auth/logout", headers=ha, timeout=20)
check("登出", r.status_code == 200)
check("登出后旧令牌失效", requests.get(BASE+"/api/auth/me", headers=ha, timeout=20).status_code == 401)
A = jpost("/api/auth/login", {"username":"probe_admin","password":"secret66"}).json(); ha = H(A["token"])
check("重新登录", bool(A.get("token")))

print("=== 题库/知识点 ===")
qids = []
for i, (qt, opts, ans) in enumerate([("choice", ["A. 1","B. 2","C. 3"], "A. 1"),
                                    ("fill", [], "42"), ("essay", [], "标准答案"),
                                    ("choice", ["A. x","B. y"], "B. y"), ("fill", [], "3.14")]):
    q = jpost("/api/questions", {
        "stem": f"探针题 {i+1}：$x^{i+1}$ 的结果？", "qtype": qt, "options": opts,
        "answer": ans, "analysis": "解析 $x$", "difficulty": (i % 5) + 1,
        "subject": "数学" if i < 3 else "物理",
        "knowledge_points": [f"知识点{i%3}"], "status": "draft" if i == 0 else "confirmed",
    }, hb).json()
    qids.append(q["question_id"])
check("创建 5 道题", len(qids) == 5)
lst = jget("/api/questions?limit=3&offset=0", hb).json()
check("分页结构", lst["total"] == 5 and len(lst["items"]) == 3)
lst2 = jget("/api/questions?limit=3&offset=3", hb).json()
check("分页第二页", len(lst2["items"]) == 2)
check("按难度排序", jget("/api/questions?order=difficulty", hb).status_code == 200)
check("搜索", jget("/api/search?q=探针题", hb).json()["total"] >= 1)
check("状态筛选", jget("/api/questions?status=draft", hb).json()["total"] == 1)
check("收藏筛选空", jget("/api/questions?starred=1", hb).json()["total"] == 0)
check("收藏", requests.patch(BASE+f"/api/questions/{qids[1]}", headers=hb, json={"starred":1}, timeout=20).status_code == 200)
check("收藏筛选有结果", jget("/api/questions?starred=1", hb).json()["total"] == 1)
check("确认草稿", jpost(f"/api/questions/{qids[0]}/confirm", {}, hb).json()["status"] == "confirmed")
check("批量标星", jpost("/api/questions/bulk", {"ids":qids[:2],"action":"star"}, hb).json()["affected"] == 2)
check("批量删除", jpost("/api/questions/bulk", {"ids":[qids[4]],"action":"delete"}, hb).json()["affected"] == 1)
check("删除后详情可见 deleted", jget(f"/api/questions/{qids[4]}", hb).json()["status"] == "deleted")
check("分类树", len(jget("/api/categories", hb).json()) >= 2)
kps = jget("/api/knowledge-points", hb).json()
check("知识点列表", len(kps) >= 3)
kid = kps[0]["id"]
check("重命名知识点", requests.patch(BASE+f"/api/knowledge-points/{kid}", headers=hb, json={"name":"改名后"}, timeout=20).status_code == 200)
check("同名重命名仍 200", requests.patch(BASE+f"/api/knowledge-points/{kid}", headers=hb, json={"name":"改名后"}, timeout=20).status_code == 200)
check("删除知识点", requests.delete(BASE+f"/api/knowledge-points/{kid}", headers=hb, timeout=20).status_code == 200)

print("=== 举一反三 ===")
v = jget(f"/api/questions/{qids[1]}/variants?n=3", hb).json()
check("变式结果", len(v["variants"]) >= 1)
ai = next((x for x in v["variants"] if x["source"]=="ai"), None)
check("AI 变式（mock）", ai is not None)
if ai:
    sv = jpost("/api/questions/save-variant", {"stem":ai["stem"],"qtype":"essay","options":[],
        "answer":"示例答案","analysis":"解析","difficulty":3,"knowledge_points":["知识点0"],"subject":"数学"}, hb)
    check("存入库", sv.status_code == 200)

print("=== 录入 ===")
t1 = jpost("/api/ingest/text", {"text":"探针录入：求 $x^2$ 的导数"}, hb).json()
check("文本录入", t1["count"] >= 1 and t1["source"] == "mock")
t2 = jpost("/api/ingest/text", {"text":"探针录入：求 $x^2$ 的导数"}, hb).json()
check("缓存命中", t2["source"] == "cache")
img = upload("/api/ingest/image", png(), tok=B["token"])
ij = img.json()
check("图片录入", ij["count"] == 1)
imgr = requests.get(BASE+f"/api/questions/{ij['questions'][0]['question_id']}/image", headers=hb, timeout=20)
check("图片读取", imgr.status_code == 200 and imgr.headers["content-type"].startswith("image/jpeg"))
upload("/api/ingest/image", b"not an image", tok=B["token"], expected=400)
# 超限：先调小管理员上限
jput = requests.put(BASE+"/api/admin/settings", headers=ha, json={"values":{"max_upload_mb":1}}, timeout=20)
check("调小上传上限", jput.status_code == 200)
upload("/api/ingest/image", b"\x89PNG\r\n\x1a\n" + b"0"*2_000_000, tok=B["token"], expected=413)
requests.put(BASE+"/api/admin/settings", headers=ha, json={"values":{"max_upload_mb":8}}, timeout=20)
# 批量
files = [("files", (f"p{i}.png", png(), "image/png")) for i in range(2)]
r = requests.post(BASE+"/api/ingest/batch", headers=hb, files=files, timeout=180)
check("批量上传", r.status_code == 200 and r.json()["processed"] == 2)
r = requests.post(BASE+"/api/ingest/batch", headers=hb,
                  files=[("files", ("ok.png", png(), "image/png")), ("files", ("bad.png", b"xx", "image/png"))],
                  timeout=180)
check("批量部分失败", r.status_code == 200 and len(r.json()["errors"]) == 1)
# 配额：C 限额 1
check("管理员设 C 限额", requests.patch(BASE+f"/api/admin/users/{C['user_id']}", headers=ha, json={"daily_limit":1}, timeout=20).status_code == 200)
check("C 第一次录入", jpost("/api/ingest/text", {"text":"配额题一"}, hc).status_code == 200)
check("C 第二次 429", jpost("/api/ingest/text", {"text":"配额题二"}, hc, expected=429).status_code == 429)

print("=== 复习 ===")
due = jget("/api/review/due?limit=50", hb).json()
check("待复习卡片", len(due) >= 1)
if due:
    card = due[0]
    pv = jget(f"/api/review/{card['id']}/preview", hb).json()
    check("间隔预览 6 档", len(pv["intervals"]) == 6)
    g = jpost(f"/api/review/{card['id']}/grade", {"grade":5}, hb).json()
    check("评分", bool(g["next_due"]))
    check("撤销", jpost("/api/review/undo?card_id=%s" % card["id"], {}, hb).status_code == 200)
    check("跨用户评分 404", jpost(f"/api/review/{card['id']}/grade", {"grade":5}, hc, expected=404).status_code == 404)
check("预测", "days" in jget("/api/review/forecast?days=7", hb).json())
st = jget("/api/review/stats", hb).json()
check("复习统计", "today_reviews" in st and "activity" in st)
check("非法评分 422", jpost(f"/api/review/{due[0]['id'] if due else 1}/grade", {"grade":6}, hb, expected=422).status_code == 422)

print("=== 模考 ===")
for mode in ("weak","all","wrong","starred"):
    r = jpost("/api/exam/generate", {"n":5,"mode":mode,"time_limit_sec":300}, hb).json()
    check(f"组卷 {mode}", r["session_id"] > 0 and "questions" in r)
gen = jpost("/api/exam/generate", {"n":5,"mode":"all","time_limit_sec":300}, hb).json()
sid = gen["session_id"]
check("进行中会话", jget("/api/exam/active", hb).json()["session"]["id"] == sid)
resume = jget(f"/api/exam/{sid}", hb).json()
check("续考", resume["submitted"] is False and len(resume["questions"]) > 0)
answers = {}
for i, q in enumerate(gen["questions"]):
    answers[str(q["id"])] = "42" if i % 2 == 0 else "A"
sub = jpost("/api/exam/submit", {"session_id":sid,"answers":answers,"duration_sec":60}, hb).json()
check("交卷", sub["graded"] >= 0 and "details" in sub)
sub2 = jpost("/api/exam/submit", {"session_id":sid,"answers":answers}, hb).json()
check("幂等交卷", sub2["score"] == sub["score"] and sub2["correct"] == sub["correct"])
if sub["pending"]:
    pend = {str(sub["pending"][0]["question_id"]): True}
    sg = jpost(f"/api/exam/{sid}/self-grade", {"grades":pend}, hb).json()
    check("自评", len(sg["pending"]) == len(sub["pending"]) - 1)
check("历史", len(jget("/api/exam/history", hb).json()) >= 1)
check("跨用户会话 404", jget(f"/api/exam/{sid}", hc, expected=404).status_code == 404)

print("=== 导出 ===")
ex = jget("/api/me/export", hb).json()
check("JSON 导出结构", all(k in ex for k in ("questions","review_cards","exam_sessions","knowledge_points")))
check("JSON 不泄露密码", "password_hash" not in json.dumps(ex))
for path, marker in [("/api/me/export/markdown", "# "), ("/api/me/export/anki", "\ufeff"), ("/api/me/export/csv", "stem")]:
    r = requests.get(BASE+path, headers=hb, timeout=30)
    check(f"导出 {path}", r.status_code == 200 and ("attachment" in r.headers.get("content-disposition","")) and marker in r.text)

print("=== 管理后台 ===")
check("普通用户后台 403", jget("/api/admin/stats", hc, expected=403).status_code == 403)
adm = jget("/api/admin/stats", ha).json()
check("后台统计", adm["users_total"] >= 3 and "daily" in adm)
users = jget("/api/admin/users", ha).json()
check("用户列表", users["total"] >= 3)
target = next(u for u in users["items"] if u["username"] == "probe_user_c")
check("改套餐/限额", requests.patch(BASE+f"/api/admin/users/{target['id']}", headers=ha, json={"plan":"pro"}, timeout=20).status_code == 200)
check("重置密码", jpost(f"/api/admin/users/{target['id']}/reset-password", {"new_password":"resetpass9"}, ha).status_code == 200)
login_c = jpost("/api/auth/login", {"username":"probe_user_c","password":"resetpass9"}).json(); hc = H(login_c["token"]); check("新密码登录", bool(login_c.get("token")))
check("禁用用户", requests.patch(BASE+f"/api/admin/users/{target['id']}", headers=ha, json={"is_active":0}, timeout=20).status_code == 200)
check("禁用后 403", jget("/api/auth/me", hc, expected=403).status_code == 403)
check("重新启用", requests.patch(BASE+f"/api/admin/users/{target['id']}", headers=ha, json={"is_active":1}, timeout=20).status_code == 200)
login_c = jpost("/api/auth/login", {"username":"probe_user_c","password":"resetpass9"}).json(); hc = H(login_c["token"])
check("设置校验错误", requests.put(BASE+"/api/admin/settings", headers=ha, json={"values":{"unknown_key":1}}, timeout=20).json()["errors"])
check("审计日志", len(jget("/api/admin/audit", ha).json()["items"]) >= 1)
check("AI 用量", "total_calls" in jget("/api/admin/usage?days=7", ha).json())
check("最后管理员保护", requests.delete(BASE+"/api/me", headers=ha, json={"password":"secret66"}, timeout=20).status_code == 400)
# 维护模式
requests.put(BASE+"/api/admin/settings", headers=ha, json={"values":{"maintenance":True}}, timeout=20)
check("维护模式普通用户 503", jget("/api/stats", hb, expected=503).status_code == 503)
check("维护模式管理员 200", jget("/api/stats", ha).status_code == 200)
requests.put(BASE+"/api/admin/settings", headers=ha, json={"values":{"maintenance":False}}, timeout=20)

print("=== 安全 ===")
check("跨用户题目 404", jget(f"/api/questions/{qids[0]}", hc, expected=404).status_code == 404)
check("跨用户图片 404", requests.get(BASE+f"/api/questions/{ij['questions'][0]['question_id']}/image", headers=hc, timeout=20).status_code == 404)
check("静态穿越 404", requests.get(BASE+"/static/../backend/app/main.py", timeout=10).status_code in (400,404))
check("安全头", requests.get(BASE+"/api/health", timeout=10).headers.get("X-Content-Type-Options") == "nosniff")
check("未知路由 404", requests.get(BASE+"/api/nope", timeout=10).status_code == 404)
check("非法 JSON 422", requests.post(BASE+"/api/ingest/text", headers=hb, data="not-json", timeout=20).status_code == 422)

print("=== 并发（多 worker）===")
def make_one(i):
    return requests.post(BASE+"/api/questions", headers=hb, json={
        "stem": f"并发题 {i}", "qtype":"fill", "answer":"1", "subject":"并发",
        "knowledge_points":["并发知识点"], "status":"confirmed"}, timeout=60).status_code
with ThreadPoolExecutor(max_workers=12) as pool:
    codes = list(pool.map(make_one, range(30)))
check("30 并发建题无 5xx", all(c in (200,201) for c in codes), str(codes))
check("并发后题量正确", jget("/api/questions?q=并发题&limit=50", hb).json()["total"] >= 30)
def get_stats(i):
    return requests.get(BASE+"/api/stats", headers=hb, timeout=60).status_code
with ThreadPoolExecutor(max_workers=12) as pool:
    codes = list(pool.map(get_stats, range(30)))
check("30 并发读无 5xx", all(c == 200 for c in codes), str(codes))

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
if FAILED:
    print("失败项：", FAILED)
sys.exit(0 if FAIL == 0 else 1)
