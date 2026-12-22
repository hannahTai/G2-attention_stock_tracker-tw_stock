# gcp/：雲端部署腳本

把整套系統搬上 GCP 的 gcloud 指令，整理成可以重跑的腳本。環境不靠手動點出來，而是一份可以重跑、可以進 git 的描述（Infrastructure as Code）。

雲端的樣子：

| 元件 | 放在哪裡 |
|------|---------|
| Airflow、RabbitMQ、Flower | VM1 `tw-stock-vm1`（e2-medium） |
| 八個 Celery worker | VM2 `tw-stock-vm2`（e2-standard-2，Spot） |
| PostgreSQL 17＋pgvector | Cloud SQL `tw-stock-pg`（db-g1-small，只開私有 IP，每天自動備份） |
| 密碼、金鑰 | Secret Manager |
| 資料 API、網頁 | Cloud Run `tw-stock-api`、`tw-stock-web` |
| image | Artifact Registry `tw-stock` |
| 分析倉儲 | BigQuery 資料集 `tw_stock` |

## 架構圖

![雲端架構](architecture.png)

- **藍線**：使用者看網頁。網頁 → 資料 API → Cloud SQL，全程 HTTPS，API 走私有 IP 讀資料庫。網頁是唯一公開的入口；資料 API 不公開，只有網頁和 VM 的服務帳戶能呼叫。
- **橘線**：每天的資料線。Airflow 排程 → RabbitMQ → VM2 的 worker 抓資料源、呼叫 Claude → 寫進 Cloud SQL；每天 23:50 Airflow 再把 Cloud SQL 上次同步之後改過的資料搬到 BigQuery（`scripts/sync_bigquery.py`：整天重做的表在 BigQuery 也整天替換，其他的用主鍵 MERGE）。
- **灰色虛線**：管理。Secret Manager 發密碼給 VM（和 Cloud Run 的 API）；本機用 gcloud 建資源、用 SSH 通道看 Airflow 和 Flower。
- 圖上沒畫 Artifact Registry：它只在 `deploy-run.sh` 放 image、Cloud Run 拉 image 時用到。

改圖：編輯 `architecture-source.html`（圖示用 `%%ICON_名稱%%` 佔位），用 stack-diagram 的 `fetch_icons.py` 抓圖示、`build.py` 組成 HTML，再截圖成 `architecture.png`。抓下來的圖示和組好的 HTML 不放進 repo（Google 的圖示只授權用在圖上，沒說可以再散布）。

機器之間都走內部 IP（同一個 VPC，預設規則就放行），不對外開任何埠號；Airflow、Flower 的畫面用 SSH 通道看。

## 設定

共用的值都在 `config.sh`：區域、VM 名稱與規格、Cloud SQL 規格、repo 網址。專案 ID 跟 gcloud 目前設定的專案走（`gcloud config set project {專案ID}`），不用寫進檔案。

## 步驟（照順序一步一步做）

執行環境有三種：

| 執行環境 | 指的是 | 怎麼進去 |
|---------|-------|---------|
| 本機 | 開發機上的 WSL 2（Ubuntu）終端機，位置在專案根目錄；已安裝 gcloud CLI、Docker，本機的 docker compose 也在這裡跑 | 開 WSL 終端機，`cd ~/projects/G2-attention_stock_tracker-tw_stock` |
| VM1 | GCE 虛擬機 `tw-stock-vm1`（infra） | 本機執行 `gcloud compute ssh tw-stock-vm1 --zone=asia-east1-b --tunnel-through-iap`，再 `cd ~/G2-attention_stock_tracker-tw_stock` |
| VM2 | GCE 虛擬機 `tw-stock-vm2`（worker） | 同上，VM 名稱換成 `tw-stock-vm2` |

管專案、開資源（建 VM、Cloud SQL、Secret Manager）都在本機下指令，用的是你登入 gcloud 的 Google 帳號；VM 上的腳本用的是 VM 的服務帳戶身分。離開 VM 打 `exit`。

