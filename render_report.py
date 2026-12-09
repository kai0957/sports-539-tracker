#!/usr/bin/env python3
"""Render pure static HTML (docs/index.html) and README.md summary from data/*.json.

This script NEVER fetches external APIs and NEVER modifies data/*.json.
It only reads existing data/{539,mlb,nba,nhl}.json files to publish human- and
AI-readable static summaries (for GitHub Pages and GitHub repo homepage).
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from targets.common import load_json_file, now_taipei_iso

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DOCS_DIR = ROOT / "docs"
README_PATH = ROOT / "README.md"

START_MARKER = "<!-- DAILY_SUMMARY_START -->"
END_MARKER = "<!-- DAILY_SUMMARY_END -->"

TARGETS = ("539", "mlb", "nba", "nhl")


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


def _build_markdown_summary(datasets: dict[str, dict[str, Any] | None]) -> str:
    lines: list[str] = [
        f"## 最新評估總覽（自動更新：{now_taipei_iso()}）",
        "",
        "| 項目 | 目標日期 | 狀態 (`data_status`) | 信心星度 | 場次／注數 | 缺漏欄位 | 建議 |",
        "|------|----------|----------------------|----------|------------|----------|------|",
    ]

    for name in TARGETS:
        d = datasets.get(name)
        if not d:
            lines.append(f"| **{name.upper()}** | - | `insufficient_data` | 1 (`★☆☆☆☆`) | 0 | `data/{name}.json` | 建議跳過 |")
            continue
        missing = ", ".join(d.get("missing_fields", [])) or "-"
        lines.append(
            f"| **{name.upper()}** | `{d.get('target_date', '-')}` | `{d.get('data_status', '-')}` | "
            f"{d.get('confidence_stars', 1)} ({d.get('stars_label', '★☆☆☆☆')}) | "
            f"{len(d.get('predictions', []))} | {missing} | {d.get('recommendation', '-')} |"
        )

    # 539 details
    d539 = datasets.get("539")
    if d539:
        lines.append("")
        lines.append(f"### 今彩 539（更新：{d539.get('updated_at_taipei', '-')}）")
        lines.append(
            f"- 狀態：`{d539.get('data_status')}`｜星度：{d539.get('confidence_stars')}/5（{d539.get('stars_label')}）"
        )
        lines.append(f"- 理由：{d539.get('confidence_reason', '-')}")
        dims = d539.get("dimensions_summary") or {}
        if dims:
            wc = dims.get("window_counts") or {}
            lines.append(
                f"- 歷史樣本：共 {dims.get('total_draws', 0)} 期（近20={wc.get('last_20', 0)} / 近50={wc.get('last_50', 0)} / 近100={wc.get('last_100', 0)}）"
            )
        eval_s = d539.get("evaluation_summary") or {}
        if eval_s.get("evaluated_draws"):
            lines.append(
                f"- 無前視回測（{eval_s['evaluated_draws']} 期）：單注 `>=2` 碼 {_fmt_pct(eval_s.get('ge_2_rate'))}、`>=3` 碼 {_fmt_pct(eval_s.get('ge_3_rate'))}；"
                f"5 注縮水組最佳 `>=2` 碼 {_fmt_pct(eval_s.get('best_of_wheeled_ge_2_rate'))}"
            )
        preds = d539.get("predictions") or []
        if preds:
            lines.append("")
            lines.append("| 注次 | 選號 | 奇偶比 | 大小比 | 和值 | 星度 |")
            lines.append("|------|------|--------|--------|------|------|")
            for t in preds:
                nums = " ".join(f"{n:02d}" for n in t.get("numbers", []))
                fm = t.get("filter_metrics") or {}
                lines.append(
                    f"| #{t.get('ticket_index')} | `{nums}` | {fm.get('odd_even', '-')} | "
                    f"{fm.get('big_small', '-')} | {fm.get('sum', '-')} | "
                    f"{t.get('confidence_stars')} ({t.get('stars_label')}) |"
                )

    # Sports details (MLB / NBA / NHL)
    for name in ("mlb", "nba", "nhl"):
        ds = datasets.get(name)
        if not ds:
            continue
        lines.append("")
        lines.append(f"### {name.upper()}（美東賽程日：{ds.get('target_date', '-')}｜更新：{ds.get('updated_at_taipei', '-')}）")
        lines.append(
            f"- 狀態：`{ds.get('data_status')}`｜星度：{ds.get('confidence_stars')}/5（{ds.get('stars_label')}）"
        )
        lines.append(f"- 理由：{ds.get('confidence_reason', '-')}")
        ev = ds.get("evaluation_summary") or {}
        if ev.get("total_evaluated"):
            lines.append(
                f"- 歷史勝負準確率（主 KPI）：{_fmt_pct(ev.get('winner_accuracy'))}（{ev.get('correct_picks')}/{ev.get('total_evaluated')}，Brier={ev.get('brier_score')}）"
            )
        preds = ds.get("predictions") or []
        if preds:
            lines.append("")
            lines.append("| 對戰（客 @ 主） | 預測勝方 | 勝率 | 市場邊際 | 參考比分（非主 KPI） | 狀態 | 星度 | 缺漏 |")
            lines.append("|----------------|----------|------|----------|----------------------|------|------|------|")
            for p in preds:
                matchup = f"{p.get('away_team')} @ {p.get('home_team')}"
                winner = p.get("predicted_team") or "建議跳過"
                prob = _fmt_pct(p.get("predicted_win_probability"))
                edge = _fmt_signed_pct((p.get("market_reference") or {}).get("model_edge"))
                sr = p.get("expected_score_ref") or {}
                score_vals = [
                    v
                    for k, v in sr.items()
                    if k.endswith("_ref") and k != "projected_pace_ref"
                ]
                score_txt = f"主 {score_vals[0]} : 客 {score_vals[1]}" if len(score_vals) >= 2 else "-"
                miss = ", ".join(p.get("missing_fields") or []) or "-"
                lines.append(
                    f"| {matchup} | {winner} | {prob} | {edge} | {score_txt} | "
                    f"`{p.get('data_status')}` | {p.get('confidence_stars')} ({p.get('stars_label')}) | {miss} |"
                )

    return "\n".join(lines)


def _build_html_page(datasets: dict[str, dict[str, Any] | None]) -> str:
    updated_now = now_taipei_iso()
    overview_rows: list[str] = []
    for name in TARGETS:
        d = datasets.get(name) or {}
        missing = ", ".join(d.get("missing_fields", [])) or "-"
        overview_rows.append(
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

    sections: list[str] = []

    # 539 section
    d539 = datasets.get("539")
    if d539:
        eval_s = d539.get("evaluation_summary") or {}
        ticket_rows = []
        for t in d539.get("predictions", []):
            nums = " ".join(f"{n:02d}" for n in t.get("numbers", []))
            fm = t.get("filter_metrics") or {}
            ticket_rows.append(
                "<tr>"
                f"<td>#{_esc(t.get('ticket_index'))}</td>"
                f"<td><code>{_esc(nums)}</code></td>"
                f"<td>{_esc(fm.get('odd_even', '-'))}</td>"
                f"<td>{_esc(fm.get('big_small', '-'))}</td>"
                f"<td>{_esc(fm.get('sum', '-'))}</td>"
                f"<td>{_esc(t.get('confidence_stars'))} ({_esc(t.get('stars_label'))})</td>"
                "</tr>"
            )
        ticket_table = (
            "<table><thead><tr><th>注次</th><th>選號</th><th>奇偶比</th><th>大小比</th><th>和值</th><th>星度</th></tr></thead>"
            f"<tbody>{''.join(ticket_rows)}</tbody></table>"
            if ticket_rows
            else "<p>目前無有效推薦注組。</p>"
        )
        sections.append(
            "<section>"
            f"<h2>今彩 539（更新：{_esc(d539.get('updated_at_taipei', '-'))}）</h2>"
            f"<p><strong>狀態：</strong><code>{_esc(d539.get('data_status'))}</code> ｜ "
            f"<strong>星度：</strong>{_esc(d539.get('confidence_stars'))}/5（{_esc(d539.get('stars_label'))}）</p>"
            f"<p><strong>說明：</strong>{_esc(d539.get('confidence_reason'))}</p>"
            f"<p><strong>無前視回測（{_esc(eval_s.get('evaluated_draws', 0))} 期）：</strong>"
            f"單注 &gt;=2 碼 {_esc(_fmt_pct(eval_s.get('ge_2_rate')))}、&gt;=3 碼 {_esc(_fmt_pct(eval_s.get('ge_3_rate')))}；"
            f"5 注縮水組最佳 &gt;=2 碼 {_esc(_fmt_pct(eval_s.get('best_of_wheeled_ge_2_rate')))}</p>"
            f"{ticket_table}"
            "</section>"
        )

    # Sports sections
    for name in ("mlb", "nba", "nhl"):
        ds = datasets.get(name)
        if not ds:
            continue
        ev = ds.get("evaluation_summary") or {}
        rows = []
        for p in ds.get("predictions", []):
            matchup = f"{p.get('away_team')} @ {p.get('home_team')}"
            winner = p.get("predicted_team") or "建議跳過"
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
        games_table = (
            "<table><thead><tr><th>對戰（客 @ 主）</th><th>預測勝方</th><th>勝率</th><th>市場邊際</th>"
            "<th>參考比分（非主 KPI）</th><th>狀態</th><th>星度</th><th>缺漏</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
            if rows
            else "<p>當日無賽事或資料不足（建議跳過）。</p>"
        )
        acc_text = (
            f"{_fmt_pct(ev.get('winner_accuracy'))} ({ev.get('correct_picks')}/{ev.get('total_evaluated')})"
            if ev.get("total_evaluated")
            else "尚無已結算樣本"
        )
        sections.append(
            "<section>"
            f"<h2>{_esc(name.upper())}（美東賽程日：{_esc(ds.get('target_date', '-'))}｜更新：{_esc(ds.get('updated_at_taipei', '-'))}）</h2>"
            f"<p><strong>狀態：</strong><code>{_esc(ds.get('data_status'))}</code> ｜ "
            f"<strong>星度：</strong>{_esc(ds.get('confidence_stars'))}/5（{_esc(ds.get('stars_label'))}） ｜ "
            f"<strong>歷史勝負準確率：</strong>{_esc(acc_text)}</p>"
            f"<p><strong>說明：</strong>{_esc(ds.get('confidence_reason'))}</p>"
            f"{games_table}"
            "</section>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>sports-539-tracker 每日純數據基準總覽</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; max-width: 1040px; margin: 24px auto; padding: 0 16px; line-height: 1.6; color: #1f2937; background: #f9fafb; }}
    h1, h2 {{ color: #111827; }}
    section {{ background: #ffffff; border: 1px solid #e5e7eb; border-radius: 10px; padding: 16px 20px; margin: 16px 0; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 14px; }}
    th, td {{ border: 1px solid #e5e7eb; padding: 8px 10px; text-align: left; }}
    th {{ background: #f3f4f6; }}
    code {{ background: #f3f4f6; padding: 2px 5px; border-radius: 4px; }}
    .meta {{ color: #4b5563; font-size: 14px; }}
  </style>
</head>
<body>
  <h1>sports-539-tracker 每日純數據基準總覽</h1>
  <p class="meta">頁面產生時間（Asia/Taipei）：{_esc(updated_now)} ｜ 四項目各自獨立計算，資料不足或未鎖定關鍵欄位一律強制降級為 1 顆星。</p>
  <section>
    <h2>四項目總表</h2>
    <table>
      <thead>
        <tr><th>項目</th><th>目標日期</th><th>狀態</th><th>星度</th><th>場次／注數</th><th>缺漏欄位</th><th>建議</th></tr>
      </thead>
      <tbody>
        {''.join(overview_rows)}
      </tbody>
    </table>
  </section>
  {''.join(sections)}
</body>
</html>
"""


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
    (DOCS_DIR / "index.html").write_text(_build_html_page(datasets), encoding="utf-8")
    update_readme(_build_markdown_summary(datasets))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
