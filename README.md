# 备考 AI 笔记系统 · v3.0

> **拍照/粘贴题目 → AI 自动结构化 → 错题本 + 间隔重复 + 知识点图谱 + 薄弱点诊断 + 智能模考**
> 面向 C 端考生的移动端 H5/PWA，自带多用户后端，本地优先（SQLite），可私有化部署或公网运营。

<p>
  <b>零前端构建</b> · <b>零第三方 SaaS 依赖</b> · <b>可离线降级</b> · <b>多租户数据隔离</b> · <b>成本可控</b>
</p>

---

## 一、核心能力

| 模块 | 说明 |
|---|---|
| **AI 录入** | 拍照/截图/粘贴文字 → 视觉/文本大模型 → 题干、选项、答案、解析、难度、知识点、闪卡。**支持一图多题**（一张试卷识别多道），最多 10 题/图。 |
| **错题本** | 科目 → 知识点 → 题目三级分类，支持搜索、分页、收藏、批量确认/删除、在线编辑、原图查看。 |
| **间隔重复** | 内置 SM-2 变体（ease/间隔上限/抖动/顽固卡处理），每日到期队列、四档评分、**15 分钟内可撤销**、未来 7 天预测、连续打卡与正确率。 |
| **知识点图谱** | 按题目共现自动构图，Canvas 力导向布局，按掌握度着色，支持拖拽/缩放/点击下钻练习。 |
| **薄弱点诊断** | 掌握度模型 = 回忆成功率 × 难度因子 − 遗忘惩罚 × 时间衰减，融合模考正确率；输出预测得分、科目掌握度、优先级建议、90 天热力图。 |
| **智能模考** | 薄弱点/全库/历史错题/收藏四种组卷模式，**限时倒计时 + 断点续考 + 自动交卷**，客观题自动判分、主观题 AI 批改或自评，逐题讲评与历史成绩。 |
| **举一反三** | 先检索同知识点旧题（0 成本），不足再用文本模型生成变式；跨用户缓存，一题全平台只生成一次。 |
| **账号体系** | 注册/登录/改密/登出（旧令牌立即失效）、PBKDF2 密码哈希、邀请码、防爆破限流、管理员预置。 |
| **运营后台** | 用户管理（套餐/日限额/禁用/重置密码/删除）、运营设置热更新、AI 成本看板、识别引擎构成、14 天趋势、操作审计。 |
| **数据主权** | 一键导出 JSON / Markdown / Anki CSV / 题库 CSV；注销即彻底删除（含图片）。 |
| **PWA** | 可添加到主屏、离线壳缓存、安全响应头、CSP、深色模式、公式渲染（离线 MathLite）。 |

---

## 二、界面预览

| 录入 | 题库 |
|---|---|
| ![录入](docs/screenshots/ingest.png) | ![题库](docs/screenshots/bank.png) |
| **复习** | **诊断** |
| ![复习](docs/screenshots/review.png) | ![诊断](docs/screenshots/diagnose.png) |
| **模考** | **运营后台** |
| ![模考](docs/screenshots/exam.png) | ![运营后台](docs/screenshots/admin.png) |

> 截图由 `tools/ui_check.py` 在无头 Chrome 中自动生成（移动端 390×844）。

---

## 三、为什么是「可商业化」的

- **多租户隔离**：所有业务表带 `user_id`，跨用户访问返回 404；管理员操作留审计日志。
- **成本闸门**：每日 AI 配额（套餐 + 用户自定义 + 全局默认三级）、分钟级限流、上传大小/像素/文本长度上限、哈希去重缓存、本地 OCR 预筛、AI 一键熔断。
- **可运营**：注册开关、邀请码、公告、站点名、客服联系方式、套餐限额均可在后台热改，无需重启。
- **可运维**：systemd 加固、Nginx 安全头与限流、每日一致性备份 + 校验和、健康检查、结构化日志、Docker/Compose 一键起。
- **可合规**：用户协议/隐私政策模板、数据导出与删除、AI 第三方处理披露、无广告 Cookie、密码与令牌安全设计。
- **可交付**：56 个后端自动化测试 + 11 个前端公式渲染测试 + 52 项端到端冒烟检查 + 无头浏览器 UI 巡检（截图 + JS/CSP 异常检测）。

