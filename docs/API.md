# API 参考 · 备考 AI 笔记 v3.0

- 基础路径：`/api`
- 交互式文档：默认关闭；设置 `EXAM_ENABLE_DOCS=true` 后可访问 `/api/docs`（Swagger UI 依赖 jsDelivr CDN）
- 编码：JSON（UTF-8）；上传使用 `multipart/form-data`
- 鉴权：除公开接口外，均需 `Authorization: Bearer <token>`
- 令牌：登录/注册返回，默认 30 天；改密/登出/被禁用后立即失效

## 通用约定

### 成功与错误

```json
// 错误
{ "detail": "用户名或密码错误", "request_id": "3f9c2a1b7d4e" }
```

| 状态码 | 含义 |
|---|---|
| 200 / 204 | 成功 |
| 400 | 参数或业务校验失败 |
| 401 | 未登录 / 令牌过期或失效 |
| 403 | 无权限（管理员、禁用、未开放注册） |
| 404 | 资源不存在或不属于当前用户 |
| 413 | 上传超过限制 |
| 422 | 请求体校验失败（字段级中文提示） |
| 429 | 触发限流或每日配额 |
| 502 | 上游 AI 服务失败 |
| 503 | 维护模式 / 数据库不可用 |

### 分页

列表接口统一返回：

```json
{ "items": [], "total": 128, "limit": 30, "offset": 0 }
```

### 限流（默认值，可通过 Nginx 再叠加）

| 动作 | 限制 |
|---|---|
| 注册 | 5 次 / 小时 / IP |
| 登录失败 | 5 次 / 15 分钟 / (IP+用户名)，成功即清零 |
| 录入（图片/文本） | 20 次 / 10 分钟 / 用户 |
| 举一反三 | 30 次 / 10 分钟 / 用户 |
| 组卷 | 30 次 / 10 分钟 / 用户 |
| 导出 | 10 次 / 10 分钟 / 用户 |

---

## 1. 账号

### POST `/api/auth/register`

```json
{ "username": "alice", "password": "secret66", "invite_code": "VIP2026" }
```

```json
{ "token": "eyJ...", "user_id": 1, "username": "alice", "is_admin": 1, "plan": "free" }
```

> 系统第一个注册用户自动成为管理员；生产环境建议用 `EXAM_ADMIN_USERNAME/PASSWORD` 预置。

### POST `/api/auth/login`

```json
{ "username": "alice", "password": "secret66" }
```

返回同上。

### POST `/api/auth/logout`

使当前令牌及该用户所有旧令牌失效（`token_version += 1`）。`{ "ok": true }`

### POST `/api/auth/refresh`

用当前有效令牌换一个新令牌（不延长版本）。`{ "token": "..." }`

### POST `/api/auth/password`

```json
{ "old_password": "secret66", "new_password": "newpass77" }
```

成功返回 `{ "ok": true, "token": "新令牌" }`（前端应替换本地令牌）。

### GET `/api/auth/me`

```json
{
  "id": 1, "username": "alice", "nickname": null, "is_admin": 1,
  "plan": "free", "daily_limit": 0,
  "quota_limit": 60, "quota_used": 2, "quota_left": 58,
  "settings": { "theme": "auto" }, "ai_available": true
}
```

### PATCH `/api/auth/me`

```json
{ "nickname": "小A", "settings": { "theme": "dark", "daily_goal": 30 } }
```

`settings` 白名单：`theme / daily_goal / timezone / auto_play / font_size`。

---

## 2. 公开接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 存活探针：`{status, version, uptime_sec}` |
| GET | `/api/ready` | 就绪探针：DB 可读写 |
| GET | `/api/public/config` | 前端启动配置：站点名、公告、注册开关、AI 是否可用、版本 |

---

## 3. 概览

### GET `/api/stats`

```json
{
  "questions": 12, "drafts": 2, "confirmed": 10, "knowledge_points": 8,
  "cards": 15, "due": 3, "streak_days": 5, "today_reviews": 12,
  "accuracy_7d": 78.5, "quota_limit": 60, "quota_used": 2, "quota_left": 58,
  "ai_available": true, "plan": "free", "announcement": "",
  "forecast": { "overdue": 0, "days": [{ "date": "2026-11-30", "count": 3 }] }
}
```

---

## 4. AI 录入

### POST `/api/ingest/image`

`multipart/form-data`，字段名 `file`。

```json
{
  "questions": [{ "question_id": 15, "parsed": { "stem": "...", "answer": "..." } }],
  "count": 1,
  "source": "vision | local_ocr | cache | manual | mock",
  "warning": null,
  "image_path": "u1/202611/ab12.jpg",
  "image_url": "/api/questions/15/image"
}
```

- `source=manual` 表示未配置 AI 或识别失败，已保存为人工草稿；
- 一张图最多 10 道题；超出会被截断。

### POST `/api/ingest/batch`

`multipart/form-data`，字段名 `files`（可多个，≤ `EXAM_MAX_BATCH_FILES`）。

