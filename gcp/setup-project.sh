#!/usr/bin/env bash
# 專案的一次性準備：啟用要用到的 API、開 image 倉庫、準備 Cloud SQL 私有 IP 要用的網段、把 SSH 收進 IAP。
# 在本機（WSL）上、專案根目錄執行：bash gcp/setup-project.sh
# 執行前：專案已建立、已綁帳單帳戶、已設預算警告（Console 手動做），gcloud auth login 過。重跑沒關係。
set -euo pipefail
source "$(dirname "$0")/config.sh"

echo "=== 1/4 啟用 API（專案 ${PROJECT_ID}）==="
gcloud services enable \
  compute.googleapis.com sqladmin.googleapis.com secretmanager.googleapis.com \
  artifactregistry.googleapis.com run.googleapis.com bigquery.googleapis.com \
  servicenetworking.googleapis.com iap.googleapis.com monitoring.googleapis.com logging.googleapis.com \
  iam.googleapis.com cloudresourcemanager.googleapis.com

echo "=== 2/4 image 倉庫 ${AR_REPO} ==="
if ! gcloud artifacts repositories describe "${AR_REPO}" --location="${REGION}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" --repository-format=docker --location="${REGION}"
fi

echo "=== 3/4 Cloud SQL 私有 IP 的網段（VPC peering）==="
# Cloud SQL 只開私有 IP：要先在 default 網路保留一段位址給 Google 的服務，再跟它接起來
if ! gcloud compute addresses describe google-managed-services-default --global >/dev/null 2>&1; then
  gcloud compute addresses create google-managed-services-default \
    --global --purpose=VPC_PEERING --prefix-length=16 --network=default
fi
if ! gcloud services vpc-peerings list --network=default --format="value(service)" | grep -q servicenetworking; then
  gcloud services vpc-peerings connect --service=servicenetworking.googleapis.com \
    --ranges=google-managed-services-default --network=default
fi

echo "=== 4/4 防火牆：SSH 只從 IAP 進來 ==="
# default 網路預設的 default-allow-ssh 對整個網路（0.0.0.0/0）開 22 埠，掃描機器人每天都在試。
# 改成只放 Google IAP 的網段（35.235.240.0/20）：要 SSH 必須先通過你 Google 帳號的登入和 IAM 授權
if ! gcloud compute firewall-rules describe allow-ssh-from-iap >/dev/null 2>&1; then
  gcloud compute firewall-rules create allow-ssh-from-iap --network=default \
    --direction=INGRESS --action=allow --rules=tcp:22 --source-ranges=35.235.240.0/20
fi
# 預設的 SSH（對全網路）、RDP（Windows 遠端桌面）規則都用不到，刪掉
for rule in default-allow-ssh default-allow-rdp; do
  if gcloud compute firewall-rules describe "${rule}" >/dev/null 2>&1; then
    gcloud compute firewall-rules delete "${rule}" --quiet
  fi
done

echo "完成。下一步：bash gcp/create-vms.sh vm1"
