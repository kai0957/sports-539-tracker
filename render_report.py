#!/usr/bin/env python3
"""Render two focused public files (today predictions + reconciliation history) plus overview page.

Outputs generated under `docs/` (for GitHub Pages & Gemini / Google Docs sync):
- `docs/today.json` & `docs/today.html`: Compact today-only predictions with Taiwan Sports Lottery Chinese team names.
- `docs/history.json` & `docs/history.html`: Actual draw & settled game reconciliation log + daily/cumulative right/wrong tallies.
- `docs/index.html`: Combined dashboard linking to both files.
- `docs/robots.txt`, `docs/sitemap.xml`, `docs/.nojekyll`
- Updates the auto-summary block in `README.md`.

This script NEVER fetches external APIs and NEVER modifies `data/*.json`.
"""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from targets.common import TAIPEI_TZ, load_json_file, now_taipei_iso, today_taipei_str
from targets.odds_utils import small_sample_note, wilson_interval_text, wilson_score_interval
from targets.team_names_zh import translate_team_name

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DOCS_DIR = ROOT / "docs"
README_PATH = ROOT / "README.md"

PAGES_BASE_URL = "https://kai0957.github.io/sports-539-tracker"
START_MARKER = "<!-- DAILY_SUMMARY_START -->"
END_MARKER = "<!-- DAILY_SUMMARY_END -->"
TARGETS = ("539", "mlb", "nba", "nhl")

# Run ledger written by the scheduling layer; render only reads it, and a
# missing file is a normal state (before the first ledgered run).
RUN_LEDGER_PATH = DATA_DIR / "run_ledger.json"
_LEDGER_UNSET = object()
RECENT_SLOT_DAYS = 7


def load_run_ledger(path: Path = RUN_LEDGER_PATH) -> dict[str, Any] | None:
    return load_json_file(path)


def _resolve_ledger(ledger: Any) -> dict[str, Any] | None:
    return load_run_ledger() if ledger is _LEDGER_UNSET else ledger


def _render_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(TAIPEI_TZ)
    return now.replace(tzinfo=TAIPEI_TZ) if now.tzinfo is None else now.astimezone(TAIPEI_TZ)


