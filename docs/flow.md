# 執行流程

> 2026-11-13 整理，2026-11-24 更新

| 步驟 | 讀 | 寫 | 做什麼 |
|---|---|---|---|
| crawler | API | `raw_*` | 抓資料，存原文 |
| transform | `raw_*` | `stage_*` | 整理成表 |
| analyze | `stage_*` | `app_*` | 規則引擎算離處置還差幾次 |
| predict | `stage_*`、`app_progress` | `app_notice_prediction`、`app_punish_calibration` | 機器學習預測下一個交易日誰會被列注意 |
| ai | `stage_*`、前面的 AI 結果 | `ai_*` | 公告分類、新聞摘要、新聞 RAG、同一件事、卡片 AI 摘要 |

資料線分兩條，各自排程。網站的 VIEW 再把兩邊的結果合起來：

```
股價線（證交所）  crawler → raw_* → transform → stage_*（注意股、處置股、收盤行情…）→ analyze → app_* → predict
                                                    │
                                          stage_watched_stock（要關注哪些股票）
                                                    ↓
新聞線（觀測站、FinMind、新聞網站）  crawler → raw_* → transform → stage_*（重大訊息、新聞）→ ai → ai_*

app VIEW（把 app_*、ai_* 合起來）→ API → 網頁
```

| | 股價線 | 新聞線 |
|---|---|---|
| Airflow DAG | `tw_stock_stock_line` | `tw_stock_news_line` |
| 排程 | 每天 18:00（休市日由 check_trading_day 判斷、直接結束；證交所還沒公布就每小時重試，到 22:00） | 每天 08:00、11:00、14:00、17:00、20:00、23:00，加上股價線跑完那一次 |
| crawler | 證交所（日曆 → 收盤行情 → 處置股 → 注意股，依序） | 觀測站、FinMind、新聞網頁（兩條平行） |
| transform | 注意股、處置股、注意累計名單、收盤行情、市場成交、開休市日期、公司清單 | 重大訊息（清單、全文）、新聞（清單、網頁） |
| 最後一步 | predict（預測明天；在 analyze 還差幾次之後） | ai（公告分類、新聞摘要、新聞 RAG、同一件事、卡片 AI 摘要） |
| 跑完 | analyze 成功就更新 Asset `tw_stock://stage/notice`，觸發一次新聞線 | 每次都跑（已經抓完整的、30 分鐘內剛抓過的跳過） |
| 同一時間只跑一輪 | `max_active_runs=1` | `max_active_runs=1` |

為什麼分兩條：證交所一天公布一次（17:30～17:45），公告、新聞隨時都有，FinMind 又限制速度（6 秒一個）。分開以後還差幾次 18:00 很快就算好，不用等新聞；新聞抓失敗也不影響還差幾次。

兩條線怎麼接起來：新聞線讀 `stage_watched_stock`（往前 30 個交易日被列注意過的上市公司，和監控名單同一批）決定查哪些公司；當天的名單要等股價線整理好，還沒有（早上、週末）就用之前最近一個交易日的名單。卡片 AI 摘要要用當天的注意股、處置股、收盤行情和公告、新聞，所以只寫這三樣證交所資料都整理好的日子：股價線的 analyze 成功（18:00 起，證交所晚公布就晚一點）就觸發一次新聞線，當天新被列注意的股票馬上查公告、新聞，當天的卡片也馬上寫（一檔一天寫一次；新聞線正在跑就排在它後面）。每一檔還要那天的新聞清單、那個月的公告清單在注意股抓到以後又抓過、上個月的公告清單也抓過才寫：17:00 那次跑到一半股價線才跑完，當天新被列注意的股票那一輪沒抓，或抓失敗（例如 FinMind 429），那檔就等下一輪抓到了再寫（寫錯了不會自己更正，不能寫成「沒有公告和新聞」；寫完以後只有出現新公告才重寫）。沒寫成的（股價線很晚才跑完、最後一次新聞線失敗）之後的新聞線會補：卡片摘要往前看 7 天，補還沒寫的。

## 每天怎麼跑

