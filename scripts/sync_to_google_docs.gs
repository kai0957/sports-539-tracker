/**
 * Google Apps Script（完全免費、免 Gmail、免 API Key）
 * 功能：定時從 GitHub Pages 抓取精簡版「當天預測資料」與「歷史對獎紀錄檔」，
 * 自動覆寫進你 Google 雲端硬碟裡的兩份固定檔名 Google 文件：
 *   1. sports-539-當日預測資料
 *   2. sports-539-歷史對獎紀錄檔
 *
 * 之後只要在 Gemini 已排程的動作使用 @Google Drive 讀取這兩份文件即可 100% 即時抓到！
 *
 * 設定方式（只需做一次，約 1 分鐘）：
 * 1. 前往 https://script.google.com/ → 點「新專案」
 * 2. 把這整份程式碼貼上去 → 按儲存
 * 3. 上方選擇函式 `syncSports539Docs` → 點「執行」並同意 Google 雲端硬碟存取權限
 * 4. 左側選單點「觸發條件（鬧鐘圖示）」→ 新增 2 個時間驅動觸發條件（選 `syncSports539Docs`）：
 *    - 每天 上午 9 點～10 點
 *    - 每天 下午 7 點～8 點
 */

const TODAY_JSON_URL = "https://raw.githubusercontent.com/kai0957/sports-539-tracker/main/docs/today.json";
const HISTORY_JSON_URL = "https://raw.githubusercontent.com/kai0957/sports-539-tracker/main/docs/history.json";

const DOC_TITLE_TODAY = "sports-539-當日預測資料";
const DOC_TITLE_HISTORY = "sports-539-歷史對獎紀錄檔";

function syncSports539Docs() {
  const todayData = fetchJson_(TODAY_JSON_URL);
  const historyData = fetchJson_(HISTORY_JSON_URL);

  writeToDocByTitle_(DOC_TITLE_TODAY, formatTodayText_(todayData));
  writeToDocByTitle_(DOC_TITLE_HISTORY, formatHistoryText_(historyData));
  Logger.log("Synced both Google Docs successfully.");
}

function fetchJson_(url) {
  const resp = UrlFetchApp.fetch(url + "?t=" + Date.now(), { muteHttpExceptions: true });
  if (resp.getResponseCode() !== 200) {
    throw new Error("Failed to fetch " + url + " (HTTP " + resp.getResponseCode() + ")");
  }
  return JSON.parse(resp.getContentText("UTF-8"));
}

function writeToDocByTitle_(title, textContent) {
  const files = DriveApp.getFilesByName(title);
  let doc;
  if (files.hasNext()) {
    doc = DocumentApp.openById(files.next().getId());
  } else {
    doc = DocumentApp.create(title);
  }
  const body = doc.getBody();
  body.clear();
  body.setText(textContent);
  doc.saveAndClose();
}

function pct_(v) {
  return typeof v === "number" ? (v * 100).toFixed(1) + "%" : "-";
}

function signedPct_(v) {
  if (typeof v !== "number") return "-";
  const s = (v * 100).toFixed(1) + "%";
  return v >= 0 ? "+" + s : s;
}

function balls_(arr) {
  if (!arr || !arr.length) return "-";
  return arr.map(function (n) { return ("0" + n).slice(-2); }).join(" ");
}

function formatTodayText_(payload) {
  const lines = [];
  lines.push("【sports-539-tracker 當天預測資料】");
  lines.push("產生時間（Asia/Taipei）：" + (payload.generated_at_taipei || "-"));
  lines.push("規則：資料不足或缺少關鍵欄位一律強制 1 顆星（建議跳過），比分僅供參考。");
  lines.push("");

  const t = payload.targets || {};

  if (t["539"]) {
    const d = t["539"];
    lines.push("=== 一、今彩 539 ===");
    lines.push("目標日期：" + d.target_date + "｜更新：" + d.updated_at_taipei);
    lines.push("狀態：" + d.data_status + "｜信心星度：" + d.confidence_stars + "/5 (" + d.stars_label + ")");
    lines.push("建議：" + d.recommendation + "｜缺漏欄位：" + ((d.missing_fields || []).join(", ") || "無"));
    lines.push("說明：" + d.confidence_reason);
    (d.predictions || []).forEach(function (p) {
      const fm = p.filter_metrics || {};
      lines.push(
        "  注 #" + p.ticket_index + "：[" + balls_(p.numbers) + "] " +
        "(奇偶 " + (fm.odd_even || "-") + " / 大小 " + (fm.big_small || "-") + " / 和值 " + (fm.sum || "-") + ") " +
        p.confidence_stars + "星 " + p.stars_label
      );
    });
    lines.push("");
  }

  ["mlb", "nba", "nhl"].forEach(function (name) {
    const d = t[name];
    if (!d) return;
    lines.push("=== " + name.toUpperCase() + "（美東賽程日：" + d.target_date + "）===");
    lines.push("更新：" + d.updated_at_taipei);
    lines.push("狀態：" + d.data_status + "｜信心星度：" + d.confidence_stars + "/5 (" + d.stars_label + ")");
    lines.push("建議：" + d.recommendation + "｜缺漏欄位：" + ((d.missing_fields || []).join(", ") || "無"));
    lines.push("說明：" + d.confidence_reason);
    const preds = d.predictions || [];
    if (!preds.length) {
      lines.push("  （當日無賽事）");
    } else {
      preds.forEach(function (p) {
        const winner = p.predicted_team || "建議跳過";
        lines.push(
          "  - " + p.away_team + " @ " + p.home_team +
          "｜預測：" + winner + "（勝率 " + pct_(p.predicted_win_probability) + " / 市場邊際 " + signedPct_(p.model_edge) + "）" +
          "｜" + p.data_status + "｜" + p.confidence_stars + "星 " + p.stars_label +
          "｜缺漏：" + ((p.missing_fields || []).join(", ") || "無")
        );
      });
    }
    lines.push("");
  });

  return lines.join("\n");
}

