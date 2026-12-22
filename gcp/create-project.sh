#!/usr/bin/env bash
# 第 0 步的指令版：建專案 → gcloud 切到這個專案 → 綁帳單帳戶 → 設預算警告。
# 在本機、專案根目錄執行（先 gcloud auth login 過）：
#   bash gcp/create-project.sh tw-stock-1219                  # 專案 ID 自己取：全 GCP 不能重複，6～30 個小寫字母、數字、-
#   bash gcp/create-project.sh tw-stock-1219 {帳單帳戶ID}      # 有好幾個帳單帳戶時，指定用哪一個
# 已經做過的步驟會跳過，重跑沒關係。
set -euo pipefail

# ===== 改成你自己的值 =====
BUDGET_NAME="tw-stock"
BUDGET_USD=110           # 每月預算：方案 A 預估約 US$91（見 gcp/README.md 的〈預算〉）；帳單帳戶是台幣的話換成 BUDGET_TWD
BUDGET_TWD=3500
# ==========================

project="${1:-}"
[[ -n "${project}" ]] || { echo "用法: bash gcp/create-project.sh {專案ID} [帳單帳戶ID]" >&2; exit 1; }

echo "=== 1/4 建專案 ${project} ==="
if gcloud projects describe "${project}" >/dev/null 2>&1; then
  echo "已經存在，跳過"
else
  gcloud projects create "${project}" --name="${BUDGET_NAME}"
fi

echo "=== 2/4 gcloud 切到這個專案 ==="
gcloud config set project "${project}"

echo "=== 3/4 綁帳單帳戶 ==="
account="${2:-}"
if [[ -z "${account}" ]]; then
  mapfile -t accounts < <(gcloud billing accounts list --filter="open=true" --format="value(name)")
  if [[ "${#accounts[@]}" -ne 1 ]]; then
    gcloud billing accounts list
    echo "帳單帳戶有 ${#accounts[@]} 個：從上面挑一個 ACCOUNT_ID，再跑一次 bash gcp/create-project.sh ${project} {帳單帳戶ID}" >&2
    exit 1
  fi
  account="${accounts[0]}"
fi
account="${account#billingAccounts/}"
if [[ "$(gcloud billing projects describe "${project}" --format="value(billingEnabled)")" == "True" ]]; then
  echo "已經綁好，跳過"
else
  gcloud billing projects link "${project}" --billing-account="${account}"
fi

echo "=== 4/4 預算警告 ${BUDGET_NAME} ==="
# 設預算的 API 要在專案裡先啟用；budgets 指令要用 --billing-project 指定拿哪個專案的 API 額度（不指定會被拒絕：USER_PROJECT_DENIED）
gcloud services enable billingbudgets.googleapis.com cloudbilling.googleapis.com
if gcloud billing budgets list --billing-account="${account}" --billing-project="${project}" --format="value(displayName)" | grep -qx "${BUDGET_NAME}"; then
  echo "已經存在，跳過"
else
  currency=$(gcloud billing accounts describe "${account}" --format="value(currencyCode)")
  case "${currency}" in
    USD) amount="${BUDGET_USD}USD" ;;
    TWD) amount="${BUDGET_TWD}TWD" ;;
    *)   echo "帳單帳戶的幣別是 ${currency}：改這支腳本開頭的金額再跑一次" >&2; exit 1 ;;
  esac
  # 花到 50%、90%、100% 寄信給帳單帳戶的管理員（就是你）。只通知，不會自動關機
  # EXCLUDE_ALL_CREDITS：用「扣試用額度之前」的金額算。預設會先扣額度，試用期間淨花費一直是 0，警告永遠不會響
  gcloud billing budgets create --billing-account="${account}" --billing-project="${project}" \
    --display-name="${BUDGET_NAME}" \
    --budget-amount="${amount}" \
    --credit-types-treatment=EXCLUDE_ALL_CREDITS \
    --filter-projects="projects/${project}" \
    --threshold-rule=percent=0.5 \
    --threshold-rule=percent=0.9 \
    --threshold-rule=percent=1.0
fi

echo "=== 確認 ==="
echo "專案：$(gcloud config get-value project 2>/dev/null)"
echo "帳單：$(gcloud billing projects describe "${project}" --format="value(billingEnabled)")（要是 True）"
gcloud billing budgets list --billing-account="${account}" --billing-project="${project}" --format="table(displayName,amount.specifiedAmount)"
echo "下一步：git push（把 gcp/ 推上 GitHub），再 bash gcp/setup-project.sh"