```json
{
  "results": [{ "filename": "p1.png", "count": 2, "questions": [], "source": "vision" }],
  "errors": [{ "filename": "p2.png", "error": "图片已损坏或无法解析" }],
  "total_questions": 2, "processed": 1
}
```

### POST `/api/ingest/text`

```json
{ "text": "求函数 $f(x)=x^2$ 在 $x=2$ 处的导数" }
```

返回结构同图片（无 image 字段）。

---

## 5. 题目与分类

### POST `/api/questions`（人工建题）

```json
{
  "stem": "已知 $f(x)=x^2$，求 $f'(2)$",
  "qtype": "fill", "options": [], "answer": "4", "analysis": "2x=4",
  "difficulty": 2, "subject": "数学", "knowledge_points": ["导数"],
  "status": "confirmed"
}
```

返回 `{ "question_id": 21, "status": "confirmed" }`。

### GET `/api/questions`

查询参数：`subject, status(draft|confirmed), kp_id, q, starred(0|1), limit(1-200), offset, order(created|difficulty)`。

```json
{
  "items": [{
    "id": 21, "qtype": "fill", "stem": "...", "options": [], "difficulty": 2,
    "status": "confirmed", "starred": 0, "subject": "数学",
    "knowledge_points": ["导数"], "created_at": "2026-11-30 12:00:00"
  }],
  "total": 1, "limit": 30, "offset": 0
}
```

### GET `/api/questions/{id}`

返回完整题目 + `sr_cards` + `image_url` + `preview`（卡片排程状态）。

### GET `/api/questions/{id}/image`

返回图片二进制（`image/jpeg`，`Cache-Control: private`）；非本人 404。

### PATCH `/api/questions/{id}`

```json
{
  "stem": "新题干", "answer": "4", "analysis": "...", "difficulty": 3,
  "status": "confirmed", "starred": 1, "qtype": "fill",
  "knowledge_points": ["导数", "切线"]
}
```

### POST `/api/questions/{id}/confirm` → `{ "ok": true, "status": "confirmed" }`

### DELETE `/api/questions/{id}` → `{ "ok": true }`（逻辑删除，同时清理复习卡）

### POST `/api/questions/bulk`

```json
{ "ids": [1, 2, 3], "action": "confirm | delete | star | unstar" }
```

返回 `{ "ok": true, "affected": 3 }`。

### GET `/api/questions/{id}/variants?n=3`

```json
{
  "question_id": 21,
  "variants": [
    { "source": "bank", "id": 9, "qtype": "fill", "stem": "...", "options": [], "difficulty": 2, "knowledge_points": [] },
    { "source": "ai", "qtype": "fill", "stem": "...", "options": [], "answer": "...", "analysis": "...", "difficulty": 3 }
  ],
  "from_bank": 1, "ai_generated": 2, "from_cache": false, "warning": null
}
```

### POST `/api/questions/save-variant`

请求体同人工建题（但 `stem` 必填），返回 `{ question_id, status: "draft" }`。

### GET `/api/categories`

```json
[{
  "subject": "数学", "count": 12,
  "kps": [{ "id": 3, "name": "导数", "count": 8, "mastery": 0.72, "status": "ok" }]
}]
```

### GET `/api/search?q=导数`

```json
{ "questions": [], "knowledge_points": [], "total": 0 }
```

---

## 6. 知识点维护

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/knowledge-points` | 列表（含题量/掌握度原料） |
| PATCH | `/api/knowledge-points/{id}` | `{ "name": "新名字" }`；重名返回 400 |
| POST | `/api/knowledge-points/merge` | `{ "source_ids": [1,2], "target_id": 3 }` |
| DELETE | `/api/knowledge-points/{id}` | 删除并解绑题目/卡片 |

---

## 7. 复习

### GET `/api/review/due?limit=50`

```json
[{
  "id": 7, "front": "导数定义？", "back": "极限……", "due": "2026-11-30 12:00:00",
  "ease": 2.5, "intv": 6, "repetitions": 2, "lapses": 0,
  "qid": 21, "stem": "...", "options": [], "qtype": "fill", "subject": "数学"
}]
```

### GET `/api/review/{card_id}/preview`

```json
{ "intervals": { "0": 1, "1": 1, "2": 1, "3": 1, "4": 6, "5": 6 },
  "ease": 2.5, "interval": 0, "repetitions": 0, "lapses": 0 }
```

### POST `/api/review/{card_id}/grade`

```json
{ "grade": 4 }
```

```json
{ "ok": true, "next_due": "2026-12-06 12:00:00",
  "preview": { "0": 1, "3": 1, "4": 15.2, "5": 15.2 }, "remaining": 2 }
```

### POST `/api/review/undo?card_id=7`

撤销 15 分钟内最近一次打分（不传 card_id 则撤销最近一张）。

### GET `/api/review/forecast?days=14` → `{ "overdue": 0, "days": [{ "date": "...", "count": 3 }] }`

### GET `/api/review/stats?days=90`

```json
{ "today_reviews": 12, "accuracy_7d": 78.5, "reviews_7d": 80,
  "streak_days": 5, "activity": [{ "date": "2026-11-30", "count": 12 }] }
