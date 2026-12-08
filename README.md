# sports-539-tracker

純數據基準線與信心度星等追蹤器，整合 `539`、`MLB`、`NBA`、`NHL` 四個獨立模組、統一 CLI 介面、獨立 JSON 紀錄檔與 GitHub Actions 每日排程。

## 核心特性

- **按需隔離執行**：透過 `run_target.py --target <539|mlb|nba|nhl|all>` 只執行指定項目，各自獨立存檔於 `data/539.json`、`data/mlb.json`、`data/nba.json`、`data/nhl.json`。
- **強制星度降級規則**：每筆結果皆含 `data_status`（`ok` / `partial` / `insufficient_data`）、`confidence_stars`（`1`～`5`）、`stars_label`（`★☆☆☆☆`～`★★★★★`）、`confidence_reason`、`missing_fields`。缺關鍵欄位或資料不足時強制降級為 `1` 顆星並標註「資料不足，建議跳過」。
- **539 五維統計＋常態過濾＋縮水選號**：自動抓足台彩 100+ 期歷史開獎，整合近 20/50/100 期冷熱頻率、當前與最大遺漏、奇偶比 `3:2`/`2:3`、大小比 `3:2`/`2:3`、和值 `75~125` 與無前視偏差對中回測。
- **MLB / NBA / NHL 勝負為主 KPI**：比分僅置於 `expected_score_ref` 參考欄位，不塞重型 ML 訓練至每日排程，並自動抓取各聯盟官方免費公開資料與前日賽果結算。

## 使用方式

```bash
# 單獨執行任一目標並輸出 JSON
python run_target.py --target 539 --json
python run_target.py --target mlb --json
python run_target.py --target nba --json
python run_target.py --target nhl --json

# 一次執行全部四個項目
python run_target.py --target all --json

# 執行單元測試
python -m unittest discover -s tests -v
```

## GitHub Actions 排程與盤口 API 設定

- Workflow：`.github/workflows/daily_target_eval.yml`
  - 每日 `01:00 UTC`（`09:00 Asia/Taipei`）與 `11:30 UTC`（`19:30 Asia/Taipei`）自動執行並安全 commit 變更後的 `data/*.json`。
  - 支援手動 `workflow_dispatch` 選擇 `all` / `539` / `mlb` / `nba` / `nhl`。
- 選填盤口賠率（The Odds API）：在 Repository **Settings → Secrets and variables → Actions** 新增 `ODDS_API_KEY`，即可自動補齊 MLB／NBA／NHL 獨贏去水公平勝率與邊際值。

## Raw JSON 連結（供外部排程讀取）

- `https://raw.githubusercontent.com/kai0957/sports-539-tracker/main/data/539.json`
- `https://raw.githubusercontent.com/kai0957/sports-539-tracker/main/data/mlb.json`
- `https://raw.githubusercontent.com/kai0957/sports-539-tracker/main/data/nba.json`
- `https://raw.githubusercontent.com/kai0957/sports-539-tracker/main/data/nhl.json`
