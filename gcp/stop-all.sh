#!/usr/bin/env bash
# 整套暫停（正式上線後平常不用）：兩台 VM 關機、Cloud SQL 停用，例如試用額度快用完、要暫時下線時。資料都留著（VM 磁碟、Cloud SQL 的儲存空間還是會算一點錢）。
# 在本機執行：bash gcp/stop-all.sh
# 停了之後：排程不會跑、Cloud Run 的網頁讀不到資料。要再開：bash gcp/start-all.sh
set -euo pipefail
source "$(dirname "$0")/config.sh"

echo "=== 1/2 VM 關機 ==="
# 先關 VM1、再關 VM2：VM1 上有每 5 分鐘把停掉的 VM2 開回來的排程（Spot 用），VM2 先關的話可能被它開回來
gcloud compute instances stop "${VM1}" --zone="${ZONE}"
gcloud compute instances stop "${VM2}" --zone="${ZONE}"

echo "=== 2/2 Cloud SQL 停用 ==="
# activation-policy NEVER＝停用；ALWAYS＝一直開著
gcloud sql instances patch "${SQL_INSTANCE}" --activation-policy=NEVER --quiet

gcloud compute instances list --filter="name~^tw-stock-"
gcloud sql instances list --filter="name=${SQL_INSTANCE}"
