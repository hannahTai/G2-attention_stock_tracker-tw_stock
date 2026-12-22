#!/usr/bin/env bash
# 開 VM：裝好 Docker、clone 專案、把自己加進 docker 群組。
# 在本機執行：
#   bash gcp/create-vms.sh vm1     # 只開 VM1（先用它跑 probe-sources.sh，確定資料源沒擋雲端 IP）
#   bash gcp/create-vms.sh         # 兩台都開（已經存在的跳過）
# 第一次 gcloud compute ssh 會幫你產生 SSH 金鑰，問 passphrase 時可以直接按 Enter。
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

case "${1:-all}" in
  vm1) targets=("${VM1}:${VM1_MACHINE}") ;;
  vm2) targets=("${VM2}:${VM2_MACHINE}") ;;
  all) targets=("${VM1}:${VM1_MACHINE}" "${VM2}:${VM2_MACHINE}") ;;
  *)   echo "用法: bash gcp/create-vms.sh [vm1|vm2|all]" >&2; exit 1 ;;
esac

for target in "${targets[@]}"; do
  vm="${target%%:*}"; machine="${target#*:}"

  echo "=== ${vm}（${machine}）==="
  if gcloud compute instances describe "${vm}" --zone="${ZONE}" >/dev/null 2>&1; then
    echo "已經存在，跳過建立"
  else
    # 方案 A：VM2 用 Spot。被 Google 收回時是「停機」不是刪掉，硬碟留著，VM1 會把它開回來（start-vm1.sh 設定）
    spot=()
    if [[ "${vm}" == "${VM2}" && "${VM2_SPOT}" == true ]]; then
      spot=(--provisioning-model=SPOT --instance-termination-action=STOP)
    fi
    # --scopes=cloud-platform：VM 的身分可以呼叫 GCP 的 API（讀 Secret Manager、推 image、寫 BigQuery）
    # 實際能做什麼還要看 IAM 授權（create-secrets.sh 授權讀 secret）
    gcloud compute instances create "${vm}" \
      --zone="${ZONE}" \
      --machine-type="${machine}" \
      --image-family=ubuntu-2404-lts-amd64 \
      --image-project=ubuntu-os-cloud \
      --boot-disk-size="${DISK_SIZE}" \
      --boot-disk-type=pd-balanced \
      --scopes=cloud-platform \
      --metadata-from-file=startup-script=vm-startup.sh \
      "${spot[@]}"
  fi

  echo "等開機腳本裝好 Docker（第一次約 2～3 分鐘）..."
  # 裝好＝Docker 服務在跑、docker 群組建好了（只看指令在不在不夠：指令先出現，群組、服務晚一點才好）
  ready=false
  for _ in $(seq 1 40); do
    if on_vm "${vm}" "systemctl is-active --quiet docker && getent group docker" >/dev/null 2>&1; then
      ready=true; break
    fi
    sleep 15
  done
  [[ "${ready}" == true ]] || { echo "${vm} 的 Docker 還沒裝好，過幾分鐘再執行一次這支腳本" >&2; exit 1; }

  # docker 群組：重新登入 SSH 後生效；專案 clone 到家目錄（repo 是公開的，不用帳密）
  on_vm "${vm}" "sudo usermod -aG docker \"\$USER\" && { [ -d ~/${REPO_DIR} ] || git clone ${REPO_URL} ~/${REPO_DIR}; }"
done

if [[ "${VM2_SPOT}" == true && "${1:-all}" != vm1 ]]; then   # 授權綁在 VM2 上，要等 VM2 開好（只開 VM1 時跳過）
  # VM1 要能把被收回的 VM2 開回來：VM 用的服務帳戶要有開關 VM 的權限。
  # 只給 VM2 這一台（不是整個專案）。Cloud Run 用自己的服務帳戶（create-secrets.sh），沒有這個權限
  gcloud compute instances add-iam-policy-binding "${VM2}" --zone="${ZONE}" \
    --member="serviceAccount:$(vm_sa)" \
    --role=roles/compute.instanceAdmin.v1 >/dev/null
fi

gcloud compute instances list --filter="name~^tw-stock-"
if [[ "${1:-all}" == vm2 ]]; then
  echo "下一步：bash gcp/create-secrets.sh"
else
  echo "下一步：gcloud compute ssh ${VM1} --zone=${ZONE} --tunnel-through-iap 進 VM1，再 cd ~/${REPO_DIR} && bash gcp/probe-sources.sh"
fi
