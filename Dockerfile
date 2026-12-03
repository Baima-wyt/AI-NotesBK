# ============================================================================
# 备考 AI 笔记 · 生产镜像
# 构建：docker build -t examnotes:3.0.0 .
# 运行：docker run -d -p 8000:8000 --env-file .env -v examnotes-data:/data examnotes:3.0.0
# ============================================================================
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    EXAM_DATA_DIR=/data \
    EXAM_HOST=0.0.0.0 \
    EXAM_PORT=8000

WORKDIR /app

# 仅安装运行期需要的系统包（curl 供健康检查；tini 让信号正确传递）
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl tini \
    && rm -rf /var/lib/apt/lists/*

# 先装依赖，利用镜像层缓存
COPY backend/requirements.txt backend/requirements-ocr.txt ./backend/
RUN pip install --no-cache-dir -r backend/requirements.txt

# 再拷贝代码
COPY backend ./backend
COPY frontend ./frontend
COPY config.json ./config.json

# 非 root 运行
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /data/uploads \
    && chown -R app:app /app /data

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "backend.app.main:app", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "2", "--proxy-headers", "--forwarded-allow-ips", "*"]