---

## 四、快速开始（3 分钟）

### 方式 A：Windows 本地（推荐先用这个）

```powershell
cd 备考AI笔记系统

# 1) 安装依赖（Python 3.11+）
pip install -r backend/requirements.txt

# 2) 配置（二选一）
copy .env.example .env
#   编辑 .env，填 EXAM_API_KEY；不填也能启动（AI 录入降级为人工草稿）

# 3) 启动
python -m backend.app.main
#    或双击 start-backend.bat
```

浏览器打开 <http://localhost:8000>，**注册的第一个账号自动成为管理员**。

> 手机访问：手机与电脑同一 WiFi，打开 `http://<电脑IP>:8000`（Windows 防火墙放行 8000）。
> 微信内访问：部署到公网后把 HTTPS 链接发到微信即可，无需安装 App。

### 方式 B：Linux 一键部署

```bash
sudo -E APP_DIR=/opt/examnotes DOMAIN=notes.example.com EMAIL=you@example.com \
     bash deploy/setup.sh
# 编辑 /opt/examnotes/.env 填入 EXAM_API_KEY
sudo systemctl restart examnotes
```
脚本会创建独立 `examnotes` 用户、虚拟环境、systemd 服务、Nginx 反代、HTTPS（certbot）、每日备份。详见 [docs/OPS.md](docs/OPS.md)。

### 方式 C：Docker Compose

```bash
cp .env.example .env      # 填 EXAM_API_KEY 与 EXAM_SECRET_KEY
docker compose up -d --build
# 访问 http://服务器IP/  （生产请在前面加 TLS：Caddy / 云负载均衡 / certbot）
```

---

## 五、配置

### 4.1 环境变量（`.env` 或系统环境变量，优先级最高）

| 变量 | 默认 | 说明 |
|---|---|---|
| `EXAM_API_KEY` | 空 | **模型密钥**。空 → AI 降级为人工草稿（应用仍可用） |
| `EXAM_BASE_URL` | 通义千问兼容地址 | 兼容 OpenAI 协议的接口地址 |
| `EXAM_VISION_MODEL` | `qwen3-vl-plus` | 视觉模型（图片识别） |
| `EXAM_TEXT_MODEL` | `qwen-plus` | 文本模型（整理/变式/批改） |
| `EXAM_AI_MODE` | `auto` | `auto` / `mock`（演示测试）/ `off` |
| `EXAM_AI_TIMEOUT` / `EXAM_AI_RETRIES` | 90 / 2 | 调用超时与重试 |
| `EXAM_DATA_DIR` | `backend/data` | 数据目录（SQLite + 上传图片） |
| `EXAM_DB_PATH` | `$DATA_DIR/exam_notes.db` | 数据库路径 |
| `EXAM_SECRET_KEY` | 自动生成 | **令牌签名密钥，多实例/换机必须固定** |
| `EXAM_TOKEN_DAYS` | 30 | 登录有效期 |
| `EXAM_ADMIN_USERNAME` / `_PASSWORD` | 空 | 首次启动创建管理员；已存在只提升权限，不覆盖已改密码 |
| `EXAM_ADMIN_RESET_PASSWORD` | `false` | 设为 `true` 重启一次，强制把管理员密码同步为上面的值（找回密码用） |
| `EXAM_DAILY_LIMIT` | 60 | 每用户每日 AI 录入上限 |
| `EXAM_MAX_UPLOAD_MB` | 8 | 单图上限 |
| `EXAM_MAX_TEXT_CHARS` | 12000 | 单段文本上限 |
| `EXAM_MAX_BATCH_FILES` | 6 | 单次批量图片数 |
| `EXAM_MAX_IMAGE_PIXELS` | 40000000 | 防解压炸弹 |
| `EXAM_LOCAL_OCR` | `auto` | 本地 OCR 预筛开关（需装 OCR 依赖） |
| `EXAM_NOTIFY_TYPE` / `_TOKEN` | `none` | pushplus / wecom 推送 |
| `EXAM_RATE_LIMIT` | `true` | 限流开关（生产务必开启） |
| `EXAM_ENABLE_DOCS` | `false` | `/api/docs` 开关（开启需能访问 jsDelivr CDN） |
| `EXAM_CORS_ORIGINS` | 空 | 跨域白名单（同源 H5 留空） |

