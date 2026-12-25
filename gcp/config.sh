# gcp/ 的共用設定：每支腳本開頭都會 source 這個檔，所以只要改這裡。
# 在本機和 VM 上都讀得到（VM 上 git clone 下來就有）；專案 ID 沒寫死，跟 gcloud 目前設定的專案走。
# 每個值都可以先 export 同名的環境變數蓋掉，例如 PROJECT_ID=別的專案 bash gcp/stop-all.sh

# ===== 改成你自己的值 =====
PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"   # 本機：gcloud config set project 專案ID；VM 上自動是 VM 所在的專案
REGION="${REGION:-asia-east1}"                 # 台灣彰化
ZONE="${ZONE:-asia-east1-b}"

VM1="${VM1:-tw-stock-vm1}"                     # infra：Airflow、RabbitMQ、Flower
VM2="${VM2:-tw-stock-vm2}"                     # worker：八個 Celery worker
VM1_MACHINE="${VM1_MACHINE:-e2-medium}"        # 2 vCPU（共用）／4 GB：Airflow、RabbitMQ、Flower 約 1.6 GB，夠用；不夠再改 e2-standard-2
VM2_MACHINE="${VM2_MACHINE:-e2-standard-2}"    # celery-ai 一個就吃約 2.3 GB，八個 worker 要 8 GB，不要再小
VM2_SPOT="${VM2_SPOT:-true}"                   # 方案 A：VM2 用 Spot（便宜約 7 成，Google 可能收回；VM1 每 5 分鐘檢查，被收回就開回來）
DISK_SIZE="${DISK_SIZE:-40GB}"                 # image＋bge-m3 模型（約 4.3 GB）＋log

SQL_INSTANCE="${SQL_INSTANCE:-tw-stock-pg}"
SQL_TIER="${SQL_TIER:-db-g1-small}"            # 1.7 GB 記憶體，這個資料量夠用；db-f1-micro（0.6 GB）跑八個 worker 太緊
SQL_STORAGE="${SQL_STORAGE:-10GB}"             # 目前資料約 1 GB，空間不夠會自動放大
SQL_AVAILABILITY="${SQL_AVAILABILITY:-ZONAL}"  # ZONAL：單一區域，壞了從備份還原；REGIONAL：高可用，另一個區域放備援機，費用加倍
WEB_RATE_LIMIT="${WEB_RATE_LIMIT:-600}"       # 網頁：同一個 IP 每分鐘最多幾個請求，超過回 429。一個人一分鐘很難超過 30；
                                              # 設寬一點是因為教室、公司裡大家共用同一個對外 IP，demo 時一起看不會被擋
RUN_MIN_INSTANCES="${RUN_MIN_INSTANCES:-0}"    # 0：沒人看就縮到零、不計費，第一個訪客等幾秒；改 1 常駐，每月多約 US$20
DB_USER="${DB_USER:-postgres}"                 # Cloud SQL 內建的管理帳號，和本機 .env 的 DB_USER 相同
DB_NAME="${DB_NAME:-tw_stock}"

REPO_URL="${REPO_URL:-https://github.com/hannahTai/G2-attention_stock_tracker-tw_stock.git}"
REPO_DIR="${REPO_DIR:-G2-attention_stock_tracker-tw_stock}"   # VM 上 clone 到家目錄底下的這個資料夾
AR_REPO="${AR_REPO:-tw-stock}"                 # Artifact Registry 的 image 倉庫
APP_IMAGE="${APP_IMAGE:-tw-stock-app}"         # 專案的 image（Dockerfile 的 app stage）
# Cloud Run 專用的服務帳戶（不用 VM 的）：網站是公開的，萬一被攻破，拿到的身分只有它自己要的權限
RUN_API_SA="tw-stock-run-api@${PROJECT_ID}.iam.gserviceaccount.com"   # 只能讀 db-password
RUN_WEB_SA="tw-stock-run-web@${PROJECT_ID}.iam.gserviceaccount.com"   # 什麼權限都沒有（網頁只打 API）

# Cloud Run 上 api、web 聽的埠號（deploy-run.sh 用 --command 指定；和本機 compose 的 8001、8502 無關）
API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-8501}"

