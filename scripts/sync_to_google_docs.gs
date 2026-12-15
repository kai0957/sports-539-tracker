/**
 * Google Apps Script（完全免費、免 Gmail、免 API Key）
 * 功能：定時從 GitHub Pages 抓取精簡版「當天預測資料」與「歷史對獎紀錄檔」，
 * 自動覆寫進你 Google 雲端硬碟裡的兩份固定檔名 Google 文件：
 *   1. sports-539-當日預測資料
 *   2. sports-539-歷史對獎紀錄檔
 *
 * 之後只要在 Gemini 已排程的動作使用 @Google Drive 讀取這兩份文件即可 100% 即時抓到！
 *
 * 查帳再同步（2026-12-15 起）：每次觸發先抓 today.json，用 PropertiesService
 * 記住的 last_synced_slot / last_generated_at 比對 generated_at_taipei：
 * 比上次新才覆寫兩份文件；一樣就直接結束；比上次舊絕不覆寫（GitHub 晚到、
 * raw 快取回舊版都不會把文件倒退）。抓取失敗退避重試 3 次再放棄並記 log。
 * 兩份文件開頭都寫明班次、資料產生時間、是否補送（late）與最近漏班
 * （missed_slots），Gemini 讀到舊資料時至少看得出來。
 *
 * 【KAI 手動，repo 改不了這三步】
 * 1. 把這整份新版程式碼貼到 https://script.google.com/ 原專案，取代舊版後儲存，
 *    上方選 `syncSports539Docs` 手動執行一次確認權限與 log 正常。
 * 2. 觸發條件改成每小時一次（08:00–23:00，Asia/Taipei），刪掉舊的上午 9–10、
 *    下午 7–8 兩班。重複觸發沒關係，上面的比對會擋掉同一版；Actions 晚到時
 *    下一個整點就補抄，不必等下一班。
 * 3. 確認 Gemini 已排程動作的時間排在同步之後（例如整點同步、Gemini 排
 *    半點讀），並確認它讀的仍是下面兩份固定檔名文件。
 */

const TODAY_JSON_URL = "https://raw.githubusercontent.com/kai0957/sports-539-tracker/main/docs/today.json";
const HISTORY_JSON_URL = "https://raw.githubusercontent.com/kai0957/sports-539-tracker/main/docs/history.json";

const DOC_TITLE_TODAY = "sports-539-當日預測資料";
const DOC_TITLE_HISTORY = "sports-539-歷史對獎紀錄檔";

function syncSports539Docs() {
  const todayData = fetchJson_(TODAY_JSON_URL);
  const generatedAt = todayData.generated_at_taipei || "";
  const generatedMs = Date.parse(generatedAt);
  if (!generatedAt || isNaN(generatedMs)) {
    // No usable timestamp means freshness cannot be proven; keep the docs.
    Logger.log("today.json has no usable generated_at_taipei (" + generatedAt + "); not overwriting.");
    return;
  }

  const props = PropertiesService.getScriptProperties();
  const lastGeneratedAt = props.getProperty("last_generated_at") || "";
  const lastMs = Date.parse(lastGeneratedAt);
  if (lastGeneratedAt && !isNaN(lastMs)) {
    if (generatedMs === lastMs) {
      Logger.log("Already synced " + generatedAt + " (slot " + (props.getProperty("last_synced_slot") || "-") + "); nothing to do.");
      return;
    }
    if (generatedMs < lastMs) {
      Logger.log("today.json (" + generatedAt + ") is older than last synced (" + lastGeneratedAt + "); never overwrite with older data.");
      return;
    }
  }

  const historyData = fetchJson_(HISTORY_JSON_URL);
  writeToDocByTitle_(DOC_TITLE_TODAY, formatTodayText_(todayData));
  writeToDocByTitle_(DOC_TITLE_HISTORY, formatHistoryText_(historyData, todayData));

  // Record only after both documents were written, so a half-finished sync
  // is retried on the next trigger instead of being marked done.
  props.setProperties({
    last_synced_slot: todayData.slot_id || "",
    last_generated_at: generatedAt
  });
  Logger.log("Synced slot " + (todayData.slot_id || "-") + " generated " + generatedAt + (todayData.late ? " (late)" : "") + ".");
}

function fetchJson_(url) {
  let lastError = null;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const resp = UrlFetchApp.fetch(url + "?t=" + Date.now(), { muteHttpExceptions: true });
      if (resp.getResponseCode() === 200) {
        return JSON.parse(resp.getContentText("UTF-8"));
      }
      lastError = new Error("Failed to fetch " + url + " (HTTP " + resp.getResponseCode() + ")");
    } catch (err) {
      lastError = err;
    }
    Logger.log("Fetch attempt " + (attempt + 1) + "/3 failed for " + url + ": " + lastError);
    if (attempt < 2) Utilities.sleep(1000 * Math.pow(2, attempt));
  }
  throw lastError;
}

function slotHeaderLines_(todayData) {
  const missed = (todayData && todayData.missed_slots) || [];
  return [
    "班次：" + ((todayData && todayData.slot_id) || "尚無紀錄") +
      "｜送達時間（Asia/Taipei）：" + ((todayData && todayData.delivered_at_taipei) || "-") +
      "｜補送（late）：" + (todayData && todayData.late ? "是" : "否"),
    "最近漏班（missed_slots）：" + (missed.length ? missed.join(", ") : "無")
  ];
}

function carriedOverLine_(d) {
  if (!d || !d.carried_over) return null;
  return "注意：本次抓取失敗，以下為上一版預測（carried_over，來源目標日期 " +
    (d.carried_over_source_target_date || "-") + "，原資料時間 " +
    (d.carried_over_from_updated_at_taipei || "-") + "），不是本日新預測。";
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
  slotHeaderLines_(payload).forEach(function (line) { lines.push(line); });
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
    const carried539 = carriedOverLine_(d);
    if (carried539) lines.push(carried539);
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
    const carried = carriedOverLine_(d);
    if (carried) lines.push(carried);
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

function formatHistoryText_(payload, todayData) {
  const lines = [];
  lines.push("【sports-539-tracker 歷史開獎與賽果對獎紀錄檔】");
  lines.push("產生時間（Asia/Taipei）：" + (payload.generated_at_taipei || "-"));
  slotHeaderLines_(todayData).forEach(function (line) { lines.push(line); });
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
