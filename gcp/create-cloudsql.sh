#!/usr/bin/env bash
# 開 Cloud SQL（PostgreSQL 17）：只開私有 IP，同一個 VPC 的 VM、Cloud Run 才連得到，不用維護 IP 白名單。
# 在本機、專案根目錄執行：bash gcp/create-cloudsql.sh（建立要 5～10 分鐘）
# 前置：setup-project.sh（私有 IP 的網段）、create-secrets.sh（db-password）做完。重跑沒關係。
set -euo pipefail
source "$(dirname "$0")/config.sh"

secret_exists db-password || { echo "還沒有 db-password：先執行 bash gcp/create-secrets.sh" >&2; exit 1; }

echo "=== 1/3 實例 ${SQL_INSTANCE}（${SQL_TIER}，${SQL_AVAILABILITY}）==="
if gcloud sql instances describe "${SQL_INSTANCE}" >/dev/null 2>&1; then
  echo "已經存在，跳過建立"
else
  # --edition=ENTERPRISE：PostgreSQL 16 以上預設是 Enterprise Plus（最小 2 vCPU、貴很多），這個量用 Enterprise 就夠
  # --no-assign-ip：不開公開 IP；--network=default：私有 IP 開在 default 網路
  # 備份：每天 UTC 18:00（台灣 02:00，資料線沒在跑）自動備份，留 14 份；--storage-auto-increase：空間不夠自動放大
  # --enable-point-in-time-recovery：另外保留 7 天的交易紀錄，可以還原到任一時間點（例如誤刪資料的前一刻）
  # 維護時段：Google 更新資料庫時會重開幾分鐘，排在週日 UTC 19:00（台灣週一 03:00）
  # --deletion-protection：防手滑，要先關掉保護才刪得掉
  gcloud sql instances create "${SQL_INSTANCE}" \
    --database-version=POSTGRES_17 \
    --edition=ENTERPRISE \
    --tier="${SQL_TIER}" \
    --availability-type="${SQL_AVAILABILITY}" \
    --region="${REGION}" \
    --network=default \
    --no-assign-ip \
    --storage-type=SSD \
    --storage-size="${SQL_STORAGE}" \
    --storage-auto-increase \
    --backup-start-time=18:00 \
    --retained-backups-count=14 \
    --enable-point-in-time-recovery \
    --retained-transaction-log-days=7 \
    --maintenance-window-day=SUN \
    --maintenance-window-hour=19 \
    --deletion-protection \
    --root-password="$(secret_value db-password)"
fi

echo "=== 2/3 資料庫 airflow ==="
# tw_stock 不用先建：migrate-db.sh 還原的備份檔自己會建（備份檔用 pg_dump --create）
if ! gcloud sql databases describe airflow --instance="${SQL_INSTANCE}" >/dev/null 2>&1; then
  gcloud sql databases create airflow --instance="${SQL_INSTANCE}"
fi

echo "=== 3/3 連線資訊 ==="
gcloud sql instances list --filter="name=${SQL_INSTANCE}"
echo "內部 IP：$(sql_ip)（VM 的 .env 由 env-from-secrets.sh 自動填，不用抄）"
echo "下一步：uv run python scripts/backup_db.py（做一份新的備份），再 bash gcp/migrate-db.sh"
