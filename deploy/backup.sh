#!/usr/bin/env bash
# ============================================================================
# 备考 AI 笔记 · 数据备份
#
# 特性：
#   - 使用 SQLite 在线 .backup（不锁业务，WAL 安全）
#   - 备份后立即做 PRAGMA integrity_check，损坏则报警退出
#   - 上传图片单独打包
#   - 生成 SHA256SUMS 便于校验
#   - 保留 14 天，可选 rclone 异地同步
#
# 用法：
#   bash deploy/backup.sh
#   RCLONE_REMOTE=gdrive:examnotes-backup bash deploy/backup.sh
# 恢复：
#   1) 停服务  2) gunzip db-*.sqlite.gz 覆盖 data/exam_notes.db
#   3) 解压 uploads-*.tar.gz 到 data/  4) 启服务
# ============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/examnotes}"
DATA_DIR="${DATA_DIR:-$APP_DIR/data}"
BACKUP_DIR="${BACKUP_DIR:-$APP_DIR/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
DB="${DB:-$DATA_DIR/exam_notes.db}"
TS="$(date +%F-%H%M%S)"

mkdir -p "$BACKUP_DIR"

if [ ! -f "$DB" ]; then
  echo "[examnotes-backup] 数据库不存在：$DB" >&2
  exit 1
fi

TMP_DB="$BACKUP_DIR/.db-$TS.tmp"
cleanup() { rm -f "$TMP_DB"; }
trap cleanup EXIT

echo "[examnotes-backup] $TS 开始备份 $DB"
# 在线一致性备份
sqlite3 "$DB" ".backup '$TMP_DB'"

# 完整性校验
CHECK="$(sqlite3 "$TMP_DB" 'PRAGMA integrity_check;' || true)"
if [ "$CHECK" != "ok" ]; then
  echo "[examnotes-backup] 备份完整性校验失败：$CHECK" >&2
  exit 2
fi

gzip -9 -c "$TMP_DB" > "$BACKUP_DIR/db-$TS.sqlite.gz"
rm -f "$TMP_DB"

if [ -d "$DATA_DIR/uploads" ]; then
  tar czf "$BACKUP_DIR/uploads-$TS.tar.gz" -C "$DATA_DIR" uploads
fi

(
  cd "$BACKUP_DIR"
  sha256sum db-"$TS".sqlite.gz uploads-"$TS".tar.gz > "SHA256SUMS-$TS.txt" 2>/dev/null || \
    sha256sum db-"$TS".sqlite.gz > "SHA256SUMS-$TS.txt"
)

# 清理过期备份
find "$BACKUP_DIR" -maxdepth 1 -name 'db-*.sqlite.gz' -mtime +"$KEEP_DAYS" -delete
find "$BACKUP_DIR" -maxdepth 1 -name 'uploads-*.tar.gz' -mtime +"$KEEP_DAYS" -delete
find "$BACKUP_DIR" -maxdepth 1 -name 'SHA256SUMS-*.txt' -mtime +"$KEEP_DAYS" -delete

# 可选异地备份
if [ -n "${RCLONE_REMOTE:-}" ] && command -v rclone >/dev/null 2>&1; then
  rclone copy "$BACKUP_DIR" "$RCLONE_REMOTE" --include "*-$TS*" || \
    echo "[examnotes-backup] rclone 同步失败（本地备份已保留）" >&2
fi

SIZE="$(du -h "$BACKUP_DIR/db-$TS.sqlite.gz" | cut -f1)"
COUNT="$(find "$BACKUP_DIR" -maxdepth 1 -name 'db-*.sqlite.gz' | wc -l)"
echo "[examnotes-backup] 完成：db-$TS.sqlite.gz ($SIZE)，当前保留 $COUNT 份"
