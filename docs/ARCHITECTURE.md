# 架构设计 · 备考 AI 笔记 v3.0

## 1. 总览

```
                       ┌──────────────────────────────┐
   手机 / 微信 / PC ──▶ │  Nginx (TLS / 限流 / 安全头)   │
                       └──────────────┬───────────────┘
                                      │ HTTP 127.0.0.1:8000
                       ┌──────────────▼───────────────┐
                       │  FastAPI (uvicorn × N)       │
                       │  ├─ 中间件：请求ID/安全头/日志 │
                       │  ├─ 鉴权：JWT(HS256)+版本号   │
                       │  ├─ 限流：SQLite 固定窗口     │
                       │  ├─ 业务：录入/题库/复习/诊断  │
                       │  ├─ 模考：组卷/判分/自评       │
                       │  └─ 静态：H5/PWA (零构建)      │
                       └───────┬──────────────┬───────┘
                               │              │
                    ┌──────────▼───┐   ┌──────▼─────────────┐
                    │ SQLite (WAL) │   │ 上传图片 (本地磁盘)  │
                    └──────────────┘   └────────────────────┘
                               │
                    ┌──────────▼────────────────────────────┐
                    │ 外部 AI（OpenAI 兼容协议，可选）        │
                    │ 视觉模型 / 文本模型                     │
                    └───────────────────────────────────────┘
```

设计原则：

1. **本地优先**：单机即可完整运行，无强制云依赖；数据可随时导出。
2. **零构建前端**：原生 JS + CSS，避免 Node 工具链与供应链风险；静态资源由应用直接托管。
3. **渐进增强**：没有 API Key 也能录入（人工草稿）；没有 OCR 也能识别（视觉模型）；没有 AI 也能复习/模考。
4. **多租户**：所有查询强制带 `user_id`；管理员接口单独鉴权并审计。
5. **可运维**：health/ready、结构化日志、请求 ID、备份校验、Docker/systemd 双路径。

## 2. 后端模块

| 模块 | 职责 | 关键设计 |
|---|---|---|
| `main.py` | 路由、中间件、依赖注入、静态托管 | 统一 `Ctx` 依赖；异常处理器输出中文提示；CSP/安全头 |
| `config.py` | 配置加载 | `.env` 零依赖解析；环境变量优先；类型/边界校验；`reload()` |
| `settings.py` | 运营设置 | DB 键值 + 默认值；管理员热更新；公开配置裁剪 |
| `db.py` | 数据访问 | 建表幂等 + 在线迁移；按 db 路径缓存初始化；统一时间格式；导出 |
| `auth.py` | 账号与令牌 | PBKDF2 260k；HS256 手写 JWT；`token_version` 失效机制 |
| `ratelimit.py` | 限流 | SQLite 固定窗口，多 worker 共享；可清理 |
| `images.py` | 图片管线 | magic bytes 校验；像素上限；EXIF 清除；转 JPEG；相对路径存储 |
| `ai_ingest.py` | 识别 | 三级路由（缓存→OCR→视觉）；重试/超时；多题解析；token 成本记账；降级草稿 |
| `prompts.py` | 提示词 | `{{KEY}}` 安全渲染，避免 LaTeX 花括号被 `str.format` 破坏 |
| `variants.py` | 举一反三 | 题库检索优先；LLM 补充；跨用户哈希缓存 |
| `review.py` | 间隔重复 | SM-2 变体；间隔上限/抖动/顽固卡；到期时间统一字符串 |
| `diagnosis.py` | 诊断 | 成功率平滑；ease/遗忘/衰减；融合模考正确率；优先级排序 |
| `exam.py` | 模考 | 组卷即落 item（可续考）；幂等交卷；主客观分离判分；自评重算 |
| `export.py` | 导出 | JSON/Markdown/Anki CSV/题库 CSV；BOM 兼容 Excel |
| `notify.py` | 推送 | 后台线程；超时；失败不影响主流程 |

## 3. 数据模型

```
users 1─n subjects 1─n knowledge_points 1─n question_kp n─1 questions
users 1─n review_cards 1─n review_logs
users 1─n exam_sessions 1─n exam_items n─1 questions
settings / user_settings / audit_logs / ai_usage / rate_limits
ingest_cache / variants_cache（跨用户，按内容哈希）
```

要点：

- `questions.status`：`draft / confirmed / deleted`（逻辑删除）。
- `review_cards.due`：本地时间字符串，可直接与 SQLite `datetime('now','localtime')` 比较。
- `review_logs` 保存打分前状态，支持 15 分钟内撤销。
- `exam_items` 唯一键 `(session_id, question_id)`，组卷时插入、交卷时更新，保证幂等与续考。
- `token_version` 自增使旧令牌立即失效（改密/登出/禁用都会触发）。
- 索引覆盖高频查询：`(user_id,status)`、`(user_id,due)`、`(question_id,kp_id)` 等。

