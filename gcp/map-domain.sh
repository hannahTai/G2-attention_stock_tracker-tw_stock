#!/usr/bin/env bash
# 把自己買的網址接到 Cloud Run 的網頁（tw-stock-web），Google 自動發免費的 HTTPS 憑證。
# 資料 API 不公開（只有網頁和 VM 能呼叫），所以只接網頁。
# 在本機執行（要用「驗證過網址擁有權」的那個 Google 帳號登入 gcloud，VM 的身分不行）：
#   bash gcp/map-domain.sh www.你的網址.com          # 接上去，印出要加的 DNS 紀錄
#   bash gcp/map-domain.sh status www.你的網址.com   # 看 DNS 紀錄和憑證好了沒
# 同一個網址再跑一次不會重建，只會再印一次要加的 DNS 紀錄。
set -euo pipefail
cd "$(dirname "$0")/.."
source gcp/config.sh

usage() {
  echo "用法: bash gcp/map-domain.sh <網址>" >&2
  echo "      bash gcp/map-domain.sh status <網址>" >&2
  exit 1
}

# 網址對應的資料（gcloud 的 --format 寫法，例如 table(...)）；還沒接就回非 0
describe() { gcloud beta run domain-mappings describe --domain="$1" --region="${REGION}" "${@:2}"; }

# 要加到 DNS 的紀錄；名稱空白＝網址本身。一筆都沒印就是 Google 還在準備，過一分鐘再跑一次 status
print_records() {
  describe "$1" --flatten="status.resourceRecords" \
    --format="table(status.resourceRecords.name:label=名稱,status.resourceRecords.type:label=類型,status.resourceRecords.rrdata:label=值)"
}

if [[ "${1:-}" == status ]]; then
  domain="${2:-}"; [[ -n "${domain}" ]] || usage
  echo "=== ${domain} 要加的 DNS 紀錄 ==="
  print_records "${domain}"
  echo "=== 狀態（Ready 是 True 就好了；DNS 剛加通常要 15 分鐘到幾小時）==="
  describe "${domain}" --flatten="status.conditions" \
    --format="table(status.conditions.type:label=項目,status.conditions.status:label=狀態,status.conditions.message:label=說明)"
  exit 0
fi

domain="${1:-}"; [[ -n "${domain}" && $# -eq 1 ]] || usage
domain="${domain,,}"; domain="${domain#https://}"; domain="${domain#http://}"; domain="${domain%%/*}"

echo "=== 1/3 確認網址擁有權 ==="
# 驗證過上層網址（例如 你的網址.com），底下的 www. 也算數
verified=""
while read -r owned; do
  [[ -n "${owned}" ]] || continue
  if [[ "${domain}" == "${owned}" || "${domain}" == *".${owned}" ]]; then verified="${owned}"; fi
done < <(gcloud domains list-user-verified --format="value(id)")
if [[ -z "${verified}" ]]; then
  # 猜上層網址：最後兩段；台灣這種 .com.tw、.org.tw 取最後三段
  IFS=. read -ra parts <<< "${domain}"; n=${#parts[@]}
  root="${parts[n-2]}.${parts[n-1]}"
  if (( n >= 3 )) && [[ "${parts[n-2]}" =~ ^(com|org|net|edu|gov|idv)$ ]]; then root="${parts[n-3]}.${root}"; fi
  echo "這個 Google 帳號還沒驗證過 ${domain} 的擁有權。請先跑："
  echo "  gcloud domains verify ${root}"
  echo "瀏覽器會打開 Search Console：照它給的 TXT 紀錄加到買網址那邊的 DNS，按「驗證」，成功後再跑一次這支腳本。"
  exit 1
fi
echo "已驗證：${verified}"

echo "=== 2/3 把 ${domain} 接到 tw-stock-web ==="
if describe "${domain}" --format="value(metadata.name)" >/dev/null 2>&1; then
  echo "已經接好了，不用重建"
else
  gcloud beta run domain-mappings create --service=tw-stock-web --domain="${domain}" --region="${REGION}"
fi

echo "=== 3/3 到買網址的網站，DNS 設定加這幾筆 ==="
print_records "${domain}"
cat <<MSG

- 用 Cloudflare 的話：這幾筆的雲朵要按成灰色（DNS only），開著橘色 Google 發不了憑證。
- 加完等 15 分鐘到幾小時，跑 bash gcp/map-domain.sh status ${domain}，Ready 是 True 就能開 https://${domain}
- 原本的 run.app 網址照樣能用，每天的健康檢查也繼續打 run.app，不用改。
- 不想接了：gcloud beta run domain-mappings delete --domain=${domain} --region=${REGION}
MSG