Airflow（`dags/`，畫面在 http://localhost:8081）只管排程和順序：什麼時候跑、先做哪一步、失敗了要不要往下、重試。每一步是一個 task，用 DockerOperator 起一個專案 image 的臨時容器（課程的串法三），在容器裡跑 `python -m pipeline.steps <步驟>`：產生一批任務、送進 Celery 的佇列、等做完（數量多的小任務照樣由 Celery worker 做），跑完容器就刪掉。Airflow 不裝專案的套件、不放專案的程式；臨時容器接 `tw_stock_network`，用服務名稱連 db、rabbitmq；連線設定和金鑰在 task 執行時才從 Airflow 的環境變數複製進容器，不會出現在 Airflow 畫面上。每一步的結束代碼：0 成功（沒有要做的、沒設 `ANTHROPIC_API_KEY` 時要呼叫 Claude 的步驟也算）、1 失敗。

只有一條規則：抓資料的步驟常常是「大部分成功、少數幾份失敗」，所以抓資料之後的下一步（下一份資料、整理）前一步失敗也照做（Airflow 的 trigger_rule none_skipped：失敗照做，被跳過就跟著跳過；DAG 裡寫 `keep_going=True`）；其他步驟前一步失敗就不做（例如整理失敗就不算還差幾次、不跑 AI）。

每一步處理這一輪排定的那天（台灣時間；Airflow 啟動時補跑錯過的那一輪、重試，都還是排定的那天）；被股價線觸發、手動觸發的沒有排定時間，處理這一輪建立的那天。同一輪的每一步都是同一天，跑過午夜也一樣。每一步開始時都比對 `schema/*.sql` 和資料庫上次建表時的雜湊值（記在資料庫 `tw_stock` schema 的 COMMENT，還原舊備份也看得出來），不一樣就失敗、不寫：先跑 `wsl docker compose run --rm setup`（建表、更新 VIEW）再重跑。

**股價線**（`tw_stock_stock_line`，每天 18:00，一輪不到一分鐘）：

1. **crawler**：證交所分步驟依序（後面要靠前面判斷那天是不是交易日）：`crawl_twse_calendar` 開休市日期、市場成交 → `crawl_twse_stock_price` 收盤行情 → `check_trading_day` 分岔：休市（假日、週末、平常的週六）走 `skip_no_trading`，後面全部跳過（只抓了開休市日期、收盤行情那兩下；不抓處置股、注意股，不重試、不觸發新聞線）；平日卻沒有收盤行情的，例如颱風假還沒確認，照常往下→ `crawl_twse_punish` 處置股 → `crawl_twse_notice` 注意股、注意累計名單、上市公司清單。某一份抓失敗就記下來，繼續抓下一份，下一步照樣做。收盤行情 14:30 就有了；處置股、注意股 17:30～17:45 才公布，萬一還沒公布，處置股那一步失敗：每小時重試一次、最多 4 次（到 22:00 多一點）。注意股（含注意累計名單）通常一起公布，偶爾名單晚一點：也是每小時重試、最多 4 次（注意累計名單只有最新一份，錯過就補不回來）。開休市日期是證交所一時連不上才會失敗：15 分鐘後重試、最多 2 次；收盤行情 14:30 就公布了，18:00 抓不到是證交所出狀況：30 分鐘後重試、最多 4 次（到 20:00 左右）。平常 22:00 多一點就跑完；處置股、注意股都很晚才好的少見情況會跑過 23:00，那天的檢查會報，隔天看得到結果。最後的 `end` 接在 `analyze`（休市是 `skip_no_trading`）後面：算不出還差幾次（例如注意股、處置股沒抓到）這一輪就算失敗；只缺不影響還差幾次的（收盤行情、注意累計名單），這一輪是綠的、那一步是紅的，要看 Airflow 上的格子。
2. **transform**（`transform_twse`）：每份 raw 整理成 stage。crawler 有失敗照樣跑（raw 沒抓到就跳過）；程式出錯（例如官方改了欄位）就不跑 analyze。
3. **analyze**：先確認往前 30 個交易日的交易日、注意股、處置股都有資料，缺一天那天就不算（會算錯）；再算每檔離處置還差幾次。成功就觸發一次新聞線。
4. **predict**：用到今天為止的資料重新訓練三個模型（被列注意、被列第 1～8 款、被列第 1 款），預測下一個交易日每檔上市公司被列的機率，寫進 `app_notice_prediction`（重跑換掉那天的）；再用以前聽牌股的結果，算那天聽牌股「明天觸發處置」機率的再校正參數，寫進 `app_punish_calibration`。只做這一輪的最後一天；那天沒有收盤行情、或之前的交易日還不夠訓練就跳過、不算失敗；失敗 15 分鐘後重試、最多 2 次，不影響新聞線（新聞線看的是 analyze）。回補不預測，過去的日子用 `uv run python -m predict.backtest --start YYYYMMDD` 回算（walk-forward：每天只用那天以前的資料訓練，標成 backfilled；不蓋掉當天實際算的）。

