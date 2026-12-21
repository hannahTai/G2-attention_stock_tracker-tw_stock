#!/usr/bin/env bash
# 從本機看 VM1 上的 Airflow、Flower、RabbitMQ 畫面：用 SSH 通道接過來，不用開防火牆。
# 在本機執行：bash gcp/tunnel.sh（開著就通，Ctrl+C 結束）
# 這些畫面在 VM1 上只開在 127.0.0.1，網路上的其他人連不到。
set -euo pipefail
source "$(dirname "$0")/config.sh"

echo "Airflow   http://localhost:${LOCAL_AIRFLOW_PORT}   （帳號 admin，密碼：gcloud secrets versions access latest --secret=airflow-password）"
echo "Flower    http://localhost:${LOCAL_FLOWER_PORT}   （帳號 flower，密碼：secret flower-password）"
echo "RabbitMQ  http://localhost:${LOCAL_RABBITMQ_UI_PORT}   （帳號 rabbitmq，密碼：secret rabbitmq-password）"
echo "Ctrl+C 結束"
gcloud compute ssh "${VM1}" "${SSH_FLAGS[@]}" -- -N \
  -L "${LOCAL_AIRFLOW_PORT}:localhost:${AIRFLOW_PORT}" \
  -L "${LOCAL_FLOWER_PORT}:localhost:${FLOWER_PORT}" \
  -L "${LOCAL_RABBITMQ_UI_PORT}:localhost:${RABBITMQ_UI_PORT}"
