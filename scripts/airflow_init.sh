#!/bin/sh
# airflow-init（docker compose）：Airflow 自己的資料庫（和專案同一個 PostgreSQL，另一個資料庫 airflow）→ 建 Airflow 的表
# → 登入密碼（.env 的 AIRFLOW_PASSWORD）寫進 SimpleAuthManager 的密碼檔。
# 每次啟動都跑：已經有的就跳過，可以重複跑。
set -e
export PGPASSWORD="$DB_PASSWORD"
if ! psql -h "$DB_HOST" -U "$DB_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'airflow'" | grep -q 1; then
    psql -h "$DB_HOST" -U "$DB_USER" -d postgres -c "CREATE DATABASE airflow"
fi
airflow db migrate
# 密碼檔：{"admin": 密碼}。每次都重寫，改了 .env 重啟就換新密碼（json.dumps 處理引號、反斜線這類字元）
python -c 'import json, os, pathlib; pathlib.Path(os.environ["AIRFLOW__CORE__SIMPLE_AUTH_MANAGER_PASSWORDS_FILE"]).write_text(json.dumps({"admin": os.environ["AIRFLOW_PASSWORD"]}))'
echo "airflow ready"
