#!/usr/bin/env bash
# VM 的開機腳本（create-vms.sh 掛進 VM 的 metadata）：每次開機以 root 執行，已經裝好的部分會跳過。
# 裝三樣：Docker 的 log 上限、Ops Agent（把記憶體、硬碟用量和系統 log 送到 Cloud Monitoring）、Docker。
# 不用自己執行。系統安全更新由 Ubuntu 內建的 unattended-upgrades 每天自動裝。
set -euo pipefail

# Docker 的 log 上限：每個容器最多 3 個 10 MB 的檔，24 小時跑幾個月也不會塞爆硬碟
# 要在 Docker 第一次啟動前寫好；Docker 已經在跑的話重啟才生效
if [[ ! -f /etc/docker/daemon.json ]]; then
  install -m 0755 -d /etc/docker
  echo '{"log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}}' > /etc/docker/daemon.json
  if systemctl is-active --quiet docker; then systemctl restart docker; fi
fi

# Ops Agent：沒有它，Cloud Monitoring 只看得到 CPU，看不到記憶體和硬碟（create-monitoring.sh 的警告要用）
if [[ ! -d /opt/google-cloud-ops-agent ]]; then
  curl -fsSL https://dl.google.com/cloudagents/add-google-cloud-ops-agent-repo.sh -o /tmp/add-ops-agent.sh
  bash /tmp/add-ops-agent.sh --also-install
  rm -f /tmp/add-ops-agent.sh
fi

if command -v docker >/dev/null 2>&1; then
  exit 0
fi

# Docker 官方 apt repository（和本機 WSL 裝的方式相同）
apt-get update
apt-get install -y ca-certificates curl git
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
codename="$(. /etc/os-release && echo "${VERSION_CODENAME}")"
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${codename} stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