每一步跑完沒有錯誤再做下一步；有錯誤就停下來，先看印出來的訊息。重跑沒關係：做過的會跳過。

| 步驟 | 執行環境 | 指令 | 說明 |
|-----|-------|-------|-------|
| 1 | 本機 | `gcloud auth login` | 登入 Google 帳號（瀏覽器跳出來按允許） |
| 2 | 本機 | `bash gcp/create-project.sh {專案ID}` | 建專案、綁帳單帳戶、設預算警告（見下面〈準備專案〉） |
| 3 | 本機 | `git push` | 把 `gcp/` 和改好的程式推上 GitHub：VM 是從 GitHub clone 程式的 |
| 4 | 本機 | `bash gcp/setup-project.sh` | 啟用 API、開 image 倉庫、準備 Cloud SQL 私有 IP 的網段 |
| 5 | 本機 | `bash gcp/create-vms.sh vm1` | 開 VM1：裝 Docker、clone 專案 |
| 6 | VM1 | `bash gcp/probe-sources.sh` | 每個資料源打一次，確認沒擋雲端 IP。**有 FAIL 就停在這裡** |
| 7 | 本機 | `bash gcp/create-vms.sh vm2` | 開 VM2 |
| 8 | 本機 | `bash gcp/create-secrets.sh` | 密碼自動產生、金鑰從本機 `.env` 讀，放進 Secret Manager；授權 VM 讀取、寫 BigQuery；另外建 Cloud Run 專用的服務帳戶（API 只能讀資料庫密碼，網頁什麼都不能讀） |
| 9 | 本機 | `bash gcp/create-cloudsql.sh` | 開 Cloud SQL（PostgreSQL 17、私有 IP、每天自動備份）、建 airflow 資料庫（要 5～10 分鐘） |
| 10 | 本機 | `bash gcp/migrate-db.sh` | 先暫停本機的排程、做一份新的備份，經 VM1 還原到 Cloud SQL，再逐表對帳筆數。BigQuery 已經有資料的話（第二次以後），搬完到 Airflow 觸發 `tw_stock_bigquery_sync` 勾 `full`，整張重搬一次（還原後寫入時間會倒退，增量看不出來）。**搬完之後資料以雲端為準，本機排程保持暫停、只用來開發**（兩邊都跑會各寫各的，Claude API、FinMind 的用量也變兩倍） |
| 11 | VM1 | `bash gcp/env-from-secrets.sh vm1` | 寫 VM1 的 `.env`：密碼從 Secret Manager 拿，IP 向 GCP 查 |
| 12 | VM1 | `bash gcp/start-vm1.sh` | 建表、初始化 Airflow、起 RabbitMQ、Flower、Airflow |
| 13 | VM2 | `bash gcp/env-from-secrets.sh vm2` | 寫 VM2 的 `.env` |
| 14 | VM2 | `bash gcp/start-vm2.sh` | 起八個 worker（第一次要下載 bge-m3 模型，等幾分鐘） |
| 15 | 本機 | `bash gcp/tunnel.sh` | 接 SSH 通道：瀏覽器開 http://localhost:9080 （Airflow）、http://localhost:9555 （Flower，看八個 worker 都上線） |
| 16 | 瀏覽器 | Airflow 畫面 | 手動觸發 `tw_stock_stock_line`（選最近一個交易日），每一步都變綠 |
| 17 | VM1 | `bash gcp/deploy-run.sh api v1` | API 上 Cloud Run，印出網址（也寫進 VM1 的 `.env`，每天的檢查要打）。API 不公開：只授權網頁和 VM 呼叫，所以最後的檢查回 403 是對的 |
| 18 | VM1 | `bash gcp/deploy-run.sh web v1`，再 `docker compose up -d --no-deps airflow-scheduler` | 網頁上 Cloud Run，印出網址：打開就是雲端版的網站；重開 scheduler 讓每天的檢查讀到兩個網址 |
| 19（選做） | 本機 | `bash gcp/create-monitoring.sh {你的 email}` | 網站連不上、資料庫硬碟快滿、VM 記憶體不夠時寄信給你 |
| 20（選做） | 本機 | `bash gcp/map-domain.sh www.{你的網址}`，加完 DNS 後 `bash gcp/map-domain.sh status www.{你的網址}` | 用自己買的網址開網頁（Google 免費發 HTTPS 憑證，接上去不另外收錢）。第一次會先叫你跑 `gcloud domains verify` 證明網址是你的；接著印出要加到 DNS 的紀錄（用 Cloudflare 的話雲朵要關成灰色）。原本的 run.app 網址照樣能用 |

