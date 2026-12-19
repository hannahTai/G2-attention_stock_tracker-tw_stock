-- app 層（表名開頭 app_）：規則引擎算出的結果，給網頁讀
-- 規則見 docs/rules.md；由 analyze/task.py 的 analyze_progress 寫入，每天只處理當天
-- 每個交易日每檔一列；重跑某天只換掉那天的列，process_date 記最後一次是哪天算的
-- 由 common.repository.create_tables() 執行；已存在就跳過

CREATE TABLE IF NOT EXISTS app_progress (
    trade_date        DATE        NOT NULL,
    stock_id          VARCHAR(10) NOT NULL,
    count_start       DATE        NOT NULL,
    streak3           SMALLINT     NOT NULL,
    streak5           SMALLINT     NOT NULL,
    in10              SMALLINT     NOT NULL,
    in30              SMALLINT     NOT NULL,
    streak3_left      SMALLINT,
    streak5_left      SMALLINT,
    in10_left         SMALLINT,
    in30_left         SMALLINT,
    steps_left        SMALLINT,
    closest_path      VARCHAR(10),
    punished_by       VARCHAR(40),
    has_full_history  BOOLEAN     NOT NULL,
    period_start      DATE,
    period_end        DATE,
    resume_date       DATE,
    next_listed_date  DATE,
    next_punish_round SMALLINT,
    next_period_start DATE,
    next_period_end   DATE,
    next_resume_date  DATE,
    process_date      DATE        NOT NULL,
    loaded_at         TIMESTAMP(0) NOT NULL DEFAULT LOCALTIMESTAMP(0),
    PRIMARY KEY (trade_date, stock_id)
);
COMMENT ON TABLE app_progress IS '每檔注意股離處置還差幾次、處置中幾號出關（每個交易日每檔一列）';
COMMENT ON COLUMN app_progress.trade_date IS '交易日';
COMMENT ON COLUMN app_progress.stock_id IS '證券代號（最近 30 個營業日被列過注意的）';
COMMENT ON COLUMN app_progress.count_start IS '從哪天開始算（上次處置公告的隔一個營業日；之前沒處置過就是資料第一天）';
COMMENT ON COLUMN app_progress.streak3 IS '連續幾個營業日被列第 1 款（門檻 3）';
COMMENT ON COLUMN app_progress.streak5 IS '連續幾個營業日被列第 1～8 款（門檻 5）';
COMMENT ON COLUMN app_progress.in10 IS '最近 10 個營業日內有幾天被列第 1～8 款（門檻 6）';
COMMENT ON COLUMN app_progress.in30 IS '最近 30 個營業日內有幾天被列第 1～8 款（門檻 12）';
COMMENT ON COLUMN app_progress.streak3_left IS '連 3 日還差幾次：之後每個營業日都被列第 1 款，再幾天達標；今天達標為 NULL';
COMMENT ON COLUMN app_progress.streak5_left IS '連 5 日還差幾次：之後每個營業日都被列第 1～8 款，再幾天達標；今天達標為 NULL';
COMMENT ON COLUMN app_progress.in10_left IS '10 日 6 次還差幾次（已算進會滑出窗口的日子）；今天達標為 NULL';
COMMENT ON COLUMN app_progress.in30_left IS '30 日 12 次還差幾次（已算進會滑出窗口的日子）；今天達標為 NULL';
COMMENT ON COLUMN app_progress.steps_left IS '還差幾次：四條裡最少的；今天達標為 NULL';
COMMENT ON COLUMN app_progress.closest_path IS '最快達標的那條（同分依 streak3、streak5、in10、in30 的順序）';
COMMENT ON COLUMN app_progress.punished_by IS '今天達到哪幾條，例如 streak3,in10；沒有為 NULL';
COMMENT ON COLUMN app_progress.has_full_history IS '前面有沒有足夠的資料（30 個營業日）；沒有的話 in30 可能偏少';
COMMENT ON COLUMN app_progress.period_start IS '處置起日：公布當天到出關當天都有值；沒有為 NULL，下同';
COMMENT ON COLUMN app_progress.period_end IS '處置迄日';
COMMENT ON COLUMN app_progress.resume_date IS '出關：迄日的下一個營業日，恢復正常交易';
COMMENT ON COLUMN app_progress.next_listed_date IS '只差一次時：假設再被列注意的那天（下一個營業日）；不是只差一次為 NULL，下同';
COMMENT ON COLUMN app_progress.next_punish_round IS '那次會是第幾次處置（最近 30 個營業日內已處置過 → 2）';
COMMENT ON COLUMN app_progress.next_period_start IS '處置起日（再列那天的下一個營業日）';
COMMENT ON COLUMN app_progress.next_period_end IS '處置迄日（5 個營業日；連 3／連 5 日含第 13 款 7 個；8/10 前舊制 10／12 個）';
COMMENT ON COLUMN app_progress.next_resume_date IS '恢復正常交易的日子；未來的營業日依開休市日期推算，臨時休市要隔天重算才會反映';
COMMENT ON COLUMN app_progress.process_date IS '哪一天算的（台灣日期；重跑會更新）';
COMMENT ON COLUMN app_progress.loaded_at IS '寫入時間（台灣時間）';