**新聞線**（`tw_stock_news_line`，08:00、11:00、14:00、17:00、20:00、23:00，加上股價線跑完那一次）：讀 `stage_watched_stock` 決定查哪些公司，分兩條平行，最後一起寫卡片：

```
start ┬ 觀測站：crawl_mops_list → crawl_mops_detail → transform_mops ──────→ ai_classify ──────────────────────┐
      └ 新聞：crawl_stock_news → crawl_news_detail → transform_stock_news → ai_summary → ai_embed → ai_story ┴→ ai_card
```

1. **crawler**：觀測站（`crawl_mops_list` 重大訊息清單 → `crawl_mops_detail` 全文）、新聞（`crawl_stock_news` FinMind 清單 → `crawl_news_detail` 新聞網頁）。新聞網頁是別人家的網站，打開時有限制：只打 http(s)、不打內部網址（每一站轉址都檢查）、只讀網頁、最多 5 MB、60 秒內讀完（太慢算暫時性的失敗，會重試）。
2. **transform**（`transform_mops` 重大訊息、`transform_stock_news` 新聞）：各自那條抓完就整理成 stage。crawler 有失敗照樣跑；程式出錯就不跑那條的 AI。
3. **ai**：兩條各自整理完就做自己的 AI：觀測站 `ai_classify` 公告分類、新聞 `ai_summary` 新聞摘要（ai worker 不用閒著等另一條）。新聞那條接著 `ai_embed` 新聞 RAG → `ai_story` 同一件事；兩條在 `ai_card` 卡片 AI 摘要匯合，每一步都是前一步成功才做（AI 的步驟有任務失敗也算成功：失敗的那幾則記在 `tw_stock.job_run`，下一輪再排，不擋住後面的向量、卡片；整批都失敗（至少 3 個全部失敗，例如金鑰過期、額度用完）才算失敗，Airflow 上看得到紅色）：卡片只在兩條都整理好、AI 都成功時才寫（資料不完整寫出來的卡片不會自己更正；沒寫成的，下一輪新聞線會補）。失敗只影響 AI 的結果，網站照常。沒設 `ANTHROPIC_API_KEY` 時要呼叫 Claude 的步驟什麼都不做，新聞 RAG、同一件事照做。

**回補**（`tw_stock_backfill`，手動觸發，表單填開始、結束（空的＝補到今天）、要不要全部重抓）：兩條線都跑，先股價線、再新聞線（新聞線要讀股價線整理好的注意股）。股價線有失敗照樣跑新聞線；最後的 `end` 要兩條線都成功，哪一條失敗這一輪就算失敗。不重試、沒有時間上限。

同一條線同一時間只跑一輪（`max_active_runs=1`），兩條線、回補可以同時跑：每一步寫入都只讓比較新的抓取蓋掉舊的，重跑不會重複。建表、更新 VIEW 會鎖住很多表，在 `wsl docker compose run --rm setup` 做（`docker compose up` 時也會跑）：要挑資料線沒在跑的時候（在 Airflow 畫面上看沒有正在跑的 tw_stock_* ），不然可能和正在寫的步驟互相卡住。

## 有失敗時怎麼查、怎麼補

1. 有沒有成功：Airflow 畫面上 `tw_stock_stock_line`、`tw_stock_news_line` 每一輪的每一步（紅色＝失敗）。
2. 點失敗的 task 看 log 裡標 `✗` 的行，或查任務歷史：`SELECT task, args, error FROM tw_stock.job_run WHERE status = 'failure' AND started_at >= CURRENT_DATE`。

| log 裡看到 | 意思 | 怎麼做 |
|---|---|---|
| `crawl_notice(date_yyyymmdd='20261113') ✗ 連線逾時` | 那一份沒抓到 | 補跑那天 |
| `transform_twse`（或 `transform_mops`、`transform_stock_news`）失敗，後面的 `analyze`（或 AI）是 upstream_failed | 整理時程式出錯 | 修好程式再補跑 |
| `缺少必要的資料，不算：[...]` | 那天需要的資料還沒有 | 補跑那天 |

