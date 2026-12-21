#!/usr/bin/env bash
# 確認每個資料源都肯回應這台機器（雲端 IP 有可能被擋）。每個來源只打一次，不會造成負擔。
# 在 VM1 上、專案根目錄執行：bash gcp/probe-sources.sh
# 想對照的話，在本機上也跑一次：兩邊結果不同，就是擋了雲端 IP。
# 全部 OK 才往下做；TWSE 或 MOPS 被擋，就改成抓取留在本機（雲地混合），先別開 Cloud SQL。
set -euo pipefail

# 和 crawler/client.py 一樣的 User-Agent
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
ROC_YEAR=$(( $(date +%Y) - 1911 ))
MONTH=$(date +%-m)
YESTERDAY=$(date -d yesterday +%F)
failed=0

# 打一次，印出 HTTP 狀態、花了幾秒、回應的開頭（被擋時常常是 200 但回一頁 HTML，所以也要看內容）
probe() {
  local name="$1"; shift
  local body code_time
  body=$(mktemp)
  code_time=$(curl -sS -o "${body}" -w "%{http_code} %{time_total}s" -L --compressed --max-time 30 -A "${UA}" "$@" 2>&1) || true
  local code="${code_time%% *}"
  local head
  head=$(head -c 120 "${body}" | tr -d '\000' | tr '\n\r' '  ')
  rm -f "${body}"
  if [[ "${code}" == "200" ]]; then
    printf "OK    %-22s %s  %s\n" "${name}" "${code_time}" "${head}"
  else
    printf "FAIL  %-22s %s  %s\n" "${name}" "${code_time}" "${head}"
    failed=1
  fi
}

echo "這台機器的對外 IP：$(curl -s -4 --max-time 10 ifconfig.me || echo 查不到)"
probe "TWSE 注意股說明"     "https://www.twse.com.tw/rwd/zh/announcement/notetrans?response=json"
probe "TWSE 每月成交"       "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json&date=$(date +%Y%m)01"
probe "TWSE OpenAPI 公司"   "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
probe "MOPS 重大訊息"       -X POST -H "Content-Type: application/json" \
  -d "{\"companyId\":\"2330\",\"year\":\"${ROC_YEAR}\",\"month\":\"${MONTH}\",\"firstDay\":\"1\",\"lastDay\":\"1\"}" \
  "https://mops.twse.com.tw/mops/api/t05st01"
probe "FinMind 個股新聞"    "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockNews&data_id=2330&start_date=${YESTERDAY}"
probe "新聞網站 udn"        "https://udn.com/news/index"
probe "新聞網站 鉅亨"       "https://news.cnyes.com/"
probe "新聞網站 財訊"       "https://www.wealth.com.tw/"

if [[ "${failed}" == 1 ]]; then
  echo "有來源沒回 200：看上面 FAIL 那幾行的內容，在本機上再跑一次對照。"
  exit 1
fi
echo "全部 OK：打 exit 回本機，下一步 bash gcp/create-vms.sh vm2"
