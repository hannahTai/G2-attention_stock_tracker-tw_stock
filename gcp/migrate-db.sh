#!/usr/bin/env bash
# 把本機資料庫搬上 Cloud SQL：備份檔傳到 VM1 → 在 VM1 上還原到 Cloud SQL → 對帳（每張表的筆數，本機 vs 雲端）。
# 在本機、專案根目錄執行（本機的 docker compose 要開著，對帳要讀本機資料庫）：
#   bash gcp/migrate-db.sh                 # 先暫停本機的排程、做一份新的備份，再搬那份
#   bash gcp/migrate-db.sh data/backup/xxx.sql.gz   # 指定備份檔（本機排程一樣會先暫停）
# 搬完之後資料以雲端為準：本機的排程保持暫停（兩邊都跑會各寫各的，Claude API、FinMind 的用量也變兩倍）。
# 注意：Cloud SQL 上的 tw_stock 會整個刪掉重建（備份檔是 pg_dump --clean --create）。只在搬家、或要用本機蓋掉雲端時用。
# 雲端已經在跑的話（第二次以後），還有程式連著資料庫就刪不掉：先在 VM2 上 docker compose stop、VM1 上 docker compose stop airflow-scheduler，
# 搬完再 bash gcp/start-vm1.sh、bash gcp/start-vm2.sh。Cloud Run 的 API 一陣子沒人看會自己縮到零。
set -euo pipefail
cd "$(dirname "$0")/.."
source gcp/config.sh

echo "專案 ${PROJECT_ID}：Cloud SQL ${SQL_INSTANCE} 上的 ${DB_NAME} 會整個刪掉、用本機的資料重建；本機的排程會暫停。"
read -rp "確定的話輸入 yes：" answer
[[ "${answer}" == "yes" ]] || { echo "取消"; exit 1; }

echo "=== 0/3 暫停本機排程、備份 ==="
# 先停排程再備份：備份之後本機就不會再寫進新資料（正在跑的那一輪會跑完；有在跑的話等它跑完再搬）
docker compose exec -T airflow-scheduler airflow dags pause --treat-dag-id-as-regex -y '^tw_stock_' >/dev/null
echo "本機排程已暫停（所有 tw_stock_ 開頭的 DAG）"
if [[ -n "${1:-}" ]]; then
  dump="$1"
else
  uv run python scripts/backup_db.py
  dump=$(ls -t data/backup/"${DB_NAME}"_*.sql.gz | head -n 1)
fi
[[ -f "${dump}" ]] || { echo "找不到備份檔：${dump}" >&2; exit 1; }
echo "備份檔：${dump}（$(du -h "${dump}" | cut -f1)，$(date -r "${dump}" '+%F %T')）"

ip=$(sql_ip)
remote_dump="/tmp/$(basename "${dump}")"

echo "=== 1/3 傳到 VM1 ==="
gcloud compute scp "${dump}" "${VM1}:${remote_dump}" "${SSH_FLAGS[@]}"

# 在 VM1 上用 postgres:17 的 psql 連 Cloud SQL。密碼在 VM1 上向 Secret Manager 拿（VM 的身分），
# 用環境變數交給容器，不放在指令參數上
psql_on_vm1() {
  echo "PGPASSWORD=\$(gcloud secrets versions access latest --secret=db-password) docker run --rm -i -e PGPASSWORD postgres:17 psql -h ${ip} -U ${DB_USER} $*"
}

echo "=== 2/3 還原（約十幾分鐘）==="
# COMMENT ON EXTENSION 要超級使用者，Cloud SQL 的 postgres 不是；這行只是說明文字，拿掉不影響
# CREATE DATABASE 帶著本機的 locale（LOCALE_PROVIDER、LOCALE）：Cloud SQL 不一定有同名的，拿掉改用它的預設（UTF8 一樣）
fix_sql="grep -v '^COMMENT ON EXTENSION' | sed -E '/^CREATE DATABASE/s/ (LOCALE_PROVIDER|LOCALE|ICU_LOCALE|BUILTIN_LOCALE|ICU_RULES|LC_COLLATE|LC_CTYPE) = [^ ;]+//g'"
on_vm "${VM1}" "gunzip -c ${remote_dump} | ${fix_sql} | $(psql_on_vm1 -d postgres -q -v ON_ERROR_STOP=1) && rm -f ${remote_dump}"

echo "=== 3/3 對帳：每張表的筆數 ==="
count_sql="SELECT table_name, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text FROM information_schema.tables WHERE table_schema = 'tw_stock' AND table_type = 'BASE TABLE' ORDER BY 1"
local_counts=$(mktemp); cloud_counts=$(mktemp)
docker compose exec -T db psql -U "${DB_USER}" -d "${DB_NAME}" -AtF ' ' -c "${count_sql}" > "${local_counts}"
on_vm "${VM1}" "$(psql_on_vm1 -d "${DB_NAME}" -AtF "' '" -c "\"${count_sql}\"")" > "${cloud_counts}"
if diff -u --label 本機 --label 雲端 "${local_counts}" "${cloud_counts}"; then
  echo "$(wc -l < "${local_counts}") 張表，筆數全部一樣"
else
  echo "上面有筆數不同的表（本機在備份之後又寫了資料的話，差一點是正常的）"
fi
rm -f "${local_counts}" "${cloud_counts}"
echo "BigQuery 已經有資料的話（第二次以後）：到 Airflow 畫面觸發 tw_stock_bigquery_sync、勾 full，整張重搬一次"
echo "（還原後寫入時間會倒退，每天的增量同步看不出來）"
echo "本機排程維持暫停，之後資料以雲端為準；本機只用來開發。"
echo "下一步：到 VM1 上執行 bash gcp/env-from-secrets.sh vm1"
