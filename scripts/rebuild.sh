#!/usr/bin/env bash
# 從 raw 重算一段期間（改了規則或 transform 之後）：先跑測試，過了才跑 transform、analyze；不打 API，不碰 ai_* 表。
#   scripts/rebuild.sh 20260701             # 從 07/01 到今天
#   scripts/rebuild.sh 20260701 20261130    # 指定期間
# 輸出都寫進 data/rebuild.log。
set -euo pipefail
cd "$(dirname "$0")/.."

START="${1:?要給開始日期 YYYYMMDD}"
END="${2:-$(TZ=Asia/Taipei date +%Y%m%d)}"
LOG=data/rebuild.log
mkdir -p data
echo "===== $(date '+%F %T') rebuild $START $END" >> "$LOG"

if ! uv run pytest -q >> "$LOG" 2>&1; then
    echo "tests failed, nothing rebuilt" | tee -a "$LOG"
    exit 1
fi
for step in transform_twse transform_mops transform_stock_news analyze; do
    if ! uv run python -m pipeline.steps "$step" --start "$START" --end "$END" >> "$LOG" 2>&1; then
        echo "$step failed, later steps skipped" | tee -a "$LOG"
        exit 1
    fi
done
echo "done" | tee -a "$LOG"
