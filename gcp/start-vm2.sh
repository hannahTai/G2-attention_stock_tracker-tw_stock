#!/usr/bin/env bash
# VM2（worker）：拉最新程式 → 起八個 Celery worker，連 VM1 的 RabbitMQ、Cloud SQL。
# 在 VM2 上、專案根目錄執行：bash gcp/start-vm2.sh（改了程式要更新時也是這支）
# 先起 VM1（RabbitMQ 要先在）。第一次啟動 celery-ai 會下載 bge-m3 模型（約 2 GB），要等幾分鐘。
set -euo pipefail
cd "$(dirname "$0")/.."
source gcp/config.sh

WORKERS=(celery-crawl-twse celery-crawl-mops celery-crawl-finmind celery-crawl-news
         celery-transform celery-analyze celery-predict celery-ai)

mq_host=$(grep -E '^COMPOSE_RABBITMQ_HOST=' .env 2>/dev/null | cut -d= -f2- || true)
[[ -n "${mq_host}" ]] || { echo ".env 還沒設好：先執行 bash gcp/env-from-secrets.sh vm2" >&2; exit 1; }

echo "=== 1/3 確認連得到 VM1 的 RabbitMQ（${mq_host}:${RABBITMQ_AMQP_PORT}）==="
if ! timeout 5 bash -c "</dev/tcp/${mq_host}/${RABBITMQ_AMQP_PORT}" 2>/dev/null; then
  echo "連不到：VM1 開著嗎？VM1 上 start-vm1.sh 跑過了嗎？" >&2
  exit 1
fi

echo "=== 2/3 拉最新程式 ==="
pull_and_restart "$0" "$@"   # 拉完用新版的腳本重跑

echo "=== 3/3 build、起 worker ==="
docker compose up -d --build --no-deps "${WORKERS[@]}"
docker compose ps
echo "下一步：回本機執行 bash gcp/tunnel.sh，到 Flower 看八個 worker 都上線，再到 Airflow 手動觸發 tw_stock_stock_line"