3. 補跑 11/13：觸發 `tw_stock_backfill`，開始、結束都填 `20261113`（兩條線都跑）。重跑不會重複（見下面的冪等）。只補其中一步：Airflow 上對那一輪失敗的 task 按 Clear（後面的 task 會接著跑），或在本機一步一步跑（順序照上面每條線的步驟）：

```
uv run python -m pipeline.steps crawl_twse_punish --start 20261113 --end 20261113
uv run python -m pipeline.steps transform_twse --start 20261113 --end 20261113
uv run python -m pipeline.steps analyze        --start 20261113 --end 20261113
```

單獨跑 AI 的步驟時照順序：新聞線的 crawler、transform 跑完再跑 ai（卡片只看公告、新聞清單抓過沒，整理成 stage 要在它前面）。

- 改了規則或 transform，要從 raw 重算一段期間：`scripts\run_rebuild.bat 20260701`（先跑測試，再跑 transform、analyze，不打 API）。
- 官方事後更正了某天的資料：`tw_stock_backfill` 從那天補到今天。還差幾次要往回看 30 個交易日，所以會一起重算到今天。
- 注意累計名單只有最新一份，漏跑要在下一個交易日收盤前補。

## crawler：API → raw

| 資料 | API | 一份涵蓋 | raw_key |
|---|---|---|---|
| 開休市日期 | `holidaySchedule` | 一年 | `2026` |
| 每日市場成交 | `afterTrading/FMTQIK` | 一個月 | `202611` |
| 每日收盤行情 | `afterTrading/MI_INDEX`（`type=ALLBUT0999`） | 一天 | `20261120` |
| 注意股 | `announcement/notice` | 一天 | `20261113` |
| 處置股 | `announcement/punish`（查當天～＋14 天） | 一天 | `20261113` |
| 上市公司清單 | OpenAPI `t187ap03_L` | 快照 | 抓取日期 |
| 注意累計名單 | `announcement/notetrans`（只有最新一份） | 一天 | 名單日期 |
| 重大訊息 | 觀測站 `t05st01` | 一家一個月 | `1303_202611` |
| 重大訊息全文 | 觀測站 `t05st01_detail`（DR 是 `t59sb01_detail`） | 一則公告 | `9908_20261102_1` |
| 個股新聞 | FinMind `TaiwanStockNews` | 一檔一天（UTC） | `2330_20261120` |
| 新聞網頁 | 每則新聞的連結 | 一則新聞 | news_id＝連結的 md5 |

- 重大訊息、新聞查被關注的上市公司：`stage_watched_stock`（往前 30 個交易日被列注意過的上市公司，和監控名單同一批）；那天還沒有名單（股價線還沒跑、週末）用之前最近一個交易日的。重大訊息查當月和上個月，新聞查那天和往前 7 天（`NEWS_LOOKBACK_DAYS`）。
- 新聞網頁不存全文（著作權），只存 `<head>`（標題、導言）、轉址後的網址、全文字數。論壇貼文不抓；被擋、轉址這類永久失敗記一列，之後不再抓。
- raw 只新增不修改，成功、失敗都留；讀的時候只拿最新一份成功的。
- 已經抓完整的不再抓（加 `--refetch` 全部重抓）。「完整」＝資料不會再變之後抓的：

| 資料 | 什麼時候算完整 |
|---|---|
| 注意股 | 回應裡有那天的日期 |
| 處置股 | 「資訊更新日期」在那天或之後 |
| 收盤行情 | 有個股的表 |
| 注意累計名單 | 名單日期是這一輪的那天（只有最新一份，休市那天照存前一天的） |
| 一個月的資料（市場成交） | 那個月過完以後抓的 |
| FinMind 新聞清單 | 隔天 08:00 以後抓的（FinMind 的一天是 UTC） |

- 還不完整的重大訊息清單（當月）、新聞清單，30 分鐘內剛抓過的也先不抓（`REFETCH_GAP`）：重跑、手動多跑幾次也不會一直打觀測站、FinMind。但在今天的注意股抓到以前抓的清單算舊的，剛抓過也重抓：股價線跑完接著跑的新聞線照樣重抓 17:00 那次抓的清單，當天的卡片不會漏掉傍晚的公告、新聞。

- 看得到那天的資料就算公布了，不管幾點。注意股和處置股一起公布：處置股公布了、注意股是空的，就是那天真的沒人被列。
- 還沒公布就抓的存成失敗，下一輪再抓（空名單不是「沒人被列」）。看不到資料時，先看日曆、再看收盤行情，判斷那天是不是交易日：

