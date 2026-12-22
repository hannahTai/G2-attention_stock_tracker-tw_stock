#!/usr/bin/env bash
# 在 VM 上寫好 .env：密碼、金鑰從 Secret Manager 拿；Cloud SQL、VM1 的 IP 向 GCP 查（不手抄）。
# 在 VM1 或 VM2 上、專案根目錄執行：
#   bash gcp/env-from-secrets.sh vm1
#   bash gcp/env-from-secrets.sh vm2
# 沒有 .env 就從 .env.example 複製一份再改。會改到的變數：先刪掉舊的那行、再加到檔尾，所以重跑沒關係
# （換了密碼之後重跑這支，再重開容器就好）。
set -euo pipefail
cd "$(dirname "$0")/.."
source gcp/config.sh

role="${1:-}"
[[ "${role}" == vm1 || "${role}" == vm2 ]] || { echo "用法: bash gcp/env-from-secrets.sh vm1|vm2" >&2; exit 1; }

[[ -f .env ]] || cp .env.example .env
chmod 600 .env   # 只有自己讀得到

echo "=== 1/2 密碼與金鑰（Secret Manager）==="
for pair in "${SECRETS[@]}"; do
  secret="${pair%%:*}"; var="${pair#*:}"
  if secret_exists "${secret}"; then
    value=$(secret_value "${secret}")   # 單獨一行：讀不到（沒權限、沒有版本）時 set -e 才會停下來，不會寫進空密碼
    set_env "${var}" "${value}"
    echo "  ${var}"
  else
    set_env "${var}" ""
    echo "  ${var}（Secret Manager 沒有 ${secret}，設成空的）"
  fi
done

echo "=== 2/2 連線目標與路徑 ==="
db_ip=$(sql_ip)
set_env DB_HOST "${db_ip}"                       # VM 上手動跑程式（uv run）時連的資料庫
set_env DB_PORT 5432
set_env DB_USER "${DB_USER}"
set_env DB_NAME "${DB_NAME}"
set_env COMPOSE_DB_HOST "${db_ip}"               # 容器連的資料庫（compose 的 x-app、Airflow 用）
set_env COMPOSE_FILE docker-compose.yml          # 雲端不疊 docker-compose.local.yml（不掛程式碼、不自動重載）
set_env HOST_PROJECT_DIR "${PWD}"                # Airflow 起臨時容器時掛進去的專案路徑
set_env GCP_PROJECT_ID "${PROJECT_ID}"           # 每天同步到 BigQuery（scripts/sync_bigquery.py；有設才排這個 DAG）
set_env API_AUTH 1                              # 資料 API 不公開：每天的檢查打 /health 時帶 ID token
set_env CLOUD_SQL_BACKUP 1                      # Cloud SQL 每天自己備份：不排 pg_dump 的備份，每天的檢查也不看備份檔
# RabbitMQ 用標準埠號（.env.example 裡是本機的 5673）：VM1 開在這個埠號、VM2 和手動跑的程式連這個埠號。
# 其他埠號 .env 不寫，用 docker-compose.yml 的預設（標準的；tunnel.sh 也照標準的接）
set_env RABBITMQ_PORT "${RABBITMQ_AMQP_PORT}"
mq_ip=$(vm_internal_ip "${VM1}")
set_env RABBITMQ_HOST "${mq_ip}"                 # VM 上手動跑程式時連的 RabbitMQ（只開在 VM1 的內部 IP，127.0.0.1 連不到）
if [[ "${role}" == vm1 ]]; then
  set_env RABBITMQ_BIND "${mq_ip}"               # RabbitMQ 開在 VM1 的內部 IP，VM2 才連得到
  echo "  RABBITMQ_BIND=${mq_ip}"
else
  set_env COMPOSE_RABBITMQ_HOST "${mq_ip}"       # VM2 的 worker 連 VM1 的 RabbitMQ
  echo "  COMPOSE_RABBITMQ_HOST=${mq_ip}"
fi
echo "  DB_HOST=${db_ip}"

echo "完成。下一步：bash gcp/start-${role}.sh"