上線之後兩台 VM、Cloud SQL 24 小時開著，不用開開關關。平常的操作：

| 時機 | 執行環境 | 指令 | 說明 |
|-----|-------|-------|-------|
| 從公開的 API 換成不公開（只要做一次） | VM1 | `git pull`、`bash gcp/env-from-secrets.sh vm1`、`docker compose up -d --no-deps airflow-scheduler`，再 `bash gcp/deploy-run.sh web v{下一版}`，**最後**才 `bash gcp/deploy-run.sh api v{下一版}` | 先讓每天的檢查和網頁開始帶 token，再把 API 關起來，網站中間不會斷 |
| 改了程式 | VM1／VM2／VM1 | `git push` 後 `bash gcp/start-vm1.sh`、`bash gcp/start-vm2.sh`、`bash gcp/deploy-run.sh api\|web v{下一版}` | 拉新程式、重 build、重起 |
| 想馬上更新 BigQuery（不等 23:50） | 瀏覽器 | Airflow 畫面手動觸發 `tw_stock_bigquery_sync` | 只搬上次同步之後改過的，約 1 分鐘；勾 `full` 是整張重搬（Cloud SQL 還原過之後要做一次） |
| 收到警告信 | 瀏覽器 | Console 的「Monitoring」→「快訊」 | 看是哪一條規則、從什麼時候開始 |
| 資料被改壞、要救回來 | 本機 | `gcloud sql backups list --instance=tw-stock-pg`，或還原到某個時間點（見〈上線配置〉） | 7 天內任一時間點都救得回來；還原完到 Airflow 觸發 `tw_stock_bigquery_sync` 勾 `full`，BigQuery 才會跟著回去 |
| 面試、demo 前後（怕 VM2 被收回） | 本機 | 先 `gcloud compute instances stop tw-stock-vm2 --zone=asia-east1-b`，再 `gcloud compute instances set-scheduling tw-stock-vm2 --zone=asia-east1-b --provisioning-model=STANDARD`，再 `start` | VM2 暫時換回一般 VM（那幾天每月多約 US$38 的比例）；結束後同樣步驟換回 `SPOT` |
| 整套暫停（例如試用額度快用完） | 本機 | `bash gcp/stop-all.sh`，要再開 `bash gcp/start-all.sh` | VM 關機、Cloud SQL 停用，只剩硬碟和備份的錢（約每月 US$11）。真的不用了要刪掉才不收錢：Cloud SQL 開了刪除保護，先 `gcloud sql instances patch tw-stock-pg --no-deletion-protection` 才刪得掉 |

`vm-startup.sh` 不用自己跑：`create-vms.sh` 把它設成 VM 的開機腳本，每次開機檢查 Docker、Docker 的 log 上限、Ops Agent，沒裝的才裝。

## 準備專案（步驟 1、2）

只做一次，在本機執行。

```bash
# 登入（瀏覽器跳出來選自己的 Google 帳號、按允許）
gcloud auth login

# 建專案、切過去、綁帳單帳戶、設預算警告（每月 US$110，花到 50%、90%、100% 寄信）
# 專案 ID 自己取：全 GCP 不能重複，6～30 個小寫字母、數字、-；被用過的話換一個
bash gcp/create-project.sh tw-stock-1219
```

