#!/usr/bin/env bash
# VM1（infra）：拉最新程式 → 建表（setup）→ 初始化 Airflow → 起 RabbitMQ、Flower、Airflow。
# 在 VM1 上、專案根目錄執行：bash gcp/start-vm1.sh（改了程式要更新時也是這支）
# 資料庫是 Cloud SQL，所以不起 db 容器（--no-deps：不照 depends_on 把 db 一起帶起來）。
set -euo pipefail
cd "$(dirname "$0")/.."
source gcp/config.sh

grep -q '^COMPOSE_DB_HOST=' .env 2>/dev/null || { echo ".env 還沒設好：先執行 bash gcp/env-from-secrets.sh vm1" >&2; exit 1; }

echo "=== 1/4 拉最新程式 ==="
pull_and_restart "$0" "$@"   # 拉完用新版的腳本重跑

echo "=== 2/4 build image ==="
docker compose build setup airflow-init

echo "=== 3/4 建表、初始化 Airflow（跑完就結束的兩個）==="
docker compose run --rm --no-deps setup
docker compose run --rm --no-deps airflow-init

echo "=== 4/4 起常駐的服務 ==="
docker compose up -d --no-deps rabbitmq flower airflow-apiserver airflow-scheduler airflow-dag-processor
docker compose ps

if [[ "${VM2_SPOT}" == true ]]; then
  echo "=== VM2 是 Spot：每 5 分鐘檢查，被 Google 收回（停機）就開回來 ==="
  # 用 crontab 排程；行尾的標記讓重跑時先刪掉舊的那行，不會越加越多
  gcloud_bin=$(command -v gcloud) || { echo "VM1 上找不到 gcloud，沒辦法設定 VM2 自動開回來" >&2; exit 1; }
  marker="# tw-stock-spot-restart"
  line="*/5 * * * * [ \"\$(${gcloud_bin} compute instances describe ${VM2} --zone=${ZONE} --format='value(status)')\" = TERMINATED ] && ${gcloud_bin} compute instances start ${VM2} --zone=${ZONE} --quiet ${marker}"
  { crontab -l 2>/dev/null | grep -vF "${marker}" || true; echo "${line}"; } | crontab -
  crontab -l | grep -F "${marker}"
fi
echo "下一步：到 VM2 上執行 bash gcp/env-from-secrets.sh vm2，再 bash gcp/start-vm2.sh"
