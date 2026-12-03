# 部署与运维手册 · 备考 AI 笔记 v3.0

## 1. 环境要求

| 项 | 最低 | 推荐 |
|---|---|---|
| CPU / 内存 | 1 核 1 GB | 2 核 2 GB+（8 GB 可跑数千用户） |
| 系统 | Ubuntu 22.04 / Debian 12 / 任意 Linux | Ubuntu 24.04 LTS |
| Python | 3.11 | 3.12 |
| 磁盘 | 5 GB | 20 GB+（图片与备份） |
| 网络 | 出网访问模型 API | 国内服务器 + 已备案域名 |

Windows 也可直接运行（`python -m backend.app.main`），适合个人/小范围使用；公网运营建议 Linux + Nginx。

---

## 2. 三种部署方式

### 2.1 一键脚本（推荐）

```bash
# 先把代码放到 /opt/examnotes（git clone / scp / rsync 均可）
sudo -E APP_DIR=/opt/examnotes DOMAIN=notes.example.com EMAIL=you@example.com \
     bash deploy/setup.sh
```

脚本做这些事（幂等）：

1. 安装 `python3-venv / nginx / sqlite3 / curl`；
2. 创建系统用户 `examnotes`（非 root，非 www-data）；
3. 建虚拟环境并安装依赖（`WITH_OCR=1` 额外装本地 OCR）；
4. 生成 `.env`（自动生成 `EXAM_SECRET_KEY`，权限 600）；
5. 安装 systemd 服务（`ProtectSystem=strict`、`MemoryMax=1G` 等加固）；
6. 配置 Nginx（安全头、限流、静态缓存、上传上限）；
7. 可选 certbot 自动 HTTPS；
8. 安装每日 03:20 备份 cron。

完成后：

```bash
sudo nano /opt/examnotes/.env      # 填 EXAM_API_KEY
sudo systemctl restart examnotes
curl -fsS http://127.0.0.1:8000/api/health
```

### 2.2 Docker Compose

```bash
cp .env.example .env
# 必填 EXAM_API_KEY；生成并固定 EXAM_SECRET_KEY
python -c "import secrets; print(secrets.token_hex(32))"

docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8000/api/health
```

- 数据在命名卷 `examnotes-data`（容器内 `/data`）；
- 只监听 `127.0.0.1:8000`，公网入口由前置 Nginx/Caddy/云 LB 终止 TLS；
- 自带 Nginx 容器（80）使用 `deploy/nginx.docker.conf`，生产请加 443 证书或换成 Caddy。

备份容器数据：

```bash
docker run --rm -v examnotes-data:/data -v "$PWD/backups:/backup" alpine \
  tar czf /backup/data-$(date +%F).tar.gz -C /data .
```

### 2.3 手动（systemd）

```bash
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
sudo useradd --system --home-dir /var/lib/examnotes --shell /usr/sbin/nologin examnotes
sudo mkdir -p /opt/examnotes/data/uploads /opt/examnotes/backups
sudo chown -R examnotes:examnotes /opt/examnotes
sudo -u examnotes .venv/bin/python -m backend.app.main   # 先前台验证
```

再参考 `deploy/examnotes.service` 与 `deploy/nginx.conf`。

> 单元文件里的安装目录写成 `@APP_DIR@` 占位符，**不要直接 `cp`**，否则占位符会原样留在
> `/etc/systemd/system/examnotes.service` 里（`WorkingDirectory` 不存在 → 服务起不来）：
>
> ```bash
> APP_DIR=/opt/examnotes
> sed -e "s#@APP_DIR@#$APP_DIR#g" deploy/examnotes.service \
>     | sudo tee /etc/systemd/system/examnotes.service >/dev/null
> sudo systemctl daemon-reload && sudo systemctl enable --now examnotes
> ```
>
> `WorkingDirectory` / `EnvironmentFile` / `ExecStart` / `ReadWritePaths` 四处同源；
> 在 `ProtectSystem=strict` 下漏改 `ReadWritePaths` 会让 SQLite 写入失败。

---

## 3. 进程管理

