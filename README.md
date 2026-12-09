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
## 最新評估與對獎總覽（自動更新：2026-12-09T12:14:11+08:00）

| 項目 | 目標日期 | 狀態 (`data_status`) | 信心星度 | 場次／注數 | 缺漏欄位 | 建議 |
|------|----------|----------------------|----------|------------|----------|------|
| **539** | `2026-12-09` | `ok` | 3 (★★★☆☆) | 5 | - | 基準訊號中等，可參考 |
| **MLB** | `2026-12-08` | `insufficient_data` | 1 (★☆☆☆☆) | 0 | schedule_games, starting_pitchers, lineup_offense, home_away_records, bullpen, market_odds | 建議跳過 |
| **NBA** | `2026-12-08` | `partial` | 1 (★☆☆☆☆) | 2 | market_odds | 建議跳過或極度保守參考 |
| **NHL** | `2026-12-08` | `partial` | 1 (★☆☆☆☆) | 10 | starting_goalies, market_odds | 建議跳過或極度保守參考 |

### 今彩 539（更新：2026-12-09T12:13:36+08:00）
- 狀態：`ok`｜星度：3/5（★★★☆☆）
- 理由：欄位完整（基準強度 0.58）；有效歷史開獎 111 期（最新期別：115000296）；今彩539屬獨立隨機開獎，純統計基準最高上限為 3 顆星
- 歷史樣本：共 111 期（近20=20 / 近50=50 / 近100=100）
- 無前視歷史回測（57 期）：單注 `>=2` 碼 10.5%、`>=3` 碼 0.0%；5 注縮水組最佳 `>=2` 碼 33.3%

#### 當期 5 注縮水選號
| 注次 | 選號 | 奇偶比 | 大小比 | 和值 | 星度 |
|------|------|--------|--------|------|------|
| #1 | `02 07 28 32 39` | 2:3 | 3:2 | 108 | 3 (★★★☆☆) |
| #2 | `03 07 20 34 35` | 3:2 | 3:2 | 99 | 2 (★★☆☆☆) |
| #3 | `02 03 25 32 34` | 2:3 | 3:2 | 96 | 2 (★★☆☆☆) |
| #4 | `03 07 32 34 39` | 3:2 | 3:2 | 115 | 2 (★★☆☆☆) |
| #5 | `03 07 20 28 32` | 2:3 | 3:2 | 90 | 2 (★★☆☆☆) |

#### 539 實際預測開獎對獎表
- 目前有 1 期已發出之預測等待台彩下一期開獎後自動對獎（已鎖定於 `prediction_history`，開獎後下次排程即自動結算）。

#### 近 5 期無前視回測逐期對獎對照
| 開獎期別 | 開獎日期 | 實際開獎號碼 | Top-1 推薦 | 對中號碼 | 5 注最佳成績 |
|----------|----------|--------------|------------|----------|--------------|
| `115000296` | 2026-12-08 | `05 14 21 23 30` | `02 07 28 32 39` | `-` | 未中獎（中 1 碼） |
| `115000295` | 2026-12-07 | `09 19 31 33 38` | `07 17 28 32 39` | `-` | 未中獎（中 0 碼） |
| `115000294` | 2026-12-05 | `01 17 18 22 39` | `02 07 30 32 39` | `39` | 肆獎 (2碼)（中 2 碼） |
| `115000293` | 2026-12-04 | `08 09 26 32 38` | `02 07 30 32 39` | `32` | 未中獎（中 1 碼） |
| `115000292` | 2026-12-03 | `20 22 27 33 39` | `02 18 25 32 39` | `39` | 肆獎 (2碼)（中 2 碼） |

### MLB（美東賽程日：2026-12-08｜更新：2026-12-09T12:13:38+08:00）
- 狀態：`insufficient_data`｜星度：1/5（★☆☆☆☆）
- 理由：資料不足，建議跳過（強制降級為 1 顆星）；2026-12-08 無可評估之 MLB 賽事資料（休賽季、無賽程或資料抓取失敗）；來源訊息：當日 MLB 無排定賽事（可能為休賽季或無賽程）；缺少關鍵欄位：schedule_games, starting_pitchers, lineup_offense, home_away_records；其他缺漏欄位：bullpen, market_odds

#### 近期已結算賽果逐場對獎表
- 目前尚無已終場結算之追蹤賽事（待已記錄場次打完後自動回填比對）。

### NBA（美東賽程日：2026-12-08｜更新：2026-12-09T12:13:41+08:00）
- 狀態：`partial`｜星度：1/5（★☆☆☆☆）
- 理由：資料不完整（上限壓低至 3 顆星）；缺漏欄位：market_odds；共 2 場（完整 0 場、部分缺漏 2 場、資料不足 0 場）
- 歷史勝負準確率（主 KPI）：**100.0%**（1/1，Brier=0.1532）

