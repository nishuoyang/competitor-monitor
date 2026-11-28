# 竞品监控 API 镜像：只跑 /v1 与运维探针（Web 管理台不在本镜像内）。
#
#   docker build -t competitor-monitor-api .
#   docker run --rm -p 8080:8080 --env-file .env \
#       -v "$PWD/data:/app/data" competitor-monitor-api
#
# compose 用法见 docker-compose.yml。
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DB_PATH=/app/data/monitor.db

WORKDIR /app

# 依赖先装：只改代码时不必重装 scikit-learn / langgraph 这些大包。
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 非 root 运行；uid 1000 通常与 Linux 宿主机首个用户一致，便于挂载 data/。
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/data \
    && chown -R app:app /app
USER app

EXPOSE 8080

# /readyz 不鉴权；DB 不可达时返回 503 → 容器标 unhealthy。
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/readyz', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