完整模板见 [`.env.example`](.env.example)。

### 4.2 运营设置（登录后台 → 「运营后台 → 设置」，立即生效）

站点名称、公告、客服联系方式、开放注册、邀请码、默认每日限额、各套餐限额、单图上限、AI 开关、维护模式。

优先级：**环境变量 > 后台设置 > config.json > 默认值**（密钥类只认环境变量）。

---

## 六、目录结构

```
备考AI笔记系统/
├─ backend/
│  ├─ app/
│  │  ├─ main.py          # FastAPI 应用、路由、中间件、静态托管
│  │  ├─ db.py            # SQLite 数据层（建表/迁移/查询/导出）
│  │  ├─ auth.py          # 密码哈希、JWT、账号策略
│  │  ├─ config.py        # 配置加载（.env / 环境变量 / config.json）
│  │  ├─ settings.py      # 运营设置（DB 热更新）
│  │  ├─ ratelimit.py     # 数据库限流（多 worker 安全）
│  │  ├─ images.py        # 图片校验/压缩/EXIF 清理/存储
│  │  ├─ ai_ingest.py     # AI 识别、多题解析、重试、成本记账
│  │  ├─ prompts.py       # 提示词（安全占位符渲染）
│  │  ├─ local_ocr.py     # 本地 OCR 预筛（可选依赖）
│  │  ├─ variants.py      # 举一反三（检索 + 生成 + 缓存）
│  │  ├─ review.py        # SM-2 排程
│  │  ├─ diagnosis.py     # 掌握度 / 预测分 / 建议
│  │  ├─ exam.py          # 组卷 / 判分 / 自评 / 续考
│  │  ├─ export.py        # JSON / Markdown / Anki / CSV 导出
│  │  ├─ notify.py        # 异步推送
│  │  └─ schemas.py       # Pydantic 请求模型
│  └─ tests/              # 66 个 pytest 用例
├─ frontend/              # 移动端 H5/PWA（零构建原生 JS）
│  ├─ index.html  app.js  math.js  style.css  sw.js  manifest.json
│  ├─ icon-*.png  favicon.ico  terms.html  privacy.html
│  └─ tests/              # MathLite 公式渲染测试（node）
├─ deploy/                # systemd / nginx / 部署与备份脚本
├─ docs/                  # 架构、API、运维、商业化文档
├─ tools/                 # 图标生成、后端全量验收、端到端冒烟、无头浏览器巡检、AI 自检
├─ Dockerfile  docker-compose.yml
├─ config.json            # 非敏感默认配置
├─ .env.example
└─ README.md  LICENSE  CHANGELOG.md
```

> `java/`、`python/` 是 v1 的 Obsidian 桥接原型，保留但 v3 不再依赖；`run.bat` 仅用于 v1。

---

## 七、测试与验收