CREATE TABLE IF NOT EXISTS app_progress_date (
    trade_date   DATE        NOT NULL,
    stock_id     VARCHAR(10) NOT NULL,
    path         VARCHAR(10) NOT NULL,
    counted_date DATE        NOT NULL,
    process_date DATE        NOT NULL,
    loaded_at    TIMESTAMP(0) NOT NULL DEFAULT LOCALTIMESTAMP(0),
    PRIMARY KEY (trade_date, stock_id, path, counted_date)
);
COMMENT ON TABLE app_progress_date IS '每一條（連 3 日、連 5 日…）計入了哪幾天';
COMMENT ON COLUMN app_progress_date.trade_date IS '交易日（哪一天的進度）';
COMMENT ON COLUMN app_progress_date.stock_id IS '證券代號';
COMMENT ON COLUMN app_progress_date.path IS 'streak3／streak5／in10／in30';
COMMENT ON COLUMN app_progress_date.counted_date IS '這一條計入的一天';
COMMENT ON COLUMN app_progress_date.process_date IS '哪一天算的（台灣日期；重跑會更新）';
COMMENT ON COLUMN app_progress_date.loaded_at IS '寫入時間（台灣時間）';

-- ---------- 預測：明天會不會被列注意（predict/task.py 的 predict_notice 寫入；predict/backtest.py 回算過去）----------
-- 每個交易日收盤後，用到那天為止的資料訓練、預測下一個交易日；一天一檔一列（全部上市公司）。重跑同一天只換掉那天的列
CREATE TABLE IF NOT EXISTS app_notice_prediction (
    trade_date     DATE         NOT NULL,
    stock_id       VARCHAR(10)  NOT NULL,
    target_date    DATE         NOT NULL,
    p_notice       REAL         NOT NULL,
    p_counted      REAL         NOT NULL,
    p_clause1      REAL         NOT NULL,
    ret6           REAL,
    volume_ratio60 REAL,
    notices10      SMALLINT     NOT NULL,
    backfilled     BOOLEAN      NOT NULL,
    created_at     TIMESTAMP(0) NOT NULL DEFAULT LOCALTIMESTAMP(0),
    PRIMARY KEY (trade_date, stock_id)
);
COMMENT ON TABLE app_notice_prediction IS '預測下一個交易日會不會被列注意（機器學習，用過去的行情和被列紀錄估計；不是股價預測）';
COMMENT ON COLUMN app_notice_prediction.trade_date IS '用哪一天（含）為止的資料預測';
COMMENT ON COLUMN app_notice_prediction.stock_id IS '證券代號（只有上市公司）';
COMMENT ON COLUMN app_notice_prediction.target_date IS '預測哪一天：trade_date 的下一個交易日（date_utils.next_trading_days）';
COMMENT ON COLUMN app_notice_prediction.p_notice IS '那天被列注意（任何一款）的機率，0～1，已校正';
COMMENT ON COLUMN app_notice_prediction.p_counted IS '那天被列第 1～8 款（計入處置）的機率，0～1；不會大於 p_notice';
COMMENT ON COLUMN app_notice_prediction.p_clause1 IS '那天被列第 1 款的機率，0～1；不會大於 p_counted（只差連續 3 次第 1 款的聽牌股，要第 1 款才觸發處置）';
COMMENT ON COLUMN app_notice_prediction.ret6 IS '近 6 個交易日漲幅（%）；網頁點開時顯示';
COMMENT ON COLUMN app_notice_prediction.volume_ratio60 IS '當天成交量是前 60 個交易日平均的幾倍；網頁點開時顯示';
COMMENT ON COLUMN app_notice_prediction.notices10 IS '近 10 個交易日（含當天）被列注意幾天；網頁點開時顯示';
COMMENT ON COLUMN app_notice_prediction.backfilled IS 'true＝上線前用 walk-forward 回算的（只用那天以前的資料訓練）；false＝當天收盤後實際算的';
COMMENT ON COLUMN app_notice_prediction.created_at IS '寫入時間（台灣時間）';

-- 聽牌股「明天觸發處置」的機率再校正（predict/task.py 的 calibrate_punish 寫入）：一天一列，存 Platt 的兩個參數，
-- app_prediction_result 套用到那天的聽牌股。存參數不存每檔的結果：之後 app_progress 重算、聽牌的換了，也照樣套得到
CREATE TABLE IF NOT EXISTS app_punish_calibration (
    trade_date DATE         NOT NULL PRIMARY KEY,
    intercept  REAL         NOT NULL,
    slope      REAL         NOT NULL,
    cases      INT          NOT NULL,
    created_at TIMESTAMP(0) NOT NULL DEFAULT LOCALTIMESTAMP(0)
);
COMMENT ON TABLE app_punish_calibration IS '聽牌股明天觸發處置的機率再校正：模型是對全部股票校正的，聽牌股剛連續被列，原本的機率每一段都低了 15～20 個百分點';
COMMENT ON COLUMN app_punish_calibration.trade_date IS '套用到哪一天的預測（app_notice_prediction.trade_date）';
COMMENT ON COLUMN app_punish_calibration.intercept IS 'Platt：校正後＝1／(1＋e^-(intercept＋slope×logit(原本的機率)))';
COMMENT ON COLUMN app_punish_calibration.slope IS '同上';
COMMENT ON COLUMN app_punish_calibration.cases IS '用了幾個例子：那天收盤時已經知道結果的聽牌股（至少 predict/model.py 的 MIN_PUNISH_CASES 個；不夠的那天沒有列）';
COMMENT ON COLUMN app_punish_calibration.created_at IS '寫入時間（台灣時間）';