帳單帳戶不只一個的話，腳本會列出來、請你指定：`bash gcp/create-project.sh tw-stock-1219 {帳單帳戶ID}`。帳單帳戶是台幣的話，預算自動設成 NT$3,500。

最後印出「帳單：True」和預算那一列，就可以做下一步。預算警告只寄信，**不會自動關機**，收到信要自己去關。

預算是用「扣試用額度之前」的金額算的（`--credit-types-treatment=EXCLUDE_ALL_CREDITS`）。GCP 預設會先扣額度，試用期間淨花費一直是 0，警告永遠不會響。

## 埠號

- **VM 上**：RabbitMQ、Flower、Airflow 用標準埠號 5672、15672、5555、8080（`docker-compose.yml` 的預設；`env-from-secrets.sh` 只把 `.env` 的 `RABBITMQ_PORT` 設回 5672）。`tunnel.sh` 把它們接到本機的 9672、9555、9080。
- **本機**：這幾個標準埠號已經有別的容器在用，`.env` 改成 5673、15673、5556、8081（`RABBITMQ_PORT`、`RABBITMQ_UI_PORT`、`FLOWER_PORT`、`AIRFLOW_PORT`）。
- **Cloud Run**：api、web 聽 8000、8501（`config.sh` 的 `API_PORT`、`WEB_PORT`，`deploy-run.sh` 啟動時指定），和本機的 8001、8502 無關。

## 上線配置（方案 A）

24 小時開著，規格夠用就好；不花錢的保護都開著。六個方案的比較見下面〈預算〉。

| 元件 | 規格 | 理由 |
|-----|-----|-----|
| VM1 | e2-medium（4 GB） | Airflow、RabbitMQ、Flower 約 1.6 GB |
| VM2 | e2-standard-2（8 GB），**Spot** | celery-ai 一個就吃約 2.3 GB，八個 worker 要 8 GB，不能再小；用 Spot 便宜約 7 成 |
| Cloud SQL | db-g1-small（1.7 GB） | 資料約 1 GB，向量只有約 93 MB；db-f1-micro（0.6 GB）跑八個 worker 太緊 |
| Cloud Run | 沒人看縮到零 | 不計費；一陣子沒人看之後，第一個訪客要等幾秒 |

### Spot VM 是什麼

Spot VM 是 Google 機房裡暫時沒人用的機器，打 3～4 折租給你。條件是：付全價的客戶需要機器時，Google 會把它收回去讓給對方。就像航空公司的候補機位，便宜，但有全價乘客要搭就得讓位。

**被收回時會發生什麼：**

1. Google 只提前 30 秒通知，VM2 被強制關機。
2. 設定成「停機」不是「刪除」（`--instance-termination-action=STOP`），硬碟、程式、下載好的 bge-m3 模型都還在。
3. VM1 每 5 分鐘檢查一次（`start-vm1.sh` 裝的 crontab），發現 VM2 停了就把它開回來。
4. VM2 開機後八個 worker 自己起來（compose 設了 `restart: unless-stopped`）。
5. 做到一半的任務不會丟：worker 做完才向 RabbitMQ 確認（`common/worker.py` 的 `task_acks_late`），沒確認的任務回到佇列，VM2 開回來後接著做。股價線的步驟另外有 Airflow 的重試（15～60 分鐘後再試）。

結果是資料線可能晚 5～10 分鐘，資料不會掉。

**多常被收回：** Google 不保證，要看機房當下忙不忙。e2-standard-2 這種小規格通常不容易被收回，可能幾天到幾週一次；但也可能某天連續好幾次，機房很滿時甚至要等有空機器才開得回來。

**為什麼只有 VM2 用 Spot：**

| | VM1（Airflow、RabbitMQ） | VM2（worker） |
|---|---|---|
| 停了會怎樣 | 排程停擺、任務佇列不見，整條資料線停住 | 任務留在 VM1 的佇列，晚一點跑 |
| 適不適合 Spot | 不適合 | 適合：worker 沒有自己的狀態，任務可以重跑 |

