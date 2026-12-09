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

<!-- DAILY_SUMMARY_START -->
## 最新評估總覽（自動更新：2026-12-09T11:59:56+08:00）

| 項目 | 目標日期 | 狀態 (`data_status`) | 信心星度 | 場次／注數 | 缺漏欄位 | 建議 |
|------|----------|----------------------|----------|------------|----------|------|
| **539** | `2026-12-09` | `ok` | 3 (★★★☆☆) | 5 | - | 基準訊號中等，可參考 |
| **MLB** | `2026-12-09` | `insufficient_data` | 1 (★☆☆☆☆) | 0 | schedule_games, starting_pitchers, lineup_offense, home_away_records, bullpen, market_odds | 建議跳過 |
| **NBA** | `2026-12-09` | `insufficient_data` | 1 (★☆☆☆☆) | 0 | schedule_games, off_def_pace_ratings, rest_and_b2b, injury_status, home_away_records, market_odds | 建議跳過 |
| **NHL** | `2026-12-09` | `insufficient_data` | 1 (★☆☆☆☆) | 3 | starting_goalies | 建議跳過 |

### 今彩 539（更新：2026-12-09T06:31:46+08:00）
- 狀態：`ok`｜星度：3/5（★★★☆☆）
- 理由：欄位完整（基準強度 0.57）；有效歷史開獎 110 期（最新期別：115000295）；今彩539屬獨立隨機開獎，純統計基準最高上限為 3 顆星
- 歷史樣本：共 110 期（近20=20 / 近50=50 / 近100=100）
- 無前視回測（57 期）：單注 `>=2` 碼 10.5%、`>=3` 碼 0.0%；5 注縮水組最佳 `>=2` 碼 33.3%

| 注次 | 選號 | 奇偶比 | 大小比 | 和值 | 星度 |
|------|------|--------|--------|------|------|
| #1 | `02 07 28 32 39` | 2:3 | 3:2 | 108 | 3 (★★★☆☆) |
| #2 | `03 07 20 30 34` | 2:3 | 3:2 | 94 | 2 (★★☆☆☆) |
| #3 | `02 03 20 25 32` | 2:3 | 3:2 | 82 | 2 (★★☆☆☆) |
| #4 | `03 07 20 32 39` | 3:2 | 3:2 | 101 | 2 (★★☆☆☆) |
| #5 | `03 07 28 30 32` | 2:3 | 3:2 | 100 | 2 (★★☆☆☆) |

### MLB（美東賽程日：2026-12-09｜更新：2026-12-09T06:31:46+08:00）
- 狀態：`insufficient_data`｜星度：1/5（★☆☆☆☆）
- 理由：資料不足，建議跳過（強制降級為 1 顆星）；2026-12-09 無可評估之 MLB 賽事資料（休賽季、無賽程或資料抓取失敗）；來源訊息：當日 MLB 無排定賽事（可能為休賽季或無賽程）；缺少關鍵欄位：schedule_games, starting_pitchers, lineup_offense, home_away_records；其他缺漏欄位：bullpen, market_odds

### NBA（美東賽程日：2026-12-09｜更新：2026-12-09T06:31:46+08:00）
- 狀態：`insufficient_data`｜星度：1/5（★☆☆☆☆）
- 理由：資料不足，建議跳過（強制降級為 1 顆星）；2026-12-09 無可評估之 NBA 賽事資料（休賽季、無賽程或資料抓取失敗）；來源訊息：當日 NBA 無排定賽事；缺少關鍵欄位：schedule_games, off_def_pace_ratings, rest_and_b2b, injury_status；其他缺漏欄位：home_away_records, market_odds

### NHL（美東賽程日：2026-12-09｜更新：2026-12-09T06:31:49+08:00）
- 狀態：`insufficient_data`｜星度：1/5（★☆☆☆☆）
- 理由：資料不足，建議跳過（強制降級為 1 顆星）；當日 3 場賽事均缺少關鍵特徵欄位；缺少關鍵欄位：starting_goalies

| 對戰（客 @ 主） | 預測勝方 | 勝率 | 市場邊際 | 參考比分（非主 KPI） | 狀態 | 星度 | 缺漏 |
|----------------|----------|------|----------|----------------------|------|------|------|
| Red Wings @ Devils | 建議跳過 | 70.1% | +3.9% | 主 3.76 : 客 2.47 | `insufficient_data` | 1 (★☆☆☆☆) | starting_goalies |
| Maple Leafs @ Stars | 建議跳過 | 62.8% | -0.6% | 主 3.41 : 客 2.55 | `insufficient_data` | 1 (★☆☆☆☆) | starting_goalies |
| Sharks @ Kings | 建議跳過 | 65.6% | +1.3% | 主 3.61 : 客 2.85 | `insufficient_data` | 1 (★☆☆☆☆) | starting_goalies |
<!-- DAILY_SUMMARY_END -->