```bash
sudo systemctl status examnotes
sudo systemctl restart examnotes
sudo journalctl -u examnotes -f        # 实时日志
sudo journalctl -u examnotes --since "1 hour ago" | grep ERROR
```

服务以 `examnotes` 用户运行；代码目录只读（`ProtectSystem=strict`），
仅 `data/` 与 `backups/` 可写。**不要**把数据目录放到 `/tmp`（重启丢失）。

---

## 4. 备份与恢复

### 4.1 自动备份

`deploy/backup.sh` 每次执行：

1. `sqlite3 .backup` 在线一致性备份（不锁业务）；
2. `PRAGMA integrity_check` 校验，失败立即退出并告警；
3. gzip 压缩数据库 + 打包 uploads；
4. 生成 `SHA256SUMS-*.txt`；
5. 保留 14 天；可选 `RCLONE_REMOTE=` 异地同步。

```bash
bash deploy/backup.sh
ls -lh /opt/examnotes/backups/
```

**恢复演练（建议每季度一次）：**

```bash
sudo systemctl stop examnotes
cd /opt/examnotes
cp data/exam_notes.db data/exam_notes.db.bak          # 先留底
gunzip -c backups/db-2026-11-30-032000.sqlite.gz > /tmp/restore.db
sqlite3 /tmp/restore.db "PRAGMA integrity_check;"      # 期望 ok
mv /tmp/restore.db data/exam_notes.db
chown examnotes:examnotes data/exam_notes.db
tar xzf backups/uploads-2026-11-30-032000.tar.gz -C data/
sudo systemctl start examnotes
curl -fsS http://127.0.0.1:8000/api/health
```

### 4.2 迁移到新服务器

1. 新机部署代码与依赖；
2. 老机执行备份，把 `db-*.sqlite.gz` + `uploads-*.tar.gz` 拷到新机；
3. 新机 `.env` **沿用同一个 `EXAM_SECRET_KEY`**（否则所有用户需重新登录）；
4. 按 4.1 恢复数据；
5. 切换 DNS 并验证；老机保留 7 天再下线。

---

## 5. 升级

```bash
cd /opt/examnotes
bash deploy/backup.sh                 # 1) 先备份
git pull                              # 2) 拉代码（或 rsync）
.venv/bin/pip install -r backend/requirements.txt   # 3) 依赖
sudo systemctl restart examnotes      # 4) 重启（自动迁移数据库）
curl -fsS http://127.0.0.1:8000/api/health
journalctl -u examnotes -n 100 --no-pager | grep -i error
```

- 数据库迁移是幂等的 `ALTER TABLE`，不需要停机脚本；
- 前端带版本查询串（`?v=3.0.0`），刷新即生效；Service Worker 会提示新版本；
- 回滚：`git checkout <旧版本>` + 依赖还原 + 恢复备份。

---

## 6. 监控与告警

最低配：

- **存活**：`GET /api/health` 每 60s（systemd/云监控/UptimeRobot）；
- **就绪**：`GET /api/ready` 包含数据库检查；
- **磁盘**：`df -h /opt/examnotes`；备份目录增长；
- **日志错误**：`journalctl -u examnotes | grep -c ERROR`；
- **成本**：后台「运营后台 → 总览」的 AI 用量与今日引擎构成。

推荐接入：

| 项 | 方案 |
|---|---|
| 进程/端口 | Prometheus node_exporter + blackbox_exporter |
| 日志 | journald → Loki / 云日志 |
| 告警 | 健康检查失败、5xx 比例、磁盘 >80%、备份失败 |
| 应用指标 | 后续可加 `/api/metrics`（需引入 prometheus_client） |

---

