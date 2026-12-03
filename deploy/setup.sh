#!/usr/bin/env bash
# ============================================================================
# 备考 AI 笔记 · 一键部署（Ubuntu 22.04 / 24.04，Debian 12+）
#
# 用法：
#   sudo -E APP_DIR=/opt/examnotes DOMAIN=notes.example.com bash deploy/setup.sh
#   可选：WITH_OCR=1（安装本地 OCR 预筛，约 200MB）
#         EMAIL=you@example.com（自动申请 Let's Encrypt 证书）
#
# 幂等：可重复执行；不会覆盖已有 .env 与数据。
# ============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/examnotes}"
DOMAIN="${DOMAIN:-your-domain.com}"
SERVICE_USER="${SERVICE_USER:-examnotes}"
DATA_DIR="${DATA_DIR:-$APP_DIR/data}"
WITH_OCR="${WITH_OCR:-0}"
EMAIL="${EMAIL:-}"

say() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[警告] %s\033[0m\n' "$*"; }

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 root 或 sudo 运行：sudo -E bash deploy/setup.sh" >&2
  exit 1
fi

say "1/8 安装系统依赖"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip nginx sqlite3 curl ca-certificates

if [ ! -f "$APP_DIR/backend/app/main.py" ]; then
  echo "未在 $APP_DIR 找到项目代码。请先把代码放到 $APP_DIR 再执行本脚本。" >&2
  exit 1
fi

say "2/8 创建运行用户与目录"
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "/var/lib/$SERVICE_USER" \
          --shell /usr/sbin/nologin "$SERVICE_USER"
fi
mkdir -p "$DATA_DIR/uploads" "$APP_DIR/backups"
# 代码目录归运行用户所有，避免 www-data 权限问题（旧版部署的常见坑）
chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR"
chmod 750 "$APP_DIR"
chmod +x "$APP_DIR"/deploy/*.sh

say "3/8 创建虚拟环境并安装依赖"
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -U -q pip wheel
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/backend/requirements.txt"
if [ "$WITH_OCR" = "1" ]; then
  "$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/backend/requirements-ocr.txt" || warn "OCR 依赖安装失败，将自动降级为视觉模型"
fi
chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/.venv"

say "4/8 生成 .env（不覆盖已有文件）"
if [ ! -f "$APP_DIR/.env" ]; then
  SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  cat > "$APP_DIR/.env" <<EOF
# ===== 必填：模型 API Key（通义千问 / DeepSeek / 智谱等兼容 OpenAI 协议的服务）=====
EXAM_API_KEY=
EXAM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EXAM_VISION_MODEL=qwen-vl-max
EXAM_TEXT_MODEL=qwen-plus

# ===== 存储 =====
EXAM_DATA_DIR=$DATA_DIR
EXAM_DB_PATH=$DATA_DIR/exam_notes.db

# ===== 安全（自动生成，请勿外泄；换机必须沿用同一个值）=====
EXAM_SECRET_KEY=$SECRET_KEY
EXAM_TOKEN_DAYS=30

# ===== 运营 =====
EXAM_REGISTER_OPEN=true
EXAM_INVITE_CODE=
EXAM_DAILY_LIMIT=60
EXAM_MAX_UPLOAD_MB=8

# ===== 服务 =====
EXAM_HOST=127.0.0.1
EXAM_PORT=8000
EXAM_ACCESS_LOG=true
EXAM_RATE_LIMIT=true
EOF
fi
chown "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/.env"
chmod 600 "$APP_DIR/.env"

say "5/8 安装 systemd 服务"
# 单元文件使用 @APP_DIR@ 占位符（WorkingDirectory/EnvironmentFile/ExecStart/ReadWritePaths 同一来源）
if ! grep -q '@APP_DIR@' "$APP_DIR/deploy/examnotes.service"; then
  warn "deploy/examnotes.service 中没有 @APP_DIR@ 占位符，请确认是否为旧版本文件"
fi
sed -e "s#@APP_DIR@#$APP_DIR#g" -e "s/^User=examnotes/User=$SERVICE_USER/" \
    -e "s/^Group=examnotes/Group=$SERVICE_USER/" \
    "$APP_DIR/deploy/examnotes.service" > /etc/systemd/system/examnotes.service
if grep -q '@APP_DIR@' /etc/systemd/system/examnotes.service; then
  echo "systemd 单元仍存在未替换的 @APP_DIR@，请检查 $APP_DIR/deploy/examnotes.service" >&2
  exit 1
fi
systemctl daemon-reload
systemctl enable examnotes >/dev/null
systemctl restart examnotes

say "6/8 配置 Nginx 反向代理"
sed -e "s/your-domain.com/$DOMAIN/g" "$APP_DIR/deploy/nginx.conf" \
    > /etc/nginx/sites-available/examnotes
ln -sf /etc/nginx/sites-available/examnotes /etc/nginx/sites-enabled/examnotes
rm -f /etc/nginx/sites-enabled/default
nginx -t

say "7/8 申请 HTTPS 证书（可选）"
if [ -n "$EMAIL" ] && [ "$DOMAIN" != "your-domain.com" ]; then
  apt-get install -y -qq certbot python3-certbot-nginx
  certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL" --redirect || \
    warn "证书申请失败（域名是否已解析到本机？），可稍后手动执行 certbot --nginx -d $DOMAIN"
else
  warn "未提供 EMAIL，跳过自动 HTTPS。请手动执行：certbot --nginx -d $DOMAIN"
fi
systemctl reload nginx

say "8/8 配置每日备份"
cat > /etc/cron.d/examnotes-backup <<EOF
# 每日 03:20 备份 SQLite + 上传目录，保留 14 天
20 3 * * * $SERVICE_USER APP_DIR=$APP_DIR DATA_DIR=$DATA_DIR BACKUP_DIR=$APP_DIR/backups $APP_DIR/deploy/backup.sh >> /var/log/examnotes-backup.log 2>&1
EOF
chmod 644 /etc/cron.d/examnotes-backup
touch /var/log/examnotes-backup.log
chown "$SERVICE_USER:$SERVICE_USER" /var/log/examnotes-backup.log

# 健康检查
sleep 2
if curl -fsS http://127.0.0.1:8000/api/health >/dev/null; then
  echo
  echo "✅ 部署完成，服务健康。"
else
  echo
  warn "服务未通过健康检查，请查看：journalctl -u examnotes -n 50 --no-pager"
fi

cat <<EOF

下一步（必做）：
  1. 编辑 $APP_DIR/.env 填入 EXAM_API_KEY（视觉/文本模型密钥）
  2. sudo systemctl restart examnotes
  3. 浏览器打开 http://$DOMAIN ，注册的第一个账号自动成为管理员
  4. 登录后在「运营后台 → 设置」按需调整限额、邀请码、公告
  5. 上线检查清单见 docs/OPS.md

常用命令：
  journalctl -u examnotes -f          # 查看日志
  sudo systemctl restart examnotes    # 重启
  bash $APP_DIR/deploy/backup.sh      # 手动备份
EOF
