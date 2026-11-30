# ---- 题库管理系统后端 Dockerfile ----
# Python 3.12 slim + WeasyPrint + 中文字体

FROM python:3.12-slim

# 安装系统依赖（WeasyPrint PDF 渲染 + 中文字体）
# 注意：python:3.12-slim 现在基于 Debian trixie，gdk-pixbuf 的开发包已改名
# （bookworm 起是 libgdk-pixbuf-2.0-dev，旧的 libgdk-pixbuf2.0-dev 已无候选）。
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libcairo2-dev \
    libpango1.0-dev \
    libgdk-pixbuf-2.0-dev \
    libffi-dev \
    fonts-noto-cjk \
    fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN groupadd --system qbank && useradd --system --gid qbank --home-dir /app --shell /usr/sbin/nologin qbank
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONPATH=/app

# Build the verified, pinned WAL-reset fix offline. The stock image's SQLite
# version is not a sufficient guarantee for concurrent export cancellation.
COPY vendor/sqlite/sqlite-amalgamation-3530400.zip ./vendor/sqlite/
COPY tools/build_sqlite.py ./tools/build_sqlite.py
RUN python tools/build_sqlite.py --output /opt/qbank-sqlite
ENV LD_LIBRARY_PATH=/opt/qbank-sqlite

# 安装 Python 依赖（利用 Docker 缓存）
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt \
    && pip check

# 复制应用代码
COPY --chown=qbank:qbank app/ ./app/
COPY --chown=qbank:qbank sqlite_runtime.py sitecustomize.py ./
COPY --chown=qbank:qbank alembic/ ./alembic/
COPY --chown=qbank:qbank alembic.ini .
COPY --chown=qbank:qbank tools/migrate.py ./tools/migrate.py
COPY --chown=qbank:qbank tools/audit_foreign_keys.py ./tools/audit_foreign_keys.py
COPY --chown=qbank:qbank tools/check_readiness.py ./tools/check_readiness.py

# New images contain empty runtime directories, never a developer database.
RUN mkdir -p /app/data /app/uploads /app/backups /app/logs \
    && chown -R qbank:qbank /app/data /app/uploads /app/backups /app/logs

USER qbank

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
