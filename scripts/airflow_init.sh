#!/bin/sh
# airflow-init（docker compose）：Airflow 自己的資料庫（和專案同一個 PostgreSQL，另一個資料庫 airflow）→ 建 Airflow 的表。
# 每次啟動都跑：已經有的就跳過，可以重複跑。
set -e
export PGPASSWORD="$DB_PASSWORD"
if ! psql -h "$DB_HOST" -U "$DB_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'airflow'" | grep -q 1; then
    psql -h "$DB_HOST" -U "$DB_USER" -d postgres -c "CREATE DATABASE airflow"
fi
airflow db migrate
echo "airflow ready"