```

---

## 8. 图谱与诊断

### GET `/api/graph`

```json
{
  "nodes": [{ "id": "kp:3", "kp_id": 3, "label": "导数", "group": "数学", "count": 8, "mastery": 0.72 }],
  "edges": [{ "source": "kp:3", "target": "kp:4", "weight": 2 }]
}
```

### GET `/api/diagnosis`

```json
{
  "points": [{
    "id": 3, "name": "导数", "subject": "数学", "mastery": 0.72,
    "reviews": 6, "lapses": 1, "qcount": 8, "status": "ok",
    "exam_acc": 0.66, "exam_n": 3
  }],
  "weak_points": [/* 含 priority 字段，按重要性降序 */],
  "predicted_score": 68.4,
  "subjects": [{ "subject": "数学", "mastery": 0.68, "qcount": 12, "points": 4, "weak": 1 }],
  "total_kp": 4, "reviewed_kp": 3, "untested_kp": 1, "coverage": 0.75,
  "avg_mastery": 0.68, "recommendations": ["……"]
}
```

---

## 9. 模考

### POST `/api/exam/generate`

```json
{ "n": 10, "mode": "weak", "time_limit_sec": 600, "kp_ids": null, "qtypes": ["choice", "fill"] }
```

`mode`: `weak`（薄弱点）/ `all`（全库）/ `wrong`（历史错题）/ `starred`（收藏）。

```json
{
  "session_id": 5, "total": 10, "mode": "weak",
  "time_limit_sec": 600, "expires_at": "2026-11-30 12:10:00",
  "ai_grading": true,
  "questions": [{ "id": 21, "qtype": "fill", "stem": "...", "options": [], "difficulty": 2, "knowledge_points": [], "image_path": null }]
}
```

### GET `/api/exam/active` → `{ "session": null }` 或进行中的会话摘要

### GET `/api/exam/history?limit=20` → 已完成会话列表

### GET `/api/exam/{session_id}`

未交卷：`{ "session": {...}, "submitted": false, "questions": [...], "answers": {"21":"4"}, "expires_at": "..." }`
已交卷：`{ "session": {...}, "submitted": true, "result": {...} }`

### POST `/api/exam/submit`

```json
{ "session_id": 5, "answers": { "21": "4", "22": "A" }, "duration_sec": 320, "ai_grade": true }
```

```json
{
  "session_id": 5, "total": 10, "graded": 9, "correct": 7, "score": 77.8,
  "pending": [{ "question_id": 23, "stem": "..." }],
  "details": [{ "id": 21, "your_answer": "4", "correct_answer": "4",
               "is_correct": true, "pending": false, "ai_feedback": null }]
}
```

- 重复提交幂等，返回同一结果；
- 主观题若无法自动判分则 `pending=1`，不计入分母，等待自评；
- `ai_grade=true` 时对主观题调用文本模型评分（≥0.7 视为正确）。

### POST `/api/exam/{session_id}/self-grade`

```json
{ "grades": { "23": true, "24": false } }
```

返回更新后的结果结构。

---

## 10. 导出与注销

| 方法 | 路径 | 内容 |
|---|---|---|
| GET | `/api/me/export` | 全量 JSON（含 user/subjects/kps/questions/cards/logs/exams/settings） |
| GET | `/api/me/export/markdown` | 可读 Markdown（按科目分组） |
| GET | `/api/me/export/anki` | Anki CSV（正面,背面,标签，带 BOM） |
| GET | `/api/me/export/csv` | 题库明细 CSV |
| DELETE | `/api/me` | 注销：`{ "password": "..." }`，永久删除全部数据与图片；**最后一个管理员不能自删**（返回 400） |

下载响应均带 `Content-Disposition: attachment`。

---

## 11. 管理员（需 `is_admin=1`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/admin/stats` | 用户/题目/活跃/趋势/引擎构成/AI 用量/设置 |
| GET | `/api/admin/users?q=&limit=&offset=` | 用户列表（含题量、今日题量、套餐、状态） |
| PATCH | `/api/admin/users/{id}` | `{ is_admin, is_active, plan, daily_limit }` |
| POST | `/api/admin/users/{id}/reset-password` | `{ "new_password": "..." }` |
| DELETE | `/api/admin/users/{id}` | 删除用户及其全部数据 |
| GET | `/api/admin/settings` | 全部运营设置 |
| PUT | `/api/admin/settings` | `{ "values": { ... } }`，返回 `updated/errors/values` |
| GET | `/api/admin/audit` | 操作审计（注册/登录/改密/管理操作） |
| GET | `/api/admin/usage?days=&user_id=` | AI 调用次数/tokens/估算成本 |

管理员不能修改或删除自己（避免误操作锁死后台）。

---

## 12. 静态页面

| 路径 | 说明 |
|---|---|
| `/` | H5 应用（no-cache） |
| `/static/*` | JS/CSS/图标（7 天缓存） |
| `/sw.js` | Service Worker（no-cache） |
| `/manifest.json` | PWA 清单 |
| `/favicon.ico` `/robots.txt` | 站点图标与爬虫规则 |
| `/terms` `/privacy` | 用户协议 / 隐私政策 |
