#!/usr/bin/env bash
# 把雲端要用的密碼、金鑰放進 Secret Manager，並授權 VM 的服務帳戶讀取；也授權它寫 BigQuery（每天的同步）。
# Cloud Run 另外建自己的服務帳戶（config.sh 的 RUN_API_SA、RUN_WEB_SA）：API 只能讀 db-password，網頁什麼都不能讀。
# 在本機、專案根目錄執行：bash gcp/create-secrets.sh
# - 密碼類（資料庫、RabbitMQ、Flower、Airflow）：自動產生新的強密碼，跟本機的不同
# - 金鑰類（ANTHROPIC_API_KEY、FINMIND_TOKEN）：從本機的 .env 讀；.env 沒有就問你（輸入不會顯示）；FinMind 可以留空
# 已經存在的 secret 不動（重跑沒關係）。要換密碼見 gcp/README.md 的「換密碼」。
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

# 本機 .env 裡某個變數的值（沒有就空字串）
local_env() { grep -E "^$1=" ../.env 2>/dev/null | tail -n 1 | cut -d= -f2- || true; }

vm_sa=$(vm_sa)   # VM 用的服務帳戶（Compute Engine 預設的）

# Cloud Run 的服務帳戶（已經有就不動）；VM1 要用它們部署（deploy-run.sh 的 --service-account），所以 VM 的身分要能「代表」它們
for sa in "${RUN_API_SA}" "${RUN_WEB_SA}"; do
  gcloud iam service-accounts describe "${sa}" >/dev/null 2>&1 \
    || gcloud iam service-accounts create "${sa%%@*}" --display-name="Cloud Run ${sa%%@*}" >/dev/null
  gcloud iam service-accounts add-iam-policy-binding "${sa}" \
    --member="serviceAccount:${vm_sa}" --role=roles/iam.serviceAccountUser >/dev/null
done
echo "Cloud Run 的服務帳戶：${RUN_API_SA%%@*}、${RUN_WEB_SA%%@*}"

for pair in "${SECRETS[@]}"; do
  secret="${pair%%:*}"; var="${pair#*:}"

  if secret_exists "${secret}"; then
    echo "已存在  ${secret}"
  else
    case "${var}" in
      ANTHROPIC_API_KEY|FINMIND_TOKEN)
        value=$(local_env "${var}")
        if [[ -z "${value}" || "${value}" == your-* ]]; then
          read -rsp "${var}（留空跳過）: " value; echo
        fi ;;
      *) value=$(new_password) ;;
    esac
    if [[ -z "${value}" ]]; then
      echo "跳過    ${secret}（沒有值；${var} 在雲端會是空的）"
      continue
    fi
    # 值從管線讀進去：不會出現在指令的參數、不會留在指令歷史
    printf '%s' "${value}" | gcloud secrets create "${secret}" --replication-policy=automatic --data-file=- >/dev/null
    echo "已建立  ${secret}"
  fi

  # 授權綁在單一 secret 上，不是整個專案（最小權限）：VM 全部要讀，Cloud Run 的 API 只讀資料庫密碼
  members=("serviceAccount:${vm_sa}")
  [[ "${secret}" == db-password ]] && members+=("serviceAccount:${RUN_API_SA}")
  for member in "${members[@]}"; do
    gcloud secrets add-iam-policy-binding "${secret}" --member="${member}" --role=roles/secretmanager.secretAccessor >/dev/null
  done
done

# 每天同步到 BigQuery（scripts/sync_bigquery.py，在 VM1 上跑）：建資料集、建表、寫入、跑 MERGE。只給 VM，Cloud Run 沒有
for role in roles/bigquery.dataEditor roles/bigquery.jobUser; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${vm_sa}" --role="${role}" --condition=None >/dev/null
done
echo "已授權寫 BigQuery"

# VM1 部署 Cloud Run（deploy-run.sh 的 --allow-unauthenticated 要改服務的 IAM 政策，預設的 Editor 沒有這個權限，網站會是 403）
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${vm_sa}" --role=roles/run.admin --condition=None >/dev/null
echo "已授權 VM 部署 Cloud Run"

gcloud secrets list
echo "下一步：bash gcp/create-cloudsql.sh"