VM2 換成 Spot，每月從約 US$54 降到約 US$16。

**面試、demo 那幾天**：怕當下剛好被收回，照〈平常的操作〉把 VM2 暫時換回一般 VM；或在 `config.sh` 把 `VM2_SPOT` 改成 `false`，就是方案 F（兩台都用一般 VM，每月約 US$130）。

**面試可以這樣講**：worker 沒有狀態、任務可以重試，所以 worker 那台用 Spot VM，省了約 7 成的運算成本；被收回時由 VM1 自動開回來，做到一半的任務留在佇列裡，開回來接著做。

### 不花錢的保護

下面這些不花錢（或幾乎不花錢）：

- **備份**：每天台灣 02:00 自動備份、留 14 天；另外可以還原到 7 天內任一時間點。
- **刪除保護**：Cloud SQL 要先關掉保護才刪得掉。
- **SSH 不對外**：只能經過 Google 的 IAP 連進去（要先登入 Google 帳號），網路上的掃描機器人連不到。
- **不開對外埠號**：資料庫只有私有 IP；Airflow、Flower 只開在 VM1 內部，用 `tunnel.sh` 看。
- **log 不塞爆硬碟**：每個容器的 log 最多 30 MB。
- **資料 API 不公開**：網頁是從伺服器呼叫 API，瀏覽器不會直接打它，所以 API 只授權網頁和 VM 的服務帳戶呼叫（帶 Google 發的 ID token，`common/api_auth.py`）。沒帶的請求 Cloud Run 直接回 403，碰不到程式和資料庫。自己要看 API 的 `/docs`：本機跑 `gcloud run services proxy tw-stock-api --region=asia-east1`，開 http://localhost:8080/docs 。
- **網頁的流量限制**：同一個 IP 每分鐘最多 600 個請求（`config.sh` 的 `WEB_RATE_LIMIT`），超過回 429、不打 API（`dashboard/rate_limit.py`）；CSS、JS 不算。一個人一分鐘很難超過 30 個；設寬一點是因為教室裡大家共用同一個對外 IP。
- **被狂刷也不會帳單爆掉**：Cloud Run 最多開 3 個容器（`--max-instances=3`），被刷的時候網站變慢，費用不會一直往上加；網路層的大流量攻擊（封包灌爆）由 Google 的前端網路自己吸收。

還原到某個時間點（例如誤刪資料前一刻），會另外開一台新的實例，確認沒問題再切過去：

```bash
gcloud sql instances clone tw-stock-pg tw-stock-pg-restore --point-in-time="2026-12-19T09:00:00Z"   # 時間是 UTC：台灣時間減 8 小時
```

## 預算

asia-east1 的牌價估算，開資源前用 Pricing Calculator（cloud.google.com/products/calculator）再確認。Spot 的價格會浮動。

### 六個方案

都是 24 小時開著，網頁和 API 都放 Cloud Run（在免費額度內）。**採用方案 A。**

| 方案 | 怎麼配 | 每月約 |
|-----|-------|-------|
| **A. 兩台 VM＋Cloud SQL，worker 用 Spot（採用）** | VM1 e2-medium（4 GB）＋VM2 用 Spot 的 e2-standard-2（8 GB）＋Cloud SQL db-g1-small | **US$91** |
| B. 兩台 VM，資料庫自己架 | VM1 e2-medium（Airflow＋PostgreSQL 容器）＋VM2 e2-standard-2，不用 Cloud SQL | US$100 |
| C. 一台 VM＋託管資料庫 | 一台自訂規格 2 vCPU／12 GB 跑 Airflow 和八個 worker＋Cloud SQL db-g1-small | US$104 |
| D. 一台 VM 全包（CPU 多一點） | 一台自訂規格 3 vCPU／14 GB 跑整份 docker-compose（含資料庫） | US$98 |
| E. 一台 VM 全包（最省） | 一台 e2-highmem-2（2 vCPU／16 GB）跑整份 docker-compose（含資料庫） | US$86 |
| F. 兩台 VM＋Cloud SQL，都用一般 VM | 同 A，但 VM2 用一般 VM | US$130 |

