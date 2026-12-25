#!/usr/bin/env bash
# 把資料 API 或網頁上 Cloud Run：build → tag → push 到 Artifact Registry → deploy（新版接手前舊版照常服務）。
# 在 VM1 上、專案根目錄執行：
#   bash gcp/deploy-run.sh api v1     # 先上 API（網頁要知道 API 的網址）
#   bash gcp/deploy-run.sh web v1
# 版本號自己取（v1、v2…），每次不同。出問題要退版，看最後印出的那行。
# 部署完把網址寫進 VM1 的 .env（COMPOSE_API_URL／COMPOSE_WEB_URL）：每天 23:00 的檢查要打得到 Cloud Run。
# 資料 API 不公開：只有網頁和 VM 的服務帳戶能呼叫（帶 ID token，common/api_auth.py）。
# 網頁是唯一公開的入口，同一個 IP 每分鐘最多 WEB_RATE_LIMIT 個請求（dashboard/rate_limit.py）。
# 從公開的 API 改成不公開時，先部署網頁（讓它開始帶 token），再部署 API，網站中間不會斷。
set -euo pipefail
cd "$(dirname "$0")/.."
source gcp/config.sh

service="${1:-}"; version="${2:-}"
[[ ( "${service}" == api || "${service}" == web ) && -n "${version}" ]] \
  || { echo "用法: bash gcp/deploy-run.sh api|web <版本號，例如 v1>" >&2; exit 1; }

run_service="tw-stock-${service}"
image="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${APP_IMAGE}:${version}"

echo "=== 1/3 build ${version} ==="
pull_and_restart "$0" "$@"   # 拉完用新版的腳本重跑
docker build --target app -t "${image}" .

echo "=== 2/3 push ==="
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet   # docker 用 VM 的身分登入倉庫，不用金鑰
docker push "${image}"

echo "=== 3/3 deploy ${run_service} ==="
# Direct VPC egress：Cloud Run 走 default 網路連 Cloud SQL 的私有 IP，程式不用改
# --min-instances：至少留幾個容器醒著（config.sh 的 RUN_MIN_INSTANCES；預設 0，沒人看就不計費）
# --max-instances=3：流量暴增時最多開到 3 個，也是費用上限；--cpu-boost：啟動時多給 CPU，冷啟動快一點
# --service-account：用 Cloud Run 專用的帳戶（create-secrets.sh 建的），不用 VM 的：網站是公開的，權限給越少越好
common=(--image="${image}" --region="${REGION}"
        --min-instances="${RUN_MIN_INSTANCES}" --max-instances=3 --cpu-boost
        --network=default --subnet=default --vpc-egress=private-ranges-only)
if [[ "${service}" == api ]]; then
  # --no-allow-unauthenticated：不公開，沒帶 token 的請求 Cloud Run 直接回 403，碰不到程式和資料庫
  gcloud run deploy "${run_service}" "${common[@]}" --no-allow-unauthenticated \
    --service-account="${RUN_API_SA}" --port="${API_PORT}" --memory=1Gi \
    --command=uvicorn --args="api.main:app,--host,0.0.0.0,--port,${API_PORT}" \
    --set-env-vars="DB_HOST=$(sql_ip),DB_PORT=5432,DB_USER=${DB_USER},DB_NAME=${DB_NAME}" \
    --set-secrets="DB_PASSWORD=db-password:latest"
  # 確認真的不公開了（--no-allow-unauthenticated 會拿掉「所有人都能呼叫」）：還在就停下來，不能印「不公開」卻其實還開著
  if gcloud run services get-iam-policy "${run_service}" --region="${REGION}" --flatten="bindings[].members" \
       --filter="bindings.role=roles/run.invoker" --format="value(bindings.members)" | grep -qx allUsers; then
    echo "API 還是公開的（allUsers 還在）：gcloud run services remove-iam-policy-binding ${run_service} --region=${REGION} --member=allUsers --role=roles/run.invoker" >&2
    exit 1
  fi
  # 能呼叫的只有：網頁（拿資料）、VM（每天的健康檢查打 /health）
  for member in "serviceAccount:${RUN_WEB_SA}" "serviceAccount:$(vm_sa)"; do
    gcloud run services add-iam-policy-binding "${run_service}" --region="${REGION}" \
      --member="${member}" --role=roles/run.invoker >/dev/null
  done
  echo "API 不公開：只有網頁和 VM 能呼叫。要自己看 /docs：在本機跑 gcloud run services proxy ${run_service} --region=${REGION}，開 http://localhost:8080/docs"
else
  # 網頁不連資料庫、讀不到任何密碼：只要知道 API 的網址
  api_url=$(run_url api)
  [[ -n "${api_url}" ]] || { echo "還沒有 tw-stock-api：先執行 bash gcp/deploy-run.sh api ${version}" >&2; exit 1; }
  # API_AUTH=1：呼叫 API 時帶 ID token；WEB_RATE_LIMIT：同一個 IP 每分鐘最多幾個請求（開一頁約 1～3 個）
  gcloud run deploy "${run_service}" "${common[@]}" --allow-unauthenticated \
    --service-account="${RUN_WEB_SA}" --port="${WEB_PORT}" --memory=512Mi \
    --command=uvicorn --args="dashboard.app:app,--host,0.0.0.0,--port,${WEB_PORT}" \
    --set-env-vars="API_URL=${api_url},API_AUTH=1,WEB_RATE_LIMIT=${WEB_RATE_LIMIT}"
fi

url=$(run_url "${service}")
echo "網址：${url}"
set_env "COMPOSE_${service^^}_URL" "${url}"
echo "已寫進 .env。Airflow 要重開才讀得到：docker compose up -d --no-deps airflow-scheduler"
# 網頁看首頁；API 不公開，用 VM 的身分帶 token 打 /health（資料庫連得上才回 200）
check_path=/; auth=()
if [[ "${service}" == api ]]; then
  check_path=/health
  auth=(-H "Authorization: Bearer $(gcloud auth print-identity-token --audiences="${url}")")
fi
# 剛部署完第一次開可能要等冷啟動，連不上也不中斷（服務已經上線了），晚一點自己再開一次看看
curl -s -o /dev/null "${auth[@]}" -w "檢查 ${url}${check_path} → %{http_code}\n" "${url}${check_path}" || echo "檢查 ${url}${check_path} → 連不上（可能還在冷啟動）"
echo "退版：gcloud run revisions list --service=${run_service} --region=${REGION}，再 gcloud run services update-traffic ${run_service} --region=${REGION} --to-revisions={舊版名稱}=100"
