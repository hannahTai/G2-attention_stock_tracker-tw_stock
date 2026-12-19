"""預測的模型：三個梯度提升樹（scikit-learn 的 HistGradientBoostingClassifier），各預測一個答案：
下一個交易日被列注意（任何一款，p_notice）、被列第 1～8 款（計入處置，p_counted）、被列第 1 款（p_clause1：
只差連續 3 次第 1 款的聽牌股，要第 1 款才觸發處置）。

訓練（fit）：只用 day 以前、已經知道答案的列；最後 CALIBRATION_DAYS 個交易日不拿來訓練，留給 isotonic 校正機率
（照時間切：同一檔相鄰幾天很像，隨機切會讓校正太樂觀）。校正時不重訓分類器（FrozenEstimator），一天只訓練三次。
每天重新訓練、不存模型檔：資料一年約 26 萬列，訓練一次幾秒。

scikit-learn 只在函式裡 import：pipeline/steps.py、Celery worker 一啟動就載入 predict/task.py，
image 還沒裝 scikit-learn 時，其他步驟照樣能跑。
"""
import dataclasses
import datetime
import os

import pandas as pd

from predict.features import FEATURES, LABELS

CALIBRATION_DAYS = 20      # 最後幾個交易日留給校正
MIN_TRAIN_DAYS = 40        # 訓練至少要這麼多個交易日（加上校正的，不夠就不預測）
MIN_PUNISH_CASES = 50     # 聽牌股的再校正：以前至少要這麼多個知道結果的例子（兩種結果都要有）
MAX_PROBABILITY = 0.99    # 機率最高寫到 99%：校正用的日子不多，isotonic 碰到極端的會給剛好 0 或 1，寫「100%」太武斷
THREADS = os.environ.get("OMP_NUM_THREADS", "2")   # 梯度提升樹預設用滿全部核心，會搶到同一台的其他 worker


class NotEnoughHistory(ValueError):
    """day 以前知道答案的交易日不夠訓練（資料剛開始的頭幾個月）。"""


@dataclasses.dataclass
class Models:
    notice: object      # 校正過的分類器（被列注意）
    counted: object     # 校正過的分類器（被列第 1～8 款）
    clause1: object     # 校正過的分類器（被列第 1 款）
    empty: list[str]    # 訓練資料裡整欄都沒有值的特徵（例如資料還不到 90 天時的 ret90）：訓練、預測都當成 0


def matrix(rows: pd.DataFrame, empty: list[str]) -> pd.DataFrame:
    """給模型的特徵表。整欄沒有值的換成 0：scikit-learn 分箱時，整欄都是 NaN 會出錯。"""
    return rows[FEATURES].assign(**{col: 0.0 for col in empty})


def training_rows(df: pd.DataFrame, day: datetime.date) -> pd.DataFrame:
    """day 以前、已經知道答案的列（day 那天的答案是明天，還不知道；day 以前的答案最晚是 day，已經知道）。"""
    return df[(df["trade_date"] < day) & df["label_notice"].notna()]


def fit(df: pd.DataFrame, day: datetime.date) -> Models:
    """用 day 以前的資料訓練三個模型。交易日不夠（MIN_TRAIN_DAYS＋CALIBRATION_DAYS）就丟 NotEnoughHistory。"""
    os.environ.setdefault("OMP_NUM_THREADS", THREADS)
    import sklearn.calibration
    import sklearn.ensemble
    import sklearn.frozen

    known = training_rows(df, day)
    days = sorted(known["trade_date"].unique())
    if len(days) < MIN_TRAIN_DAYS + CALIBRATION_DAYS:
        raise NotEnoughHistory(f"{day} 以前只有 {len(days)} 個交易日知道答案，至少要 {MIN_TRAIN_DAYS + CALIBRATION_DAYS} 個")
    calibrate = known["trade_date"].isin(days[-CALIBRATION_DAYS:])
    train, holdout = known[~calibrate], known[calibrate]
    for label in LABELS:   # 訓練或校正的日子裡從來沒被列過（或天天被列），學不了、也校正不了
        if train[label].nunique() < 2 or holdout[label].nunique() < 2:
            raise NotEnoughHistory(f"{day} 以前訓練或校正的日子裡，{label} 只有一種答案")
    empty = [col for col in FEATURES if train[col].isna().all()]

    def one(label: str):
        model = sklearn.ensemble.HistGradientBoostingClassifier(
            max_iter=300, learning_rate=0.05, max_leaf_nodes=31, l2_regularization=1.0, random_state=0)
        model.fit(matrix(train, empty), train[label].astype(int))
        calibrated = sklearn.calibration.CalibratedClassifierCV(sklearn.frozen.FrozenEstimator(model), method="isotonic")
        return calibrated.fit(matrix(holdout, empty), holdout[label].astype(int))

    return Models(notice=one("label_notice"), counted=one("label_counted"), clause1=one("label_clause1"),
                  empty=empty)


def fit_punish_calibration(past: pd.DataFrame) -> tuple[float, float] | None:
    """聽牌股明天觸發處置的機率再校正的參數（Platt：對原本機率的 logit 做邏輯迴歸，只有兩個參數，例子少也穩）：
    (intercept, slope)，校正後＝1／(1＋e^-(intercept＋slope×logit(原本的機率)))，套用在 app_prediction_result。
    模型是對全部股票校正的；聽牌股剛連續被列好幾次，再被列的機會比一般股票高，原本的機率每一段都低了 15～20 個百分點。
    past：以前的聽牌股，p_punish_raw（原本的機率）、punish_hit（有沒有觸發）。
    例子不到 MIN_PUNISH_CASES、或只有一種結果，回傳 None（網頁照用原本的機率）。

    >>> past = pd.DataFrame({"p_punish_raw": [0.2, 0.3, 0.4] * 20, "punish_hit": [True, False, True] * 20})
    >>> import math
    >>> a, b = fit_punish_calibration(past)
    >>> round(1 / (1 + math.exp(-(a + b * math.log(0.3 / 0.7)))), 2)   # 以前 0.2～0.4 的有三分之二觸發
    0.67
    >>> fit_punish_calibration(past.head(10)) is None
    True
    """
    import numpy as np
    import sklearn.linear_model

    if len(past) < MIN_PUNISH_CASES or past["punish_hit"].nunique() < 2:
        return None
    p = past["p_punish_raw"].astype(float).clip(0.001, 0.999)   # 和 app_prediction_result 一樣夾在 0.001～0.999
    fitted = sklearn.linear_model.LogisticRegression(C=1e6).fit(np.log(p / (1 - p)).to_frame("logit"), past["punish_hit"].astype(int))
    return float(fitted.intercept_[0]), float(fitted.coef_[0][0])


def score(models: Models, rows: pd.DataFrame) -> pd.DataFrame:
    """rows 每一列的 p_notice、p_counted、p_clause1（0～MAX_PROBABILITY）。
    第 1 款 ⊂ 第 1～8 款 ⊂ 被列注意，所以 p_clause1 ≤ p_counted ≤ p_notice。"""
    x = matrix(rows, models.empty)
    p_notice = models.notice.predict_proba(x)[:, 1].clip(max=MAX_PROBABILITY)
    p_counted = models.counted.predict_proba(x)[:, 1].clip(max=p_notice)
    p_clause1 = models.clause1.predict_proba(x)[:, 1].clip(max=p_counted)
    return pd.DataFrame({"p_notice": p_notice, "p_counted": p_counted, "p_clause1": p_clause1}, index=rows.index)