def _parse_ledger_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _render_now(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Naive ledger timestamps are Taipei, matching the slot definitions.
    return _render_now(parsed)


def _ledger_slots(ledger: dict[str, Any] | None) -> list[dict[str, Any]]:
    slots = (ledger or {}).get("slots")
    if isinstance(slots, dict):
        items = [
            {**slot, "slot_id": slot.get("slot_id") or slot_id}
            for slot_id, slot in slots.items()
            if isinstance(slot, dict)
        ]
    elif isinstance(slots, list):
        items = [slot for slot in slots if isinstance(slot, dict)]
    else:
        return []
    floor = datetime.min.replace(tzinfo=TAIPEI_TZ)
    return sorted(
        items,
        key=lambda slot: (_slot_due_at(slot) or floor, str(slot.get("slot_id") or "")),
    )


def _slot_due_at(slot: dict[str, Any]) -> datetime | None:
    due = _parse_ledger_datetime(slot.get("due_at"))
    if due is not None:
        return due
    return _parse_ledger_datetime(str(slot.get("slot_id") or "")[:10])


def _slot_display_status(slot: dict[str, Any]) -> str:
    status = str(slot.get("status") or "-")
    return "late" if slot.get("late") or status == "late" else status


def recent_ledger_slots(
    ledger: dict[str, Any] | None, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Ledger slots due in the last 7 days, oldest first.

    Slots due slightly ahead of ``now`` are kept: an early checkpoint can
    deliver a slot before its nominal due time, and it should still show.
    """
    current = _render_now(now)
    start = current - timedelta(days=RECENT_SLOT_DAYS)
    end = current + timedelta(days=2)
    return [
        slot
        for slot in _ledger_slots(ledger)
        if (due := _slot_due_at(slot)) is not None and start <= due <= end
    ]


def ledger_delivery_summary(
    ledger: dict[str, Any] | None, now: datetime | None = None
) -> dict[str, Any]:
    """Slot fields for today.json: which slot this data is, and recent gaps.

    ``slot_id`` is the most recently delivered slot, not simply the newest
    ledger entry, so a later missed slot never relabels older data as new.
    """
    delivered = [
        slot
        for slot in _ledger_slots(ledger)
        if slot.get("delivered_at") or str(slot.get("status")) in ("delivered", "late")
    ]
    latest = (
        max(
            delivered,
            key=lambda slot: _parse_ledger_datetime(slot.get("delivered_at"))
            or _slot_due_at(slot)
            or datetime.min.replace(tzinfo=TAIPEI_TZ),
        )
        if delivered
        else None
    )
    delivered_at = _parse_ledger_datetime((latest or {}).get("delivered_at"))
    return {
        "slot_id": (latest or {}).get("slot_id"),
        "delivered_at_taipei": (
            delivered_at.replace(microsecond=0).isoformat() if delivered_at else None
        ),
        "late": bool(latest and (latest.get("late") or latest.get("status") == "late")),
        "missed_slots": [
            str(slot.get("slot_id"))
            for slot in recent_ledger_slots(ledger, now)
            if slot.get("status") == "missed" and slot.get("slot_id")
        ],
    }


def _carried_over_note(ds: dict[str, Any]) -> str:
    if not ds.get("carried_over"):
        return ""
    return (
        "本次抓取失敗，以下為上一版預測（carried_over，"
        f"來源目標日期 {ds.get('carried_over_source_target_date')}，"
        f"原資料時間 {ds.get('carried_over_from_updated_at_taipei')}），不是本日新預測。"
    )


def _carried_over_fields(ds: dict[str, Any]) -> dict[str, Any]:
    return {
        "carried_over": bool(ds.get("carried_over")),
        "carried_over_source_target_date": ds.get("carried_over_source_target_date"),
        "carried_over_from_updated_at_taipei": ds.get("carried_over_from_updated_at_taipei"),
        "carried_over_reason": ds.get("carried_over_reason"),
    }


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val))


def _fmt_pct(val: Any) -> str:
    if isinstance(val, (int, float)):
        return f"{val * 100:.1f}%"
    return "-"


def _fmt_signed_pct(val: Any) -> str:
    if isinstance(val, (int, float)):
        return f"{val * 100:+.1f}%"
    return "-"


def _fmt_balls(nums: list[int] | None) -> str:
    if not nums:
        return "-"
    return " ".join(f"{int(n):02d}" for n in nums)


def _fmt_final_score(rec: dict[str, Any]) -> str:
    hs = rec.get("actual_home_score")
    as_ = rec.get("actual_away_score")
    if hs is not None and as_ is not None:
        return f"客 {as_} : 主 {hs}"
    return "-"


def _fmt_outcome_badge(rec: dict[str, Any]) -> str:
    if rec.get("is_correct") is True:
        return "✅ 命中"
    if rec.get("is_correct") is False:
        return "❌ 未中"
    return "⏭️ 跳過（1星未推）"


def _zh(league: str, team_name: str | None) -> str | None:
    return translate_team_name(league, team_name)


def _all_settled_sport_records(ds: dict[str, Any]) -> list[dict[str, Any]]:
    history = ds.get("history") or []
    return [
        h for h in history if isinstance(h, dict) and h.get("actual_winner") in ("home", "away")
    ]


def _settled_sport_records(ds: dict[str, Any], limit: int = 30) -> list[dict[str, Any]]:
    settled = _all_settled_sport_records(ds)
    return list(reversed(settled[-limit:]))


def compute_sport_tallies(ds: dict[str, Any]) -> dict[str, Any]:
    """Compute latest settled day right/wrong tally and cumulative right/wrong tally."""
    settled = _all_settled_sport_records(ds)

    def _tally(items: list[dict[str, Any]]) -> dict[str, Any]:
        correct = sum(1 for r in items if r.get("is_correct") is True)
        wrong = sum(1 for r in items if r.get("is_correct") is False)
        skipped = sum(1 for r in items if r.get("is_correct") is None)
        evaluated = correct + wrong
        acc = round(correct / evaluated, 4) if evaluated > 0 else None
        return {
            "correct": correct,
            "wrong": wrong,
            "skipped": skipped,
            "evaluated": evaluated,
            "accuracy": acc,
            "accuracy_ci": wilson_score_interval(correct, evaluated),
            "small_sample_note": small_sample_note(evaluated),
        }

    cum = _tally(settled)
    if settled:
        latest_date = max(str(r.get("game_date") or "") for r in settled)
        day_items = [r for r in settled if str(r.get("game_date") or "") == latest_date]
        daily = {"date": latest_date, **_tally(day_items)}
        daily_text = (
            f"當日對錯（{latest_date}）：對 {daily['correct']} 場／錯 {daily['wrong']} 場"
            + (f"（跳過 {daily['skipped']} 場，勝率 {_fmt_pct(daily['accuracy'])}）" if daily["skipped"] else f"（勝率 {_fmt_pct(daily['accuracy'])}）")
            + (f"；{daily['small_sample_note']}，{wilson_interval_text(daily['correct'], daily['evaluated'])}" if daily["small_sample_note"] else "")
        )
    else:
        daily = {"date": None, "correct": 0, "wrong": 0, "skipped": 0, "evaluated": 0, "accuracy": None}
        daily_text = "當日對錯：尚無已結算場次"

    if cum["evaluated"] > 0 or cum["skipped"] > 0:
        cumulative_text = (
            f"累計對錯：對 {cum['correct']} 場／錯 {cum['wrong']} 場"
            + (f"（跳過 {cum['skipped']} 場，勝率 {_fmt_pct(cum['accuracy'])}）" if cum["skipped"] else f"（勝率 {_fmt_pct(cum['accuracy'])}）")
            + (f"；{cum['small_sample_note']}，{wilson_interval_text(cum['correct'], cum['evaluated'])}" if cum["small_sample_note"] else "")
        )
    else:
        cumulative_text = "累計對錯：對 0 場／錯 0 場（尚無已結算場次）"

    return {
        "daily": daily,
        "cumulative": cum,
        "daily_text": daily_text,
        "cumulative_text": cumulative_text,
    }


def build_today_payload(
    datasets: dict[str, dict[str, Any] | None],
    ledger: Any = _LEDGER_UNSET,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build compact today-only prediction JSON with Traditional Chinese team names.

    Carries the run-ledger slot fields (``slot_id`` / ``delivered_at_taipei``
    / ``late`` / ``missed_slots``) so downstream sync never has to guess how
    fresh this file is; a missing ledger yields nulls and an empty list.
    """
    current = _render_now(now)
    updated_at = current.replace(microsecond=0).isoformat()
    targets_out: dict[str, Any] = {}

    d539 = datasets.get("539")
    if d539:
        dims = d539.get("dimensions_summary") or {}
        targets_out["539"] = {
            "target_date": d539.get("target_date"),
            "updated_at_taipei": d539.get("updated_at_taipei"),
            "data_status": d539.get("data_status"),
            "is_stale": (d539.get("fetch_status") or {}).get("is_stale", False),
            "live_fetch_failed": (d539.get("fetch_status") or {}).get("live_fetch_failed", False),
            "confidence_stars": d539.get("confidence_stars"),
            "stars_label": d539.get("stars_label"),
            "confidence_reason": d539.get("confidence_reason"),
            "missing_fields": d539.get("missing_fields", []),
            "recommendation": d539.get("recommendation"),
            **_carried_over_fields(d539),
            "total_draws_analyzed": dims.get("total_draws", 0),
            "candidate_pool": (d539.get("wheeling_summary") or {}).get("candidate_pool", []),
            "predictions": [
                {
                    "ticket_index": t.get("ticket_index"),
                    "numbers": t.get("numbers", []),
                    "filter_metrics": t.get("filter_metrics", {}),
                    "confidence_stars": t.get("confidence_stars"),
                    "stars_label": t.get("stars_label"),
                }
                for t in (d539.get("predictions") or [])
            ],
            # 策略 v2 平行輸出（8碼核心池/5注/符合度/損益帳本），舊欄位不變
            "strategy_v2": d539.get("strategy_v2"),
        }

    for name in ("mlb", "nba", "nhl"):
        ds = datasets.get(name)
        if not ds:
            continue
        # Kai's rule: games missing key fields (insufficient_data, no predicted
        # winner) are NOT pushed — exclude them from today's picks, count them.
        all_preds = ds.get("predictions") or []
        skipped_preds = [p for p in all_preds if p.get("data_status") == "insufficient_data"]
        compact_preds = []
        for p in all_preds:
            if p.get("data_status") == "insufficient_data":
                continue
            away_en = p.get("away_team")
            home_en = p.get("home_team")
            pred_en = p.get("predicted_team")
            compact_preds.append(
                {
                    "game_id": p.get("game_id"),
                    "game_date": p.get("game_date"),
                    "away_team": _zh(name, away_en),
                    "home_team": _zh(name, home_en),
                    "away_team_en": away_en,
                    "home_team_en": home_en,
                    "predicted_winner": p.get("predicted_winner"),
                    "predicted_team": _zh(name, pred_en),
                    "predicted_win_probability": p.get("predicted_win_probability"),
                    "model_edge": (p.get("market_reference") or {}).get("model_edge"),
                    "expected_score_ref": p.get("expected_score_ref"),
                    "data_status": p.get("data_status"),
                    "confidence_stars": p.get("confidence_stars"),
                    "stars_label": p.get("stars_label"),
                    "confidence_reason": p.get("confidence_reason"),
                    "missing_fields": p.get("missing_fields", []),
                    "recommendation": p.get("recommendation"),
                }
            )
        targets_out[name] = {
            "target_date": ds.get("target_date"),
            "updated_at_taipei": ds.get("updated_at_taipei"),
            "primary_kpi": "winner_accuracy",
            "season_status": ds.get("season_status"),
            "skipped_count": len(skipped_preds),
            "data_status": ds.get("data_status"),
            "confidence_stars": ds.get("confidence_stars"),
            "stars_label": ds.get("stars_label"),
            "confidence_reason": ds.get("confidence_reason"),
            "missing_fields": ds.get("missing_fields", []),
            "recommendation": ds.get("recommendation"),
            **_carried_over_fields(ds),
            "predictions": compact_preds,
        }

    return {
        "schema_version": "1.1",
        "file_role": "today_predictions",
        "generated_at_taipei": updated_at,
        **ledger_delivery_summary(_resolve_ledger(ledger), current),
        "targets": targets_out,
    }


def build_history_payload(datasets: dict[str, dict[str, Any] | None]) -> dict[str, Any]:
    """Build compact reconciliation history JSON with Chinese team names and daily/cumulative tallies."""
    updated_at = now_taipei_iso()
    targets_out: dict[str, Any] = {}

    d539 = datasets.get("539")
    if d539:
        eval_s = d539.get("evaluation_summary") or {}
        pred_hist = d539.get("prediction_history") or []
        settled_539 = [e for e in pred_hist if isinstance(e, dict) and e.get("settled") is True]
        pending_539 = [e for e in pred_hist if isinstance(e, dict) and not e.get("settled")]
        targets_out["539"] = {
            "updated_at_taipei": d539.get("updated_at_taipei"),
            "live_reconciliation_summary": d539.get("live_reconciliation_summary") or {},
            "settled_predictions": list(reversed(settled_539[-15:])),
            "pending_predictions": pending_539,
            "walk_forward_backtest_summary": {
                "evaluated_draws": eval_s.get("evaluated_draws", 0),
                "hit_distribution": eval_s.get("hit_distribution", {}),
                "ge_2_rate": eval_s.get("ge_2_rate"),
                "ge_3_rate": eval_s.get("ge_3_rate"),
                "best_of_wheeled_ge_2_rate": eval_s.get("best_of_wheeled_ge_2_rate"),
                "best_of_wheeled_ge_3_rate": eval_s.get("best_of_wheeled_ge_3_rate"),
                "random_baseline": eval_s.get("random_baseline") or {},
            },
            "recent_backtest_checks": eval_s.get("recent_backtest_checks", []),
            "strategy_v2": (
                {
                    "backtest": (d539.get("strategy_v2") or {}).get("backtest"),
                    "backtest_current_same_window": (d539.get("strategy_v2") or {}).get("backtest_current_same_window"),
                    "random_baseline": (d539.get("strategy_v2") or {}).get("random_baseline"),
                    "ledger_summary": (d539.get("strategy_v2") or {}).get("ledger_summary"),
                    "variants_backtest": (d539.get("strategy_v2") or {}).get("variants_backtest"),
                    "randomness_audit": (d539.get("strategy_v2") or {}).get("randomness_audit"),
                    "settled_entries": list(reversed(
                        [e for e in (d539.get("strategy_v2_history") or []) if e.get("settled")][-15:])),
                }
                if d539.get("strategy_v2") else None
            ),
        }

    for name in ("mlb", "nba", "nhl"):
        ds = datasets.get(name)
        if not ds:
            continue
        tallies = compute_sport_tallies(ds)
        settled_games = []
        for rec in _settled_sport_records(ds, limit=30):
            act_w = rec.get("actual_winner")
            away_en = rec.get("away_team")
            home_en = rec.get("home_team")
            pred_en = rec.get("predicted_team")
            act_en = rec.get("actual_winner_team") or (home_en if act_w == "home" else away_en)
            settled_games.append(
                {
                    "game_id": rec.get("game_id"),
                    "game_date": rec.get("game_date"),
                    "away_team": _zh(name, away_en),
                    "home_team": _zh(name, home_en),
                    "predicted_team": _zh(name, pred_en),
                    "actual_winner_team": _zh(name, act_en),
                    "actual_away_score": rec.get("actual_away_score"),
                    "actual_home_score": rec.get("actual_home_score"),
                    "confidence_stars": rec.get("confidence_stars"),
                    "stars_label": rec.get("stars_label"),
                    "is_correct": rec.get("is_correct"),
                    "result_label": _fmt_outcome_badge(rec),
                }
            )
        targets_out[name] = {
            "updated_at_taipei": ds.get("updated_at_taipei"),
            "evaluation_summary": ds.get("evaluation_summary") or {},
            "tallies": tallies,
            "settled_games": settled_games,
        }

    return {
        "schema_version": "1.1",
        "file_role": "reconciliation_history",
        "generated_at_taipei": updated_at,
        "targets": targets_out,
    }


def _html_shell(title: str, subtitle: str, body_html: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{_esc(title)}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; max-width: 1080px; margin: 24px auto; padding: 0 16px; line-height: 1.6; color: #1f2937; background: #f9fafb; }}
    h1, h2, h3 {{ color: #111827; }}
    h3 {{ margin-top: 18px; font-size: 16px; }}
    nav {{ margin: 12px 0 18px; display: flex; gap: 12px; flex-wrap: wrap; }}
    nav a {{ text-decoration: none; padding: 6px 12px; border-radius: 6px; background: #e5e7eb; color: #111827; font-weight: 600; font-size: 14px; }}
    nav a:hover {{ background: #d1d5db; }}
    section {{ background: #ffffff; border: 1px solid #e5e7eb; border-radius: 10px; padding: 16px 20px; margin: 16px 0; overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 14px; }}
    th, td {{ border: 1px solid #e5e7eb; padding: 7px 10px; text-align: left; }}
    th {{ background: #f3f4f6; }}
    code {{ background: #f3f4f6; padding: 2px 5px; border-radius: 4px; }}
    .meta {{ color: #4b5563; font-size: 14px; }}
    .tally {{ margin-top: 10px; padding: 10px 12px; background: #f8fafc; border-left: 4px solid #2563eb; border-radius: 4px; font-weight: 600; }}
  </style>
</head>
<body>
  <h1>{_esc(title)}</h1>
  <p class="meta">{_esc(subtitle)}</p>
  <nav>
    <a href="index.html">完整總覽</a>
    <a href="today.html">當天預測資料</a>
    <a href="history.html">歷史對獎紀錄檔</a>
    <a href="today.json">today.json</a>
    <a href="history.json">history.json</a>
  </nav>
  {body_html}
</body>
</html>
"""


def _render_overview_html(datasets: dict[str, dict[str, Any] | None]) -> str:
    rows: list[str] = []
    for name in TARGETS:
        d = datasets.get(name) or {}
        missing = ", ".join(d.get("missing_fields", [])) or "-"
        rows.append(
            "<tr>"
            f"<td><strong>{_esc(name.upper())}</strong></td>"
            f"<td>{_esc(d.get('target_date', '-'))}</td>"
            f"<td><code>{_esc(d.get('data_status', 'insufficient_data'))}</code></td>"
            f"<td>{_esc(d.get('confidence_stars', 1))} ({_esc(d.get('stars_label', '★☆☆☆☆'))})</td>"
            f"<td>{len(d.get('predictions', []))}</td>"
            f"<td>{_esc(missing)}</td>"
            f"<td>{_esc(d.get('recommendation', '建議跳過'))}</td>"
            "</tr>"
        )
    return (
        "<section><h2>四項目狀態總表</h2>"
        "<table><thead><tr><th>項目</th><th>目標日期</th><th>狀態</th><th>星度</th><th>場次／注數</th><th>缺漏欄位</th><th>建議</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></section>"
    )


def _render_today_sections_html(datasets: dict[str, dict[str, Any] | None]) -> str:
    sections: list[str] = [_render_overview_html(datasets)]

    d539 = datasets.get("539")
    if d539:
        ticket_rows = []
        for t in d539.get("predictions", []):
            fm = t.get("filter_metrics") or {}
            ticket_rows.append(
                "<tr>"
                f"<td>#{_esc(t.get('ticket_index'))}</td>"
                f"<td><code>{_esc(_fmt_balls(t.get('numbers')))}</code></td>"
                f"<td>{_esc(fm.get('odd_even', '-'))}</td>"
                f"<td>{_esc(fm.get('big_small', '-'))}</td>"
                f"<td>{_esc(fm.get('sum', '-'))}</td>"
                f"<td>{_esc(t.get('confidence_stars'))} ({_esc(t.get('stars_label'))})</td>"
                "</tr>"
            )
        t_table = (
            "<table><thead><tr><th>注次</th><th>選號</th><th>奇偶比</th><th>大小比</th><th>和值</th><th>星度</th></tr></thead>"
            f"<tbody>{''.join(ticket_rows)}</tbody></table>"
            if ticket_rows
            else "<p>目前無有效推薦注組。</p>"
        )
        sections.append(
            "<section>"
            f"<h2>今彩 539 當天預測（更新：{_esc(d539.get('updated_at_taipei', '-'))}）</h2>"
            f"<p><strong>狀態：</strong><code>{_esc(d539.get('data_status'))}</code> ｜ "
            f"<strong>星度：</strong>{_esc(d539.get('confidence_stars'))}/5（{_esc(d539.get('stars_label'))}）</p>"
            f"<p><strong>說明：</strong>{_esc(d539.get('confidence_reason'))}</p>"
            + (f"<p><strong>{_esc(_carried_over_note(d539))}</strong></p>" if _carried_over_note(d539) else "")
            + f"{t_table}</section>"
        )

    for name in ("mlb", "nba", "nhl"):
        ds = datasets.get(name)
        if not ds:
            continue
        if ds.get("season_status") == "休季":
            sections.append(
                "<section>"
                f"<h2>{_esc(name.upper())} 當天預測</h2>"
                "<p><strong>MLB 休季中</strong>（11–2 月無例行賽），本日無賽事預測。</p>"
                "</section>"
            )
            continue
        rows = []
        for p in ds.get("predictions", []):
            if p.get("data_status") == "insufficient_data":
                continue
            away_zh = _zh(name, p.get("away_team"))
            home_zh = _zh(name, p.get("home_team"))
            matchup = f"{away_zh} @ {home_zh}"
            winner = _zh(name, p.get("predicted_team")) or "建議跳過"
            prob = _fmt_pct(p.get("predicted_win_probability"))
            edge = _fmt_signed_pct((p.get("market_reference") or {}).get("model_edge"))
            sr = p.get("expected_score_ref") or {}
            score_vals = [
                v for k, v in sr.items() if k.endswith("_ref") and k != "projected_pace_ref"
            ]
            score_txt = f"主 {score_vals[0]} : 客 {score_vals[1]}" if len(score_vals) >= 2 else "-"
            miss = ", ".join(p.get("missing_fields") or []) or "-"
            rows.append(
                "<tr>"
                f"<td>{_esc(matchup)}</td>"
                f"<td><strong>{_esc(winner)}</strong></td>"
                f"<td>{_esc(prob)}</td>"
                f"<td>{_esc(edge)}</td>"
                f"<td>{_esc(score_txt)}</td>"
                f"<td><code>{_esc(p.get('data_status'))}</code></td>"
                f"<td>{_esc(p.get('confidence_stars'))} ({_esc(p.get('stars_label'))})</td>"
                f"<td>{_esc(miss)}</td>"
                "</tr>"
            )
        g_table = (
            "<table><thead><tr><th>對戰（客 @ 主）</th><th>預測勝方</th><th>勝率</th><th>市場邊際</th>"
            "<th>參考比分（非主 KPI）</th><th>狀態</th><th>星度</th><th>缺漏</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
            if rows
            else "<p>當日無賽事或資料不足（建議跳過）。</p>"
        )
        skipped_n = sum(1 for p in ds.get("predictions", []) if p.get("data_status") == "insufficient_data")
        if skipped_n:
            g_table += f"<p>另有 {skipped_n} 場因關鍵欄位缺漏未推送（已跳過）。</p>"

        sections.append(
            "<section>"
            f"<h2>{_esc(name.upper())} 當天預測（美東賽程日：{_esc(ds.get('target_date', '-'))}｜更新：{_esc(ds.get('updated_at_taipei', '-'))}）</h2>"
            f"<p><strong>狀態：</strong><code>{_esc(ds.get('data_status'))}</code> ｜ "
            f"<strong>星度：</strong>{_esc(ds.get('confidence_stars'))}/5（{_esc(ds.get('stars_label'))}）</p>"
            f"<p><strong>說明：</strong>{_esc(ds.get('confidence_reason'))}</p>"
            + (f"<p><strong>{_esc(_carried_over_note(ds))}</strong></p>" if _carried_over_note(ds) else "")
            + f"{g_table}</section>"
        )
    return "".join(sections)


def _render_history_sections_html(datasets: dict[str, dict[str, Any] | None]) -> str:
    sections: list[str] = []

    d539 = datasets.get("539")
    if d539:
        eval_s = d539.get("evaluation_summary") or {}
        pred_hist = d539.get("prediction_history") or []
        settled_539 = [e for e in pred_hist if isinstance(e, dict) and e.get("settled") is True]
        live_sum = d539.get("live_reconciliation_summary") or {}

        live_blocks: list[str] = ["<h3>實際預測開獎對獎表</h3>"]
        if settled_539:
            live_blocks.append(
                f"<p>累計已對獎 {_esc(live_sum.get('total_settled_draws', 0))} 期（{_esc(live_sum.get('total_tickets_evaluated', 0))} 注）："
                f"單注 &gt;=2 碼 {_esc(_fmt_pct(live_sum.get('ticket_ge_2_rate')))}、5 注組最佳 &gt;=2 碼 {_esc(_fmt_pct(live_sum.get('best_of_wheeled_ge_2_rate')))}</p>"
            )
            for entry in reversed(settled_539[-10:]):
                c_rows = []
                for chk in entry.get("ticket_checks", []):
                    c_rows.append(
                        "<tr>"
                        f"<td>#{_esc(chk.get('ticket_index'))}</td>"
                        f"<td><code>{_esc(_fmt_balls(chk.get('numbers')))}</code></td>"
                        f"<td><code>{_esc(_fmt_balls(chk.get('matched_numbers')))}</code></td>"
                        f"<td>{_esc(chk.get('hit_count'))}</td>"
                        f"<td><strong>{_esc(chk.get('prize_tier'))}</strong></td>"
                        "</tr>"
                    )
                live_blocks.append(
                    f"<p><strong>第 <code>{_esc(entry.get('actual_period'))}</code> 期（{_esc(entry.get('actual_draw_date'))}）</strong>｜"
                    f"開獎號碼：<code>{_esc(_fmt_balls(entry.get('actual_numbers')))}</code>｜"
                    f"最佳：<strong>{_esc(entry.get('best_prize_tier'))}</strong>（中 {_esc(entry.get('best_hit_count'))} 碼）</p>"
                    "<table><thead><tr><th>注次</th><th>當時推薦號碼</th><th>對中號碼</th><th>中幾碼</th><th>獎項</th></tr></thead>"
                    f"<tbody>{''.join(c_rows)}</tbody></table>"
                )
        else:
            live_blocks.append(
                f"<p>目前有 {_esc(live_sum.get('pending_draws', 0))} 期已發出之預測等待台彩下一期開獎後自動對獎。</p>"
            )

        recent_bt = eval_s.get("recent_backtest_checks") or []
        bt_html = ""
        if recent_bt:
            bt_rows = []
            for chk in recent_bt:
                t1 = (chk.get("ticket_checks") or [{}])[0]
                bt_rows.append(
                    "<tr>"
                    f"<td><code>{_esc(chk.get('actual_period'))}</code></td>"
                    f"<td>{_esc(chk.get('actual_draw_date'))}</td>"
                    f"<td><code>{_esc(_fmt_balls(chk.get('actual_numbers')))}</code></td>"
                    f"<td><code>{_esc(_fmt_balls(t1.get('numbers')))}</code></td>"
                    f"<td><code>{_esc(_fmt_balls(t1.get('matched_numbers')))}</code></td>"
                    f"<td>{_esc(chk.get('best_prize_tier'))}（中 {_esc(chk.get('best_hit_count'))} 碼）</td>"
                    "</tr>"
                )
            _rb = eval_s.get("random_baseline") or {}
            _rb_html = ""
            if _rb:
                _rb_html = (
                    f"<p>隨機基準（超幾何期望）：單注 &gt;=2 碼 {_esc(_fmt_pct(_rb.get('single_ticket_ge_2_rate')))}、"
                    f"&gt;=3 碼 {_esc(_fmt_pct(_rb.get('single_ticket_ge_3_rate')))}；"
                    f"5 注最佳 &gt;=2 碼 {_esc(_fmt_pct(_rb.get('best_of_5_ge_2_rate')))}；"
                    f"隨機每注期望獎金約 NT${_esc(_rb.get('expected_payout_per_ticket_twd'))}（成本 NT$50，回報率約 "
                    f"{_esc(_fmt_pct(_rb.get('expected_return_rate')))}）。若回測低於此基準，代表選號未優於隨機。</p>"
                )
            bt_html = (
                "<h3>近 5 期無前視回測逐期對獎對照</h3>"
                f"<p>歷史回測（{_esc(eval_s.get('evaluated_draws', 0))} 期）：單注 &gt;=2 碼 {_esc(_fmt_pct(eval_s.get('ge_2_rate')))}、&gt;=3 碼 {_esc(_fmt_pct(eval_s.get('ge_3_rate')))}；"
                f"5 注縮水組最佳 &gt;=2 碼 {_esc(_fmt_pct(eval_s.get('best_of_wheeled_ge_2_rate')))}</p>"
                + _rb_html
                + "<table><thead><tr><th>開獎期別</th><th>開獎日期</th><th>實際開獎號碼</th><th>Top-1 推薦</th><th>對中號碼</th><th>5 注最佳成績</th></tr></thead>"
                f"<tbody>{''.join(bt_rows)}</tbody></table>"
            )

        sections.append(
            "<section>"
            f"<h2>今彩 539 對獎紀錄（更新：{_esc(d539.get('updated_at_taipei', '-'))}）</h2>"
            f"{''.join(live_blocks)}{bt_html}</section>"
        )

    for name in ("mlb", "nba", "nhl"):
        ds = datasets.get(name)
        if not ds:
            continue
        ev = ds.get("evaluation_summary") or {}
        tallies = compute_sport_tallies(ds)
        acc_text = (
            f"{_fmt_pct(ev.get('winner_accuracy'))} ({ev.get('correct_picks')}/{ev.get('total_evaluated')}，Brier={ev.get('brier_score')})"
            + (
                f"；{small_sample_note(ev.get('total_evaluated') or 0)}，"
                f"{wilson_interval_text(ev.get('correct_picks') or 0, ev.get('total_evaluated') or 0)}"
                if small_sample_note(ev.get("total_evaluated") or 0)
                else ""
            )
            if ev.get("total_evaluated")
            else "尚無已結算樣本"
        )
        settled = _settled_sport_records(ds, limit=30)
        s_rows = []
        for rec in settled:
            away_zh = _zh(name, rec.get("away_team"))
            home_zh = _zh(name, rec.get("home_team"))
            matchup = f"{away_zh} @ {home_zh}"
            pred_t = _zh(name, rec.get("predicted_team")) or "跳過"
            act_w = rec.get("actual_winner")
            act_en = rec.get("actual_winner_team") or (
                rec.get("home_team") if act_w == "home" else rec.get("away_team")
            )
            act_t = _zh(name, act_en)
            s_rows.append(
                "<tr>"
                f"<td><code>{_esc(rec.get('game_date', '-'))}</code></td>"
                f"<td>{_esc(matchup)}</td>"
                f"<td>{_esc(pred_t)}</td>"
                f"<td><strong>{_esc(act_t)}</strong></td>"
                f"<td>{_esc(_fmt_final_score(rec))}</td>"
                f"<td>{_esc(rec.get('confidence_stars', 1))} ({_esc(rec.get('stars_label', '★☆☆☆☆'))})</td>"
                f"<td>{_esc(_fmt_outcome_badge(rec))}</td>"
                "</tr>"
            )
        s_table = (
            "<table><thead><tr><th>賽程日</th><th>對戰（客 @ 主）</th><th>當時預測</th><th>實際勝方</th>"
            "<th>終場比分</th><th>原評星度</th><th>對獎結果</th></tr></thead>"
            f"<tbody>{''.join(s_rows)}</tbody></table>"
            if s_rows
            else "<p>目前尚無已終場結算之追蹤賽事。</p>"
        )
        tally_box = (
            "<div class='tally'>"
            f"{_esc(tallies['daily_text'])}<br>"
            f"{_esc(tallies['cumulative_text'])}"
            "</div>"
        )
        sections.append(
            "<section>"
            f"<h2>{_esc(name.upper())} 賽果對獎紀錄（累計勝負準確率：{_esc(acc_text)}）</h2>"
            f"{s_table}{tally_box}</section>"
        )

    return "".join(sections)


def _render_recent_slots_html(
    ledger: dict[str, Any] | None, now: datetime | None = None
) -> str:
    if not _ledger_slots(ledger):
        return "<section><h2>最近班次</h2><p>尚無紀錄（run ledger 尚未建立）。</p></section>"
    slots = recent_ledger_slots(ledger, now)
    if not slots:
        return "<section><h2>最近班次</h2><p>最近 7 天尚無紀錄。</p></section>"
    rows = []
    for slot in slots:
        delivered = _parse_ledger_datetime(slot.get("delivered_at"))
        rows.append(
            "<tr>"
            f"<td><code>{_esc(slot.get('slot_id'))}</code></td>"
            f"<td><code>{_esc(_slot_display_status(slot))}</code></td>"
            f"<td>{_esc(delivered.replace(microsecond=0).isoformat() if delivered else '-')}</td>"
            f"<td>{_esc(slot.get('reason') or '-')}</td>"
            "</tr>"
        )
    return (
        "<section><h2>最近班次（最近 7 天）</h2>"
        "<table><thead><tr><th>班次</th><th>狀態</th><th>送達時間（Asia/Taipei）</th><th>備註</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></section>"
    )


def _recent_slots_markdown_lines(
    ledger: dict[str, Any] | None, now: datetime | None = None
) -> list[str]:
    lines = ["### 最近班次（最近 7 天）", ""]
    if not _ledger_slots(ledger):
        return [*lines, "- 尚無紀錄（run ledger 尚未建立）。", ""]
    slots = recent_ledger_slots(ledger, now)
    if not slots:
        return [*lines, "- 最近 7 天尚無紀錄。", ""]
    lines.append("| 班次 | 狀態 | 送達時間（Asia/Taipei） | 備註 |")
    lines.append("|------|------|--------------------------|------|")
    for slot in slots:
        delivered = _parse_ledger_datetime(slot.get("delivered_at"))
        reason = str(slot.get("reason") or "-").replace("|", "／")
        lines.append(
            f"| `{slot.get('slot_id')}` | `{_slot_display_status(slot)}` | "
            f"{delivered.replace(microsecond=0).isoformat() if delivered else '-'} | {reason} |"
        )
    lines.append("")
    return lines


def build_today_html(datasets: dict[str, dict[str, Any] | None]) -> str:
    return _html_shell(
        "sports-539-tracker｜當天預測資料",
        f"更新時間（Asia/Taipei）：{now_taipei_iso()} ｜ 本頁僅含當日預測與星度評級（缺關鍵欄位強制 1 顆星）。",
        _render_today_sections_html(datasets),
    )


def build_history_html(datasets: dict[str, dict[str, Any] | None]) -> str:
    return _html_shell(
        "sports-539-tracker｜歷史開獎與賽果對獎紀錄檔",
        f"更新時間（Asia/Taipei）：{now_taipei_iso()} ｜ 本頁專門記錄 539 實際開獎對獎明細與 MLB/NBA/NHL 已終場勝負結算。",
        _render_history_sections_html(datasets),
    )


def build_html_page(
    datasets: dict[str, dict[str, Any] | None],
    ledger: Any = _LEDGER_UNSET,
    now: datetime | None = None,
) -> str:
    return _html_shell(
        "sports-539-tracker 每日純數據基準與對獎總覽",
        f"頁面產生時間（Asia/Taipei）：{now_taipei_iso()} ｜ 四項目各自獨立計算，資料不足或未鎖定關鍵欄位一律強制降級為 1 顆星。",
        _render_recent_slots_html(_resolve_ledger(ledger), now)
        + _render_today_sections_html(datasets)
        + _render_history_sections_html(datasets),
    )


def build_markdown_summary(
    datasets: dict[str, dict[str, Any] | None],
    ledger: Any = _LEDGER_UNSET,
    now: datetime | None = None,
) -> str:
    lines: list[str] = [
        f"## 最新評估與對獎總覽（自動更新：{now_taipei_iso()}）",
        "",
        f"- **當天預測資料**：[today.html]({PAGES_BASE_URL}/today.html) ｜ [today.json]({PAGES_BASE_URL}/today.json)",
        f"- **歷史對獎紀錄檔**：[history.html]({PAGES_BASE_URL}/history.html) ｜ [history.json]({PAGES_BASE_URL}/history.json)",
        "",
        *_recent_slots_markdown_lines(_resolve_ledger(ledger), now),
        "| 項目 | 目標日期 | 狀態 (`data_status`) | 信心星度 | 場次／注數 | 缺漏欄位 | 建議 |",
        "|------|----------|----------------------|----------|------------|----------|------|",
    ]

    for name in TARGETS:
        d = datasets.get(name)
        if not d:
            lines.append(
                f"| **{name.upper()}** | - | `insufficient_data` | 1 (`★☆☆☆☆`) | 0 | `data/{name}.json` | 建議跳過 |"
            )
            continue
        missing = ", ".join(d.get("missing_fields", [])) or "-"
        lines.append(
            f"| **{name.upper()}** | `{d.get('target_date', '-')}` | `{d.get('data_status', '-')}` | "
            f"{d.get('confidence_stars', 1)} ({d.get('stars_label', '★☆☆☆☆')}) | "
            f"{len(d.get('predictions', []))} | {missing} | {d.get('recommendation', '-')} |"
        )

    d539 = datasets.get("539")
    if d539:
        lines.append("")
        lines.append(f"### 今彩 539（更新：{d539.get('updated_at_taipei', '-')}）")
        lines.append(
            f"- 狀態：`{d539.get('data_status')}`｜星度：{d539.get('confidence_stars')}/5（{d539.get('stars_label')}）"
        )
        lines.append(f"- 理由：{d539.get('confidence_reason', '-')}")
        if _carried_over_note(d539):
            lines.append(f"- **{_carried_over_note(d539)}**")
        eval_s = d539.get("evaluation_summary") or {}
        if eval_s.get("evaluated_draws"):
            lines.append(
                f"- 無前視歷史回測（{eval_s['evaluated_draws']} 期）：單注 `>=2` 碼 {_fmt_pct(eval_s.get('ge_2_rate'))}、`>=3` 碼 {_fmt_pct(eval_s.get('ge_3_rate'))}；"
                f"5 注縮水組最佳 `>=2` 碼 {_fmt_pct(eval_s.get('best_of_wheeled_ge_2_rate'))}"
            )
            rb = eval_s.get("random_baseline") or {}
            if rb:
                lines.append(
                    f"- 隨機基準（超幾何期望）：單注 `>=2` 碼 {_fmt_pct(rb.get('single_ticket_ge_2_rate'))}、`>=3` 碼 {_fmt_pct(rb.get('single_ticket_ge_3_rate'))}；"
                    f"5 注最佳 `>=2` 碼 {_fmt_pct(rb.get('best_of_5_ge_2_rate'))}；"
                    f"隨機每注期望獎金約 NT${rb.get('expected_payout_per_ticket_twd')}（成本 NT$50，回報率約 {_fmt_pct(rb.get('expected_return_rate'))}）。"
                    f"若回測低於此基準，代表選號未優於隨機。"
                )
        preds = d539.get("predictions") or []
        if preds:
            lines.append("")
            lines.append("#### 當期 5 注縮水選號")
            lines.append("| 注次 | 選號 | 奇偶比 | 大小比 | 和值 | 星度 |")
            lines.append("|------|------|--------|--------|------|------|")
            for t in preds:
                fm = t.get("filter_metrics") or {}
                lines.append(
                    f"| #{t.get('ticket_index')} | `{_fmt_balls(t.get('numbers'))}` | {fm.get('odd_even', '-')} | "
                    f"{fm.get('big_small', '-')} | {fm.get('sum', '-')} | "
                    f"{t.get('confidence_stars')} ({t.get('stars_label')}) |"
                )

        pred_hist = d539.get("prediction_history") or []
        settled_539 = [e for e in pred_hist if isinstance(e, dict) and e.get("settled") is True]
        live_sum = d539.get("live_reconciliation_summary") or {}
        lines.append("")
        lines.append("#### 539 實際預測開獎對獎表")
        if settled_539:
            for entry in reversed(settled_539[-5:]):
                lines.append(
                    f"- **第 `{entry.get('actual_period')}` 期（{entry.get('actual_draw_date')}）**｜"
                    f"開獎號碼：`{_fmt_balls(entry.get('actual_numbers'))}`｜最佳：{entry.get('best_prize_tier')}（中 {entry.get('best_hit_count')} 碼）"
                )
                lines.append("")
                lines.append("| 注次 | 當時推薦號碼 | 對中號碼 | 中幾碼 | 獎項 |")
                lines.append("|------|--------------|----------|--------|------|")
                for chk in entry.get("ticket_checks", []):
                    lines.append(
                        f"| #{chk.get('ticket_index')} | `{_fmt_balls(chk.get('numbers'))}` | "
                        f"`{_fmt_balls(chk.get('matched_numbers'))}` | {chk.get('hit_count')} | {chk.get('prize_tier')} |"
                    )
                lines.append("")
        else:
            lines.append(
                f"- 目前有 {live_sum.get('pending_draws', 0)} 期已發出之預測等待台彩下一期開獎後自動對獎。"
            )

        recent_bt = eval_s.get("recent_backtest_checks") or []
        if recent_bt:
            lines.append("")
            lines.append("#### 近 5 期無前視回測逐期對獎對照")
            lines.append("| 開獎期別 | 開獎日期 | 實際開獎號碼 | Top-1 推薦 | 對中號碼 | 5 注最佳成績 |")
            lines.append("|----------|----------|--------------|------------|----------|--------------|")
            for chk in recent_bt:
                t1 = (chk.get("ticket_checks") or [{}])[0]
                lines.append(
                    f"| `{chk.get('actual_period')}` | {chk.get('actual_draw_date')} | "
                    f"`{_fmt_balls(chk.get('actual_numbers'))}` | `{_fmt_balls(t1.get('numbers'))}` | "
                    f"`{_fmt_balls(t1.get('matched_numbers'))}` | {chk.get('best_prize_tier')}（中 {chk.get('best_hit_count')} 碼） |"
                )

    for name in ("mlb", "nba", "nhl"):
        ds = datasets.get(name)
        if not ds:
            continue
        tallies = compute_sport_tallies(ds)
        lines.append("")
        lines.append(
            f"### {name.upper()}（美東賽程日：{ds.get('target_date', '-')}｜更新：{ds.get('updated_at_taipei', '-')}）"
        )
        lines.append(
            f"- 狀態：`{ds.get('data_status')}`｜星度：{ds.get('confidence_stars')}/5（{ds.get('stars_label')}）"
        )
        if _carried_over_note(ds):
            lines.append(f"- **{_carried_over_note(ds)}**")
        ev = ds.get("evaluation_summary") or {}
        if ev.get("total_evaluated"):
            _note = small_sample_note(ev.get("total_evaluated") or 0)
            lines.append(
                f"- 歷史勝負準確率（主 KPI）：**{_fmt_pct(ev.get('winner_accuracy'))}**（{ev.get('correct_picks')}/{ev.get('total_evaluated')}，Brier={ev.get('brier_score')}）"
                + (f"；{_note}，{wilson_interval_text(ev.get('correct_picks') or 0, ev.get('total_evaluated') or 0)}" if _note else "")
            )
        if ds.get("season_status") == "休季":
            lines.append("- **MLB 休季中**（11–2 月無例行賽），本日無賽事預測。")
        preds = [p for p in (ds.get("predictions") or []) if p.get("data_status") != "insufficient_data"]
        _skipped_n = sum(1 for p in (ds.get("predictions") or []) if p.get("data_status") == "insufficient_data")
        if _skipped_n:
            lines.append(f"- 另有 {_skipped_n} 場因關鍵欄位缺漏未推送（已跳過）。")
        if preds:
            lines.append("")
            lines.append("#### 當日賽事預測")
            lines.append("| 對戰（客 @ 主） | 預測勝方 | 勝率 | 市場邊際 | 參考比分（非主 KPI） | 狀態 | 星度 | 缺漏 |")
            lines.append("|----------------|----------|------|----------|----------------------|------|------|------|")
            for p in preds:
                matchup = f"{_zh(name, p.get('away_team'))} @ {_zh(name, p.get('home_team'))}"
                winner = _zh(name, p.get("predicted_team")) or "建議跳過"
                prob = _fmt_pct(p.get("predicted_win_probability"))
                edge = _fmt_signed_pct((p.get("market_reference") or {}).get("model_edge"))
                sr = p.get("expected_score_ref") or {}
                score_vals = [
                    v for k, v in sr.items() if k.endswith("_ref") and k != "projected_pace_ref"
                ]
                score_txt = f"主 {score_vals[0]} : 客 {score_vals[1]}" if len(score_vals) >= 2 else "-"
                miss = ", ".join(p.get("missing_fields") or []) or "-"
                lines.append(
                    f"| {matchup} | {winner} | {prob} | {edge} | {score_txt} | "
                    f"`{p.get('data_status')}` | {p.get('confidence_stars')} ({p.get('stars_label')}) | {miss} |"
                )

        settled = _settled_sport_records(ds, limit=10)
        lines.append("")
        lines.append("#### 近期已結算賽果逐場對獎表")
        if settled:
            lines.append("| 賽程日 | 對戰（客 @ 主） | 當時預測 | 實際勝方 | 終場比分 | 原評星度 | 對獎結果 |")
            lines.append("|--------|----------------|----------|----------|----------|----------|----------|")
            for rec in settled:
                matchup = f"{_zh(name, rec.get('away_team'))} @ {_zh(name, rec.get('home_team'))}"
                pred_t = _zh(name, rec.get("predicted_team")) or "跳過"
                act_w = rec.get("actual_winner")
                act_en = rec.get("actual_winner_team") or (
                    rec.get("home_team") if act_w == "home" else rec.get("away_team")
                )
                act_t = _zh(name, act_en)
                lines.append(
                    f"| `{rec.get('game_date', '-')}` | {matchup} | {pred_t} | **{act_t}** | "
                    f"{_fmt_final_score(rec)} | {rec.get('confidence_stars', 1)} ({rec.get('stars_label', '★☆☆☆☆')}) | "
                    f"{_fmt_outcome_badge(rec)} |"
                )
        else:
            lines.append("- 目前尚無已終場結算之追蹤賽事。")
        lines.append("")
        lines.append(f"- **{tallies['daily_text']}**")
        lines.append(f"- **{tallies['cumulative_text']}**")

    return "\n".join(lines)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def update_readme(md_summary: str) -> None:
    block = f"{START_MARKER}\n{md_summary}\n{END_MARKER}"
    if README_PATH.exists():
        content = README_PATH.read_text(encoding="utf-8")
        if START_MARKER in content and END_MARKER in content:
            before = content.split(START_MARKER, 1)[0]
            after = content.split(END_MARKER, 1)[1]
            new_content = f"{before}{block}{after}"
        else:
            new_content = content.rstrip() + "\n\n" + block + "\n"
    else:
        new_content = block + "\n"
    README_PATH.write_text(new_content, encoding="utf-8")


def main() -> int:
    datasets = {name: load_json_file(DATA_DIR / f"{name}.json") for name in TARGETS}
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")
    (DOCS_DIR / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\nSitemap: {PAGES_BASE_URL}/sitemap.xml\n",
        encoding="utf-8",
    )
    today_str = today_taipei_str()
    sitemap_urls = ["index.html", "today.html", "history.html"]
    sitemap_items = "\n".join(
        f"  <url><loc>{PAGES_BASE_URL}/{u}</loc><lastmod>{today_str}</lastmod></url>"
        for u in sitemap_urls
    )
    (DOCS_DIR / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{sitemap_items}\n"
        "</urlset>\n",
        encoding="utf-8",
    )

    ledger = load_run_ledger()
    _write_json(DOCS_DIR / "today.json", build_today_payload(datasets, ledger))
    _write_json(DOCS_DIR / "history.json", build_history_payload(datasets))
    (DOCS_DIR / "today.html").write_text(build_today_html(datasets), encoding="utf-8")
    (DOCS_DIR / "history.html").write_text(build_history_html(datasets), encoding="utf-8")
    (DOCS_DIR / "index.html").write_text(build_html_page(datasets, ledger), encoding="utf-8")
    update_readme(build_markdown_summary(datasets, ledger))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