function formatHistoryText_(payload) {
  const lines = [];
  lines.push("【sports-539-tracker 歷史開獎與賽果對獎紀錄檔】");
  lines.push("產生時間（Asia/Taipei）：" + (payload.generated_at_taipei || "-"));
  lines.push("");

  const t = payload.targets || {};

  if (t["539"]) {
    const d = t["539"];
    const ls = d.live_reconciliation_summary || {};
    const bt = d.walk_forward_backtest_summary || {};
    lines.push("=== 一、今彩 539 對獎紀錄 ===");
    lines.push("實際發出預測已對獎：" + (ls.total_settled_draws || 0) + " 期（待開獎：" + (ls.pending_draws || 0) + " 期）");
    lines.push("無前視歷史回測（" + (bt.evaluated_draws || 0) + " 期）：單注 >=2碼 " + pct_(bt.ge_2_rate) + " / 5注最佳 >=2碼 " + pct_(bt.best_of_wheeled_ge_2_rate));

    const settled = d.settled_predictions || [];
    if (settled.length) {
      lines.push("【實際預測開獎對獎】");
      settled.slice(0, 5).forEach(function (e) {
        lines.push("  第 " + e.actual_period + " 期（" + e.actual_draw_date + "）開獎 [" + balls_(e.actual_numbers) + "]｜最佳：" + e.best_prize_tier);
        (e.ticket_checks || []).forEach(function (c) {
          lines.push("    注 #" + c.ticket_index + " [" + balls_(c.numbers) + "] → 對中 [" + balls_(c.matched_numbers) + "] (" + c.hit_count + "碼 / " + c.prize_tier + ")");
        });
      });
    }

    const recentBt = d.recent_backtest_checks || [];
    if (recentBt.length) {
      lines.push("【近 5 期無前視回測對照】");
      recentBt.forEach(function (c) {
        const t1 = (c.ticket_checks || [{}])[0];
        lines.push(
          "  第 " + c.actual_period + " 期（" + c.actual_draw_date + "）開獎 [" + balls_(c.actual_numbers) + "]｜" +
          "Top-1 [" + balls_(t1.numbers) + "] 對中 [" + balls_(t1.matched_numbers) + "]｜5注最佳：" + c.best_prize_tier
        );
      });
    }
    lines.push("");
  }

  ["mlb", "nba", "nhl"].forEach(function (name) {
    const d = t[name];
    if (!d) return;
    const ev = d.evaluation_summary || {};
    const tallies = d.tallies || {};
    lines.push("=== " + name.toUpperCase() + " 已結算賽果對獎 ===");
    lines.push("累計勝負準確率：" + pct_(ev.winner_accuracy) + "（" + (ev.correct_picks || 0) + "/" + (ev.total_evaluated || 0) + "，Brier=" + (ev.brier_score || "-") + "）");
    const games = d.settled_games || [];
    if (!games.length) {
      lines.push("  （尚無已終場結算場次）");
    } else {
      games.slice(0, 15).forEach(function (g) {
        const score = (g.actual_away_score != null && g.actual_home_score != null)
          ? ("客 " + g.actual_away_score + " : 主 " + g.actual_home_score)
          : "-";
        lines.push(
          "  - " + g.game_date + " " + g.away_team + " @ " + g.home_team +
          "｜預測：" + (g.predicted_team || "跳過") +
          "｜實際勝方：" + g.actual_winner_team + "（" + score + "）" +
          "｜" + g.confidence_stars + "星｜" + g.result_label
        );
      });
    }
    lines.push(tallies.daily_text || "當日對錯：尚無已結算場次");
    lines.push(tallies.cumulative_text || "累計對錯：對 0 場／錯 0 場");
    lines.push("");
  });

  return lines.join("\n");
}
