# 三個 stage：base（uv、psql）→ app（專案的 Python 環境：setup、api、web、七個 Celery worker、Airflow 起的臨時容器共用）、airflow。
# Airflow 的服務用最後的 airflow stage（只有 Airflow；每一步起 app 的臨時容器跑）。見 docker-compose.yml

# base：兩個 stage 共用的 uv 和 PostgreSQL 17 的用戶端（只裝一次、共用快取）
FROM python:3.12-slim AS base

# uv：跟本機一樣用 uv.lock 裝套件，版本完全一致
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv

# PostgreSQL 17 的用戶端：備份（scripts/backup_db.py 的 pg_dump）要和資料庫同一版；airflow-init 建 Airflow 的資料庫用 psql
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release && echo $VERSION_CODENAME)-pgdg main" \
    > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update && apt-get install -y --no-install-recommends postgresql-client-17 \
    && apt-get purge -y gnupg && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

FROM base AS app

WORKDIR /app

# UV_COMPILE_BYTECODE：先編譯成 .pyc，啟動比較快
# UV_LINK_MODE=copy：Docker 的檔案系統不能用 hardlink，避免警告
# UV_PROJECT_ENVIRONMENT：套件裝進 /opt/venv，不放在 /app，掛載程式碼時不會被蓋掉
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    TZ=Asia/Taipei

# 先只複製套件清單裝套件：程式碼改了、套件沒改時，這層用快取，不用重裝
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# 再複製程式碼，裝專案本身
COPY . .
RUN uv sync --frozen --no-dev

# ---------- Airflow（排程、流程控制）----------
# 只有 Airflow 自己（/opt/airflow-venv）和 DAG（加上 base 的 psql：airflow-init 建 Airflow 的資料庫用）。
# 不裝專案的套件、不放專案的程式：每一步用 DockerOperator 起專案 image（app）的臨時容器跑（課程的串法三）。
# docker-compose.yml 的 airflow-* 服務用這個 stage
FROM base AS airflow

ARG AIRFLOW_VERSION=3.4.0
# Airflow 照官方的 constraints 裝（版本全部鎖住）；docker provider：DockerOperator
RUN uv venv /opt/airflow-venv --python /usr/local/bin/python3.12 \
    && uv pip install --python /opt/airflow-venv/bin/python \
    "apache-airflow[postgres]==${AIRFLOW_VERSION}" apache-airflow-providers-standard apache-airflow-providers-docker \
    --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-${AIRFLOW_VERSION}/constraints-3.12.txt"
WORKDIR /app
COPY dags /app/dags
COPY scripts/airflow_init.sh /app/scripts/airflow_init.sh
ENV PATH="/opt/airflow-venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    TZ=Asia/Taipei \
    AIRFLOW_HOME=/opt/airflow
