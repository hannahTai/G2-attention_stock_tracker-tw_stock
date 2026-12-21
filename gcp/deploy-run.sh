#!/usr/bin/env bash
# 把資料 API 或網頁上 Cloud Run：build → tag → push 到 Artifact Registry → deploy（新版接手前舊版照常服務）。
# 在 VM1 上、專案根目錄執行：
#   bash gcp/deploy-run.sh api v1     # 先上 API（網頁要知道 API 的網址）
#   bash gcp/deploy-run.sh web v1
# 版本號自己取（v1、v2…），每次不同。出問題要退版，看最後印出的那行。
# 部署完把網址寫進 VM1 的 .env（COMPOSE_API_URL／COMPOSE_WEB_URL）：每天 23:00 的檢查要打得到 Cloud Run。
set -euo pipefail
cd "$(dirname "$0")/.."
source gcp/config.sh

service="${1:-}"; version="${2:-}"
[[ ( "${service}" == api || "${service}" == web ) && -n "${version}" ]] \
  || { echo "用法: bash gcp/deploy-run.sh api|web <版本號，例如 v1>" >&2; exit 1; }

run_service="tw-stock-${service}"
image="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${APP_IMAGE}:${version}"

echo "=== 1/3 build ${version} ==="
git pull --ff-only
docker build --target app -t "${image}" .

echo "=== 2/3 push ==="
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet   # docker 用 VM 的身分登入倉庫，不用金鑰
docker push "${image}"

echo "=== 3/3 deploy ${run_service} ==="
# Direct VPC egress：Cloud Run 走 default 網路連 Cloud SQL 的私有 IP，程式不用改
# --min-instances：至少留幾個容器醒著（config.sh 的 RUN_MIN_INSTANCES；預設 0，沒人看就不計費）
# --max-instances=3：流量暴增時最多開到 3 個，也是費用上限；--cpu-boost：啟動時多給 CPU，冷啟動快一點
# --service-account：用 Cloud Run 專用的帳戶（create-secrets.sh 建的），不用 VM 的：網站是公開的，權限給越少越好
common=(--image="${image}" --region="${REGION}" --allow-unauthenticated
        --min-instances="${RUN_MIN_INSTANCES}" --max-instances=3 --cpu-boost
        --network=default --subnet=default --vpc-egress=private-ranges-only)
if [[ "${service}" == api ]]; then
  gcloud run deploy "${run_service}" "${common[@]}" \
    --service-account="${RUN_API_SA}" --port="${API_PORT}" --memory=1Gi \
    --command=uvicorn --args="api.main:app,--host,0.0.0.0,--port,${API_PORT}" \
    --set-env-vars="DB_HOST=$(sql_ip),DB_PORT=5432,DB_USER=${DB_USER},DB_NAME=${DB_NAME}" \
    --set-secrets="DB_PASSWORD=db-password:latest"
else
  # 網頁不連資料庫、讀不到任何密碼：只要知道 API 的網址
  api_url=$(run_url api)
  [[ -n "${api_url}" ]] || { echo "還沒有 tw-stock-api：先執行 bash gcp/deploy-run.sh api ${version}" >&2; exit 1; }
  gcloud run deploy "${run_service}" "${common[@]}" \
    --service-account="${RUN_WEB_SA}" --port="${WEB_PORT}" --memory=512Mi \
    --command=uvicorn --args="dashboard.app:app,--host,0.0.0.0,--port,${WEB_PORT}" \
    --set-env-vars="API_URL=${api_url}"
fi

url=$(run_url "${service}")
echo "網址：${url}"
set_env "COMPOSE_${service^^}_URL" "${url}"
echo "已寫進 .env。Airflow 要重開才讀得到：docker compose up -d --no-deps airflow-scheduler"
check_path=$([[ "${service}" == api ]] && echo /docs || echo /)
# 剛部署完第一次開可能要等冷啟動，連不上也不中斷（服務已經上線了），晚一點自己再開一次看看
curl -s -o /dev/null -w "檢查 ${url}${check_path} → %{http_code}\n" "${url}${check_path}" || echo "檢查 ${url}${check_path} → 連不上（可能還在冷啟動）"
echo "退版：gcloud run revisions list --service=${run_service} --region=${REGION}，再 gcloud run services update-traffic ${run_service} --region=${REGION} --to-revisions={舊版名稱}=100"
