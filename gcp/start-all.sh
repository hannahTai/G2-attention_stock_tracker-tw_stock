#!/usr/bin/env bash
# 開工：Cloud SQL 先開，再開兩台 VM。容器設了 restart: unless-stopped，Docker 一起來就會自己起來，不用重跑 start-vm*.sh。
# 在本機執行：bash gcp/start-all.sh
# 內部 IP 停機重開不會變，所以 .env 不用改；外部 IP 會換，但這套設定沒有用到外部 IP。
set -euo pipefail
source "$(dirname "$0")/config.sh"

echo "=== 1/2 Cloud SQL 開啟（約 1～2 分鐘）==="
gcloud sql instances patch "${SQL_INSTANCE}" --activation-policy=ALWAYS --quiet

echo "=== 2/2 VM 開機 ==="
gcloud compute instances start "${VM1}" "${VM2}" --zone="${ZONE}"

gcloud compute instances list --filter="name~^tw-stock-"
echo "VM2 的 worker 比 VM1 的 RabbitMQ 先起來的話會自己重連；過一兩分鐘到 Flower 看 worker 都上線了沒（bash gcp/tunnel.sh）"