| | A（採用） | B | C | D | E | F |
|---|---|---|---|---|---|---|
| 試用額度撐多久 | 撐滿 90 天 | 約 90 天 | 約 87 天 | 撐滿 90 天 | 撐滿 90 天 | 約 69 天 |
| 穩定度 | 中：VM2 可能被收回，幾分鐘內自動開回來 | 中：VM1 記憶體有點緊（約 2.5／4 GB） | 高 | 高 | 中：只有 2 顆 CPU，AI 那步較慢 | 高 |
| 資料庫備份 | Cloud SQL 自動備份 | 自己備份 | Cloud SQL 自動備份 | 自己備份 | 自己備份 | Cloud SQL 自動備份 |
| 面試能講的 | 分散式、託管資料庫、用 Spot 省成本 | 分散式，資料庫自己顧 | 託管資料庫 | 會部署上雲 | 會部署上雲、會控制成本 | 分散式、託管資料庫 |

- **自訂規格（C、D）**：GCP 可以自己選幾顆 CPU、幾 GB 記憶體。八個 worker 約 8 GB，加上 Airflow 約 1.6 GB、資料庫約 1 GB，所以挑 12～14 GB。
- **資料庫自己架（B、D、E）**：`tw_stock_backup` 每天的 pg_dump 照常能用，但備份檔和資料庫在同一台 VM 上，機器壞了會一起不見，要另外複製到 Cloud Storage（每月幾分錢）。
- **A 和 F 只差 VM2 是不是 Spot**：`config.sh` 的 `VM2_SPOT` 改成 `false` 就是 F。

### 方案 A 的每月花費

| 項目 | 每月 |
|------|-----|
| VM1 e2-medium | 約 US$27 |
| VM2 e2-standard-2（Spot） | 約 US$16 |
| VM 硬碟（40 GB × 2） | 約 US$9 |
| 外部 IP（2 個：VM1 每小時 US$0.005、VM2 是 Spot 每小時 US$0.0025） | 約 US$5.5 |
| Cloud SQL db-g1-small＋硬碟＋備份 | 約 US$30 |
| Cloud Run、監控、Artifact Registry、Secret Manager、BigQuery、流量 | 約 US$3（大多在免費額度內） |
| **合計** | **約 US$91（約 NT$3,000）** |

- **試用額度**：US$300、90 天內有效，方案 A 撐得滿 90 天。用完或到期帳戶只會停用，**不會向信用卡收費**，除非你自己按了「啟用完整帳戶」。
- **預算警告**：`create-project.sh` 設每月 US$110（台幣帳戶 NT$3,500），花到 50%、90%、100% 各寄一次信。這筆預算用扣額度之前的金額算，試用期間也會照實通知。

## 換密碼

以資料庫密碼為例（其他的 secret 一樣，只是不用改 Cloud SQL）：

```bash
# 本機：新密碼加成 secret 的新版本，再同步到 Cloud SQL
new=$(openssl rand -hex 24)
printf '%s' "$new" | gcloud secrets versions add db-password --data-file=-
gcloud sql users set-password postgres --instance=tw-stock-pg --password="$new"
# VM1、VM2：重寫 .env、重起容器
bash gcp/env-from-secrets.sh vm1 && bash gcp/start-vm1.sh
bash gcp/env-from-secrets.sh vm2 && bash gcp/start-vm2.sh
# Cloud Run 的 API 讀的是 latest：重新部署一次就換到新密碼
bash gcp/deploy-run.sh api v{下一版}
```

RabbitMQ 的密碼只在第一次建 volume 時生效，換的話還要在 VM1 上 `docker compose exec rabbitmq rabbitmqctl change_password rabbitmq {新密碼}`。
