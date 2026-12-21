#!/usr/bin/env bash
# 正式上線的監控：出事時寄信給你，不用自己盯。
# 在本機執行（網頁、API 都上 Cloud Run 之後）：bash gcp/create-monitoring.sh {收通知的 email}
# 設三個警告：
#   1. 網站連不上：Google 每 5 分鐘從世界各地開一次網頁和 API，好幾個地區同時失敗就寄信
#   2. Cloud SQL 硬碟用超過 80%（會自動放大，但突然暴增代表有東西在亂寫）
#   3. VM 記憶體用超過 90% 持續 10 分鐘（worker 快被系統砍掉；要靠 vm-startup.sh 裝的 Ops Agent）
# 資料線本身有沒有跑成功，由 Airflow 的 tw_stock_health_check 檢查。重跑沒關係：已經有的跳過。
set -euo pipefail
source "$(dirname "$0")/config.sh"

email="${1:-}"
[[ "${email}" == *@* ]] || { echo "用法: bash gcp/create-monitoring.sh {收通知的 email}" >&2; exit 1; }

API="https://monitoring.googleapis.com/v3/projects/${PROJECT_ID}"

# call GET|POST 路徑 [JSON]：直接呼叫 Cloud Monitoring 的 REST API（不用另外裝 gcloud 的 alpha 元件）
call() {
  curl -fsS -X "$1" "${API}/$2" -H "Authorization: Bearer $(gcloud auth print-access-token)" \
    -H "Content-Type: application/json" ${3:+--data "$3"}
}

# find_by_name 種類 顯示名稱：照顯示名稱找，印出它的 name（沒有就空字串）
find_by_name() {
  local filter
  filter=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(f"display_name=\"{sys.argv[1]}\""))' "$2")
  call GET "$1?filter=${filter}" | python3 -c '
import json, sys
data = json.load(sys.stdin)
items = next((v for v in data.values() if isinstance(v, list)), [])
print(items[0]["name"] if items else "")'
}

# policy 名稱 條件JSON：建一條警告規則，通知寄到上面的 email
policy() {
  if [[ -n "$(find_by_name alertPolicies "$1")" ]]; then
    echo "$1：已經存在"
  else
    call POST alertPolicies "{\"displayName\":\"$1\",\"combiner\":\"OR\",\"notificationChannels\":[\"${channel}\"],\"conditions\":[$2]}" >/dev/null
    echo "$1：建好了"
  fi
}

# threshold 條件名稱 filter 門檻 持續秒數：5 分鐘平均超過門檻、而且持續一段時間才算（一下子的尖峰不寄信）
threshold() {
  printf '{"displayName":"%s","conditionThreshold":{"filter":"%s","aggregations":[{"alignmentPeriod":"300s","perSeriesAligner":"ALIGN_MEAN"}],"comparison":"COMPARISON_GT","thresholdValue":%s,"duration":"%ss"}}' \
    "$1" "$2" "$3" "$4"
}

# uptime_down 服務 check_id：好幾個檢查地區同時失敗才算（單一地區的網路問題不算）
uptime_down() {
  printf '{"displayName":"tw-stock-%s 連不上","conditionThreshold":{"filter":"metric.type=\\"monitoring.googleapis.com/uptime_check/check_passed\\" AND resource.type=\\"uptime_url\\" AND metric.label.check_id=\\"%s\\"","aggregations":[{"alignmentPeriod":"1200s","perSeriesAligner":"ALIGN_NEXT_OLDER","crossSeriesReducer":"REDUCE_COUNT_FALSE","groupByFields":["resource.label.*"]}],"comparison":"COMPARISON_GT","thresholdValue":1,"duration":"60s"}}' \
    "$1" "$2"
}

echo "=== 1/3 通知管道：寄信到 ${email} ==="
channel=$(find_by_name notificationChannels "tw-stock email")
if [[ -z "${channel}" ]]; then
  channel=$(call POST notificationChannels \
    "{\"type\":\"email\",\"displayName\":\"tw-stock email\",\"labels\":{\"email_address\":\"${email}\"}}" \
    | python3 -c 'import json, sys; print(json.load(sys.stdin)["name"])')
fi
echo "${channel}"

echo "=== 2/3 網站健康檢查（每 5 分鐘）==="
conditions=""
for svc in web api; do
  url=$(run_url "${svc}")
  [[ -n "${url}" ]] || { echo "還沒有 tw-stock-${svc}：先執行 bash gcp/deploy-run.sh ${svc} v1" >&2; exit 1; }
  path=$([[ "${svc}" == api ]] && echo /docs || echo /)
  check=$(gcloud monitoring uptime list-configs --filter="displayName=tw-stock-${svc}" --format="value(name)" | head -1)
  if [[ -z "${check}" ]]; then
    gcloud monitoring uptime create "tw-stock-${svc}" --resource-type=uptime-url \
      --resource-labels="host=${url#https://},project_id=${PROJECT_ID}" \
      --protocol=https --path="${path}" --period=5 --timeout=10
    check=$(gcloud monitoring uptime list-configs --filter="displayName=tw-stock-${svc}" --format="value(name)" | head -1)
  fi
  echo "tw-stock-${svc}：${url}${path}"
  conditions+="${conditions:+,}$(uptime_down "${svc}" "${check##*/}")"
done

echo "=== 3/3 警告規則 ==="
policy "tw-stock 網站連不上" "${conditions}"
policy "tw-stock Cloud SQL 硬碟快滿" \
  "$(threshold "硬碟用量超過 80%" 'metric.type=\"cloudsql.googleapis.com/database/disk/utilization\" AND resource.type=\"cloudsql_database\"' 0.8 600)"
policy "tw-stock VM 記憶體不夠" \
  "$(threshold "記憶體用量超過 90%" 'metric.type=\"agent.googleapis.com/memory/percent_used\" AND resource.type=\"gce_instance\" AND metric.label.state=\"used\"' 90 600)"

echo "完成。Console 的「Monitoring」→「快訊」看得到這三條規則；出事時寄信到 ${email}"