| 那天 | 怎麼判斷 | 怎麼做 |
|---|---|---|
| 休市 | 開休市日期寫休市，或週末而且沒寫補行交易 | 沒有資料是正常的，馬上算數 |
| 交易日 | 日曆上有交易，收盤行情也有個股資料 | 一定要等到資料：存成失敗、下一輪再抓；22:00 還沒有就看得到失敗 |
| 不知道（例如颱風假） | 日曆上有交易，但收盤行情一直沒有 | 存成失敗，不用時間猜。analyze 不需要那天（市場成交會標成沒交易），資料不會錯；之後的市場成交出來，就自動確認是休市 |
- 暫時性的失敗（逾時、5xx、429）等 5 秒重試，最多 3 次；內容不對、被擋不重試。

## transform：raw → stage

- 一個 crawl 任務對應一個 transform 任務，例如 `crawl_notice` → `transform_notice`；只讀成功的 raw，任務之間互不依賴。
- 注意股、款次：那天先清掉再寫入（官方拿掉的列也會消失）。其他：用主鍵更新，這批沒有的列不動。
- 重大訊息條款對照表（第 1～51 款）是固定資料，寫在 `schema/stage.sql`。
- 新聞清單只整理和 crawler 同一個範圍的（每天被關注的上市公司，那天和往前 7 天）。一次性的回補（例如全部上市公司的新聞）自己整理，每天的資料線不跟著重做。

## 去重與冪等

同一段期間重跑幾次、分到好幾個 worker 同時跑，結果都一樣：

| 層 | 怎麼寫 |
|---|---|
| raw | 只新增，每抓一次一列（主鍵含 `fetched_at`） |
| stage | `INSERT … ON CONFLICT (主鍵) DO UPDATE`，只讓比較新的抓取（`source_fetched_at`）覆蓋；同一批主鍵重複的先只留最新一列 |
| app | 同一個交易裡先刪那天、再寫入 |
| ai | 同一個 prompt 版本已經有結果的不再問；重算 stage、app 不會刪掉 AI 結果 |

驗證：`uv run pytest -m integration`（另建測試用資料庫，測完刪掉；包含 8 個執行緒同時寫同一筆，最後一定是最新的）。

## ai：stage → ai

| 項目 | 任務 | 一次處理 | 寫入 |
|---|---|---|---|
| 公告分類 | `classify_announcement` | 一則公告 | `ai_announcement_label` |
| 新聞摘要 | `summarize_news` | 一則新聞（被關注的股票、全文至少 200 字） | `ai_news_summary` |
| 新聞 RAG | `embed_news` | 一天的新聞 | `ai_news_embedding` |
| 同一件事 | `group_news_stories` | 整段區間 | `ai_news_story` |
| 卡片 AI 摘要 | `summarize_card` | 一檔一天（監控名單上的每一張：`stage_watched_stock` 的上市公司；那天的注意股、處置股、收盤行情整理好、這檔的公告和新聞清單抓到了才寫，往前 7 天補沒寫成的；寫完以後又出現新的公告（例如傍晚才發），下一輪重寫） | `ai_card_summary` |

同一筆、同一個 prompt 版本呼叫 Claude 失敗 3 次（例如拒答、回答被截斷）就不再問（`repository.MAX_FAILED_CALLS`，看 `ai_llm_call` 的失敗紀錄）：新聞線一天跑 6 次，不擋的話會一直重問、一直花錢。換 prompt 版本重新算。新聞摘要的網頁打不開、全文太短（不呼叫 Claude）：在 `ai_news_summary` 記一列「跳過」（`model`＝`skipped`、摘要空的、`summary_ok` 為否，網站不顯示），1 天後才再試（一天最多一次，新聞超過 7 天就不在範圍裡），不會一直重抓同一個被擋的網頁；5xx、429、逾時是暫時的，照樣重試，重試用完還是連不上（而且我們這邊網路是通的）也記一列「跳過」，1 天後再試。

## 常用指令