#### 當日賽事預測
| 對戰（客 @ 主） | 預測勝方 | 勝率 | 市場邊際 | 參考比分（非主 KPI） | 狀態 | 星度 | 缺漏 |
|----------------|----------|------|----------|----------------------|------|------|------|
| Boston Celtics @ Atlanta Hawks | Boston Celtics | 60.9% | - | 主 105.1 : 客 110.0 | `partial` | 2 (★★☆☆☆) | market_odds |
| San Antonio Spurs @ Memphis Grizzlies | San Antonio Spurs | 50.4% | - | 主 108.3 : 客 107.4 | `partial` | 1 (★☆☆☆☆) | market_odds |

#### 近期已結算賽果逐場對獎表
| 賽程日 | 對戰（客 @ 主） | 當時預測 | 實際勝方 | 終場比分 | 原評星度 | 對獎結果 |
|--------|----------------|----------|----------|----------|----------|----------|
| `2026-12-08` | Boston Celtics @ Atlanta Hawks | Boston Celtics | **Boston Celtics** | 客 111 : 主 97 | 2 (★★☆☆☆) | ✅ 命中 |

### NHL（美東賽程日：2026-12-08｜更新：2026-12-09T12:13:59+08:00）
- 狀態：`partial`｜星度：1/5（★☆☆☆☆）
- 理由：資料不完整（上限壓低至 2 顆星）；缺漏欄位：starting_goalies, market_odds；共 10 場（完整 0 場、部分缺漏 8 場、資料不足 2 場）
- 歷史勝負準確率（主 KPI）：**75.0%**（6/8，Brier=0.1757）

#### 當日賽事預測
| 對戰（客 @ 主） | 預測勝方 | 勝率 | 市場邊際 | 參考比分（非主 KPI） | 狀態 | 星度 | 缺漏 |
|----------------|----------|------|----------|----------------------|------|------|------|
| Golden Knights @ Canadiens | Golden Knights | 55.4% | - | 主 2.9 : 客 3.09 | `partial` | 1 (★☆☆☆☆) | market_odds |
| Ducks @ Senators | Senators | 84.1% | - | 主 3.88 : 客 2.87 | `partial` | 3 (★★★☆☆) | market_odds |
| Bruins @ Panthers | Panthers | 57.9% | - | 主 3.27 : 客 3.0 | `partial` | 2 (★★☆☆☆) | market_odds |
| Rangers @ Hurricanes | Hurricanes | 78.8% | - | 主 3.7 : 客 2.14 | `partial` | 3 (★★★☆☆) | market_odds |
| Flyers @ Jets | Jets | 68.3% | - | 主 3.41 : 客 2.71 | `partial` | 3 (★★★☆☆) | market_odds |
| Blackhawks @ Penguins | Penguins | 57.8% | - | 主 3.64 : 客 2.97 | `partial` | 2 (★★☆☆☆) | market_odds |
| Avalanche @ Blues | 建議跳過 | 50.8% | - | 主 3.11 : 客 3.31 | `insufficient_data` | 1 (★☆☆☆☆) | starting_goalies, market_odds |
| Predators @ Flames | Predators | 58.4% | - | 主 2.85 : 客 3.33 | `partial` | 2 (★★☆☆☆) | market_odds |
| Oilers @ Wild | Wild | 58.2% | - | 主 3.26 : 客 2.9 | `partial` | 2 (★★☆☆☆) | market_odds |
| Kraken @ Sharks | 建議跳過 | 54.0% | - | 主 3.34 : 客 3.51 | `insufficient_data` | 1 (★☆☆☆☆) | starting_goalies, market_odds |

#### 近期已結算賽果逐場對獎表
| 賽程日 | 對戰（客 @ 主） | 當時預測 | 實際勝方 | 終場比分 | 原評星度 | 對獎結果 |
|--------|----------------|----------|----------|----------|----------|----------|
| `2026-12-08` | Oilers @ Wild | Wild | **Oilers** | 客 5 : 主 1 | 2 (★★☆☆☆) | ❌ 未中 |
| `2026-12-08` | Predators @ Flames | Predators | **Flames** | 客 5 : 主 6 | 2 (★★☆☆☆) | ❌ 未中 |
| `2026-12-08` | Flyers @ Jets | Jets | **Jets** | 客 3 : 主 4 | 3 (★★★☆☆) | ✅ 命中 |
| `2026-12-08` | Avalanche @ Blues | 跳過 | **Blues** | 客 2 : 主 5 | 1 (★☆☆☆☆) | ⏭️ 跳過（1星未推） |
| `2026-12-08` | Rangers @ Hurricanes | Hurricanes | **Hurricanes** | 客 0 : 主 6 | 3 (★★★☆☆) | ✅ 命中 |
| `2026-12-08` | Blackhawks @ Penguins | Penguins | **Penguins** | 客 3 : 主 5 | 2 (★★☆☆☆) | ✅ 命中 |
| `2026-12-08` | Bruins @ Panthers | Panthers | **Panthers** | 客 3 : 主 7 | 2 (★★☆☆☆) | ✅ 命中 |
| `2026-12-08` | Ducks @ Senators | Senators | **Senators** | 客 1 : 主 6 | 3 (★★★☆☆) | ✅ 命中 |
| `2026-12-08` | Golden Knights @ Canadiens | Golden Knights | **Golden Knights** | 客 5 : 主 3 | 1 (★☆☆☆☆) | ✅ 命中 |
<!-- DAILY_SUMMARY_END -->