```powershell
# 后端（无需网络/真实模型，mock 模式）
pip install -r backend/requirements-dev.txt
python -m pytest backend/tests -q

# 前端公式渲染
node frontend/tests/math.test.mjs

# 后端全量验收（94 项；仅用于全新测试库，会创建用户并改设置）
python tools/backend_check.py --base http://127.0.0.1:8160 --yes

# 端到端 API 冒烟（需先启动服务，mock 模式）
powershell -ExecutionPolicy Bypass -File tools/smoke_test.ps1

# AI 配置自检（列出可用模型；--test 会做一次最小调用）
python tools/check_ai.py --test

# 无头浏览器 UI 巡检（Chrome/Edge；截图 + JS/CSP 异常检测）
python tools/ui_check.py --base http://127.0.0.1:8000 --out .testdata/ui
```

当前基线：**66 passed**（后端）、**11 passed**（公式）、**94 passed**（后端全量验收）、**52 passed**（API 冒烟）、**39 passed**（无头浏览器 UI 巡检，含截图与 JS/CSP 异常检测）。

---

## 八、升级说明（v2.1 → v3.0）

- 旧库自动迁移：新增 `starred / updated_at / token_version / plan / daily_limit / suspended / ai_feedback` 等列，**无需手动改表**。
- 时间格式统一为 `YYYY-MM-DD HH:MM:SS`；旧 ISO 数据仍可读取。
- 接口变化：`GET /api/questions` 返回 `{items,total,limit,offset}`（原为数组）；新增大量接口，见 [docs/API.md](docs/API.md)。
- 前端为全新重写（深色模式、公式渲染、模考计时、后台管理）；旧版本地缓存会自动更新。
- **升级前务必备份**：`bash deploy/backup.sh`。

---

## 九、上线前需要你提供的内容

> 代码已经按「无需密钥也能跑」设计，下列 1–4 是正式运营的最低要求，5–8 视你的商业模式。

| # | 内容 | 用途 | 是否必须 |
|---|---|---|---|
| 1 | **大模型 API Key**（通义千问/DeepSeek/智谱等，兼容 OpenAI 协议） | AI 识别、变式、批改 | 要自动识别则必须；不填可人工录入 |
| 2 | **域名 + 已备案服务器** | 微信内访问、HTTPS | 公网运营必须（国内需 ICP 备案） |
| 3 | `EXAM_SECRET_KEY` | 令牌签名（可用命令生成，**保持固定**） | 必须（部署脚本会自动生成） |
| 4 | 运营主体名称、客服邮箱/微信 | 用户协议、隐私政策、客服入口 | 必须（模板中已留占位） |
| 5 | 支付渠道商户号/密钥（微信支付、支付宝、Stripe） | 订阅收费 | 二期；当前用邀请码/人工开通套餐 |
| 6 | 短信/邮件服务 | 自助找回密码 | 可选；当前由管理员重置 |
| 7 | 对象存储或异地备份（rclone/S3） | 灾备 | 可选但强烈建议 |
| 8 | ICP 备案号、公安备案、算法备案/生成式 AI 合规材料 | 合规展示与审核 | 国内公网运营必须 |

**不建议**把任何密钥写进 `config.json` 或提交到 Git：请使用 `.env`（已 gitignore）或 systemd/容器环境变量。

---

## 十、路线图

- [ ] 订阅计费闭环（支付回调、订单、发票、套餐到期降级）
- [ ] 班级/机构多租户（组织、教师端、作业与学情看板）
- [ ] PDF/整卷批量导入与自动切题
- [ ] 知识图谱链接预测（ODIN 思路）与前置知识推荐
- [ ] 语音录入与朗读复习
- [ ] 微信小程序原生版
- [ ] 对象存储与 CDN 加速（大流量场景）

---

## 十一、文档索引

- [架构设计](docs/ARCHITECTURE.md)
- [API 参考](docs/API.md)
- [部署与运维手册](docs/OPS.md)
- [更新日志](CHANGELOG.md)

> 商业化与成本模型、v1 历史落地方案属于内部资料，未随本仓库发布。

---

## 十二、许可

商业授权软件，详见 [LICENSE](LICENSE)。第三方开源组件许可见各自依赖包。