```
uv run python -m pipeline.steps analyze                 # 只跑一步（今天；可加 --start、--end，crawler 可加 --refetch）
uv run python -m analyze.backtest                       # 回測
uv run python -m predict.backtest --start 20260415      # 預測的 walk-forward 回算（寫進資料表；加 --dry-run 只印準確率）
uv run pytest                                           # 測試（連不到 PostgreSQL 的整合測試自動跳過）
uv run python scripts/check_health.py                   # 檢查股價線的結果、網站、備份（Airflow 每天 23:00 跑；手動加 --notify 跳 Windows 通知）
uv run python scripts/ai_report.py                      # AI 最近 7 天：每個版本問幾筆、重問幾成、失敗幾次、花多少、幾成沒通過檢查（可加 --days 30）
uv run python scripts/check_backup.py                   # 備份還原到另一個資料庫，確認還原得回來（做完刪掉）
```

改了 `schema/` 的欄位：程式不會刪表重建；已經存在的表要加欄位，在 schema 裡寫 `ALTER TABLE … ADD COLUMN IF NOT EXISTS`（例如 `schema/ai.sql` 的 `ai_card_summary.announcement_count`），其他改法要自己下 `ALTER TABLE`。

改完程式在本機跑 `uv run ruff check .` 和 `uv run pytest`；DAG 的檢查（`tests/test_dags.py`）要在裝了 Airflow 的 image 裡跑：`docker compose exec airflow-scheduler sh -c "uv pip install -q --python /opt/airflow-venv/bin/python pytest && python -m pytest tests/test_dags.py --noconftest"`。

## 備份

`scripts/backup_db.py`：pg_dump 整個資料庫 → `data/backup/tw_stock_<日期>_<時間>.sql.gz`，留最近 14 份（不鎖表；`.env` 可設 `BACKUP_DIR`）。

確認備份還原得回來（每個月一次，或改了備份的方式以後）：`uv run python scripts/check_backup.py`。把最新一份還原到另一個資料庫 `tw_stock_restore_check`（備份檔裡的 DROP／CREATE DATABASE、`\connect` 拿掉，正式的資料庫不碰），每張表數列數、和正式的比，做完刪掉。

真的要還原（會蓋掉整個 tw_stock）：

```bash
gzip -dc data/backup/tw_stock_20261114_233000.sql.gz | wsl docker exec -i postgres psql -U postgres -d postgres
```

## 排程（Airflow）

| DAG | 時間 | 做什麼 |
|---|---|---|
| `tw_stock_stock_line` | 每天 18:00（證交所還沒公布就每小時重試，到 22:00） | 股價線 |
| `tw_stock_news_line` | 每天 08:00、11:00、14:00、17:00、20:00、23:00，加上股價線跑完那一次 | 新聞線 |
| `tw_stock_backup` | 每天 23:30 | `scripts/backup_db.py` |
| `tw_stock_health_check` | 每天 23:00 | `scripts/check_health.py` |
| `tw_stock_backfill` | 手動 | 回補一段期間 |

- 時間都是台灣時間；Airflow 跑在 docker compose 裡（`airflow-apiserver`、`airflow-scheduler`、`airflow-dag-processor`），電腦關機或 WSL 停掉時不會跑；Airflow 再啟動時只補最近錯過的那一輪（`catchup=False`），更早錯過的不補，要補就跑 `tw_stock_backfill`（每天的檢查會報上一個交易日沒有結果）。被股價線觸發的那次新聞線處理今天：手動重跑過去某天的股價線，不會順便補那天的新聞，要補用 `tw_stock_backfill`。
- 每一步的 log 在 Airflow 畫面上（檔案在 `data/airflow/logs/`）；永久的紀錄是 `tw_stock.job_run`。
- 每天的檢查（`scripts/check_health.py`）看：今天是交易日（週六的補行交易日也算）、過了 22:50，規則引擎就要有今天的結果（`app_progress`），上一個交易日也要有；新聞線最近 4 小時內有成功抓到新聞清單（每一輪都會重抓當天的清單，太久沒有＝新聞線沒在跑：Airflow 停了、一直失敗、FinMind 的 token 過期；不看新聞網頁有沒有失敗，新聞網站常擋，會天天誤報）；資料 API 的 `/health`、網頁打得開；最新的備份在 1.5 天內。有問題結束代碼 1：`tw_stock_health_check` 那個 task 變紅。
- 手動跑一次：DAG 右上角的 Trigger。登入帳號 `admin`，密碼是 `.env` 的 `AIRFLOW_PASSWORD`。
- 以前的 Windows 工作排程器（`G2-attention_stock_tracker-daily`、`-news`、`-backup`、`-check`）要停用或刪掉，不然會和 Airflow 重複跑：`Unregister-ScheduledTask -TaskName G2-attention_stock_tracker-daily -Confirm:$false`（四個都做）。