### 迁移策略

`init_db()` 幂等执行 `CREATE TABLE IF NOT EXISTS`，再用 `PRAGMA table_info` 检查缺失列并
`ALTER TABLE ADD COLUMN`。唯一索引在老库有重复数据时会被跳过（不阻塞升级），
因此升级不需要停机脚本。`schema_migrations` 记录当前 API 版本。

## 4. 关键流程

### 4.1 图片录入

```
上传 → 大小校验 → magic bytes/像素校验 → EXIF 转正 + 压平白底 → 限长边压缩为 JPEG
     → 计算 sha256 → 命中 ingest_cache ? 复用 : (
          本地 OCR → 置信度/公式判定 → 文本模型 或 视觉模型 → JSON 解析/归一化 → 写缓存)
     → 逐题落库（question + kp + review_cards）→ 前端进入「待确认」
```

失败处理：AI 失败但有 OCR 文本 → 存人工草稿并提示；无文本则删除已保存图片并返回 502。

### 4.2 复习

```
due_cards(due <= now) → 展示正面 → 显示答案 → grade 0..5
→ SM-2 计算 ease/interval/repetitions/lapses/next_due
→ 写 review_logs(prev_* 用于撤销) → 更新知识点计数 → 下一张
```

### 4.3 模考

```
generate：候选题（薄弱/全部/错题/收藏/指定知识点）→ 随机抽样 → 建 session + items（顺序固定）
active   ：返回题目（不含答案）与已选答案 → 前端计时/答题卡/断点续考
submit   ：客观题自动判分；主观题 → AI 批改（可选）或 pending 自评
           → 幂等落库 → 计算 score（分母为已判分题数）→ 逐题讲评
self-grade：pending 题改为对/错 → 重算分数
```

### 4.4 成本控制链路

```
请求 → 限流(分钟级) → 配额(日级，套餐/用户/全局) → 哈希缓存 → 本地 OCR 预筛
     → 模型调用（重试）→ token 记账 → 管理后台成本看板
```

## 5. 安全模型

| 风险 | 措施 |
|---|---|
| 密码泄露 | PBKDF2-HMAC-SHA256（260k 迭代，随机盐），不存明文 |
| 令牌盗用 | HS256 签名 + 30 天有效期 + `token_version` 可全端失效 |
| 暴力破解 | 失败 5 次锁 15 分钟（按 IP+用户名），注册/登录 IP 限流 |
| 越权访问 | 所有查询带 `user_id`；图片路由校验归属；管理员二次校验 |
| XSS | 前端全部转义；公式渲染器只生成受控标签；CSP 禁止内联脚本 |
| CSRF | 使用 Bearer 头而非 Cookie，天然免疫表单型 CSRF |
| 上传攻击 | magic bytes 白名单、像素上限、随机文件名、目录隔离、非 root 运行 |
| 信息泄露 | 错误响应不含堆栈；密钥不落日志；图片响应 `private` 缓存 |
| 滥用成本 | 配额 + 限流 + 后台 AI 熔断 + 邀请码注册 |
| 传输安全 | Nginx HTTPS/HSTS（certbot）；容器内仅本机端口 |

## 6. 性能与容量

- 单机 2 worker 常驻约 200–300 MB；SQLite WAL 支持并发读写。
- 典型请求 < 20 ms；AI 录入取决于模型（5–60 s），前端超时 180 s。
- 估算：8 GB / 2 vCPU 可支撑数千注册用户、日活数百；瓶颈通常是模型配额而非服务器。
- 扩展路径：读写分离不需要，直接迁移到 PostgreSQL（`db.py` 为唯一访问层）；多实例需共享 `EXAM_SECRET_KEY` 与数据库，并把本地磁盘换成对象存储（`images.py` 可替换）。

## 7. 扩展点

| 需求 | 修改位置 |
|---|---|
| 换模型/多模型路由 | `ai_ingest.py` / `config.py` |
| 接入支付 | 新增 `billing.py` + `orders` 表 + `users.plan` 到期字段 |
| 班级/机构 | 新增 `orgs`、`org_members`，在 `db` 查询层加组织过滤 |
| 对象存储 | 替换 `images.save_bytes/resolve` |
| 邮件/短信 | 新增 `messaging.py`，在找回密码流程调用 |
| 前端换框架 | 保留 `/api` 契约即可（见 `docs/API.md`） |