# VM1 上各 Web 介面的埠號（只開在 VM1 的 127.0.0.1，用 tunnel.sh 連）和接到本機上的埠號
# 本機的 8080、5555、15672 已經有別的容器在用，所以接到 9080、9555、9672
AIRFLOW_PORT="${AIRFLOW_PORT:-8080}";  LOCAL_AIRFLOW_PORT="${LOCAL_AIRFLOW_PORT:-9080}"
FLOWER_PORT="${FLOWER_PORT:-5555}";    LOCAL_FLOWER_PORT="${LOCAL_FLOWER_PORT:-9555}"
RABBITMQ_UI_PORT="${RABBITMQ_UI_PORT:-15672}"; LOCAL_RABBITMQ_UI_PORT="${LOCAL_RABBITMQ_UI_PORT:-9672}"
RABBITMQ_AMQP_PORT="${RABBITMQ_AMQP_PORT:-5672}"   # VM2 的 worker 連 VM1 的這個埠號（走內部 IP）
# ==========================

# Secret Manager 的 secret 名稱 → .env 的變數名稱（env-from-secrets.sh、create-secrets.sh 用）
SECRETS=(
  "db-password:DB_PASSWORD"
  "rabbitmq-password:RABBITMQ_PASSWORD"
  "flower-password:FLOWER_PASSWORD"
  "airflow-password:AIRFLOW_PASSWORD"
  "airflow-jwt-secret:AIRFLOW_JWT_SECRET"
  "anthropic-api-key:ANTHROPIC_API_KEY"
  "finmind-token:FINMIND_TOKEN"
)

if [[ -z "${PROJECT_ID}" ]]; then
  echo "還沒設定專案：gcloud config set project {你的專案ID}" >&2
  exit 1
fi
# 只在這次執行用這個專案（不改 gcloud 的預設專案：PROJECT_ID=別的專案 只影響這一次）
export CLOUDSDK_CORE_PROJECT="${PROJECT_ID}"

# ---------- 共用的小工具 ----------
# 強密碼：只用 0-9a-f（48 碼）。@ : / $ 會讓連線字串、compose 的插值出錯，所以不用符號、用長度補強度
new_password() { openssl rand -hex 24; }

# secret 存不存在
secret_exists() { gcloud secrets describe "$1" >/dev/null 2>&1; }

# secret 最新版的值
secret_value() { gcloud secrets versions access latest --secret="$1"; }

# Cloud SQL 的內部 IP（只開了私有 IP，所以只有一顆）
sql_ip() { gcloud sql instances describe "${SQL_INSTANCE}" --format="value(ipAddresses[0].ipAddress)"; }

# Cloud Run 服務的網址（還沒部署就是空的）：run_url api|web
run_url() { gcloud run services describe "tw-stock-$1" --region="${REGION}" --format="value(status.url)" 2>/dev/null || true; }

# VM 用的服務帳戶（Compute Engine 預設的那個）
vm_sa() { echo "$(gcloud projects describe "${PROJECT_ID}" --format="value(projectNumber)")-compute@developer.gserviceaccount.com"; }

# VM 的內部 IP（同一個 VPC 互連用；停機重開不會變）
vm_internal_ip() { gcloud compute instances describe "$1" --zone="${ZONE}" --format="value(networkInterfaces[0].networkIP)"; }

# SSH 一律走 IAP 通道：防火牆只放 Google 的 IAP 網段進 22 埠，網路上其他人連不到 VM 的 SSH（setup-project.sh 設定）
SSH_FLAGS=(--zone="${ZONE}" --tunnel-through-iap)

# 把專案根目錄 .env 的某個變數設成某個值（值不經過 sed，特殊字元不會出事）
set_env() {
  local tmp
  tmp=$(mktemp)
  grep -vE "^$1=" .env > "${tmp}" || true
  printf '%s=%s\n' "$1" "$2" >> "${tmp}"
  cat "${tmp}" > .env   # 用 cat 覆寫：保留 .env 原本的權限
  rm -f "${tmp}"
}

# 拉最新程式後，用新版的這支腳本從頭重跑（bash 邊讀邊執行：不重跑的話，後面跑的可能還是舊版的內容）。
# 用法：在腳本開頭 pull_and_restart "$0" "$@"
pull_and_restart() {
  [[ -n "${TW_STOCK_PULLED:-}" ]] && return 0
  git pull --ff-only
  TW_STOCK_PULLED=1 exec bash "gcp/$(basename "$1")" "${@:2}"   # 腳本都先 cd 到專案根目錄了
}

# 在 VM 上執行一段指令
on_vm() { local vm="$1"; shift; gcloud compute ssh "${vm}" "${SSH_FLAGS[@]}" --command="$*"; }