## 7. 常见问题排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 启动即退出，日志 `Permission denied: /opt/examnotes/data` | 目录属主不对（旧版用 www-data） | `chown -R examnotes:examnotes /opt/examnotes` |
| 502 Bad Gateway | 后端未起 / 端口不符 | `systemctl status examnotes`；检查 `EXAM_PORT` 与 Nginx upstream |
| 上传 413 | Nginx `client_max_body_size` 小于后端上限 | 调大 Nginx（默认 12m）或调小 `EXAM_MAX_UPLOAD_MB` |
| 识别 502 | 模型 Key 错误 / 余额不足 / 网络不通 | 看日志中的上游错误；先用 `/api/public/config` 确认 `ai_available` |
| 识别报 `404 Model not exist` | 模型 ID 在当前账号/区域不存在或未开通 | 运行 `python tools/check_ai.py` 查看可用模型，更新 `EXAM_VISION_MODEL` / `EXAM_TEXT_MODEL` 后重启 |
| 识别报 401 / invalid_api_key | Key 无效或没有该模型权限 | 检查 `EXAM_API_KEY`；在服务商控制台确认模型已开通 |
| 识别报 429 / limit_requests | 模型并发或额度受限 | 降并发、稍后重试、提升套餐；文本模型可换 `qwen-plus` |
| 识别慢（>60s） | 视觉模型排队 | 调 `EXAM_AI_TIMEOUT`、换模型、或启用本地 OCR 预筛 |
| 429 频繁 | 触发配额/限流 | 后台提额；或调整 `EXAM_DAILY_LIMIT`；检查是否多人共用账号 |
| 429 登录锁定 | 失败 5 次 | 等 15 分钟，或 `DELETE FROM rate_limits` 清理 |
| `database is locked` | 备份/迁移与写入冲突 | 已设 WAL + busy_timeout=10s；避免用其他工具长时间写锁 |
| 页面白屏 | JS 版本不匹配 / 缓存 | 强制刷新；检查 `/static/app.js?v=` 与 `sw.js` 版本 |
| 微信内打不开 | 未备案 / 非 HTTPS / 域名被拦 | 完成 ICP 备案、配置证书、检查微信域名拦截 |
| 修改密码后被踢下线 | 预期行为（token_version 自增） | 前端已自动替换新令牌；其他设备需重新登录 |

---

## 8. 安全上线检查清单

- [ ] `.env` 权限 600，属主为运行用户，且未提交到 Git
- [ ] `EXAM_SECRET_KEY` 已固定为强随机值（非默认、非空）
- [ ] HTTPS 已启用，HTTP 自动跳转，HSTS 生效
- [ ] 修改了默认管理员密码（或使用 `EXAM_ADMIN_*` 预置强密码）
- [ ] `EXAM_REGISTER_OPEN` 与邀请码策略符合商业计划
- [ ] `EXAM_DAILY_LIMIT` 按预算设置；后台成本看板有数据
- [ ] 每日备份 cron 生效，且做过一次恢复演练
- [ ] 服务器防火墙仅开放 22/80/443；8000 不对公网
- [ ] 已配置登录失败告警与磁盘告警
- [ ] 用户协议、隐私政策已替换占位信息并经法务审核
- [ ] 国内公网：ICP 备案、公安备案、算法备案/安全评估（如涉及生成式 AI 服务）
- [ ] 日志中不含密码、令牌、API Key（当前实现已避免）

---

## 9. 容量与调优

| 场景 | 建议 |
|---|---|
| < 50 用户 | 1 worker，1 GB 内存足够 |
| 50–2000 用户 | 2 workers，2 GB，SQLite WAL |
| > 2000 活跃 | 迁移 PostgreSQL（`db.py` 单点替换）+ 对象存储 + 多实例 |
| 图片很多 | 定期归档 uploads；或接对象存储 + CDN |
| AI 成本高 | 开本地 OCR、降低配额、用更便宜文本模型、开启去重缓存 |

可调参数：

```ini
MemoryMax=1G            # systemd
--workers 2             # uvicorn（SQLite 下不建议 >4）
EXAM_AI_TIMEOUT=90
EXAM_LOCAL_OCR=auto
EXAM_LOCAL_OCR_MIN_CONF=0.85
```

---

## 10. 日志与审计

- 应用日志：stdout → journald；每条含 `rid`（请求 ID），可回传用户报错时的 `request_id` 定位。
- 访问日志：默认开启（`EXAM_ACCESS_LOG=false` 可关，交给 Nginx）。
- 审计日志：注册/登录/改密/管理操作写入 `audit_logs`，后台「日志」页可查。
- 建议保留：应用日志 14 天、审计 180 天、备份 14 天。
