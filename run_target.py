#!/usr/bin/env python3
"""Unified CLI entrypoint for 539, MLB, NBA, and NHL pure-data baseline evaluations.

Usage examples:
    python run_target.py --target 539 --json
    python run_target.py --target mlb
    python run_target.py --target nba --offline --json
    python run_target.py --target all --json
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

from targets.common import (
    load_json_file,
    now_taipei_iso,
    now_utc_iso,
    save_json_file,
    today_taipei_str,
    today_us_eastern_str,
)
from targets.lottery_539 import Lottery539Evaluator
from targets.mlb import MLBEvaluator
from targets.nba import NBAEvaluator
from targets.nhl import NHLEvaluator

VALID_TARGETS = ("539", "mlb", "nba", "nhl")

EVALUATOR_REGISTRY = {
    "539": Lottery539Evaluator,
    "mlb": MLBEvaluator,
    "nba": NBAEvaluator,
    "nhl": NHLEvaluator,
}


def resolve_targets(target_arg: str) -> list[str]:
    normalized = target_arg.strip().lower()
    if normalized == "all":
        return list(VALID_TARGETS)
    if normalized in EVALUATOR_REGISTRY:
        return [normalized]
    raise ValueError(
        f"不支援的 target: {target_arg!r}，請使用 539 / mlb / nba / nhl / all"
    )


def default_date_for_target(target_name: str) -> str:
    """Use Asia/Taipei date for Taiwan 539 and America/New_York date for MLB/NBA/NHL."""
    if target_name == "539":
        return today_taipei_str()
    return today_us_eastern_str()


# A new result only counts as a degraded shell in these states.
_DEGRADED_STATUSES = {"insufficient_data", "partial", "stale"}

# fetch_status.error is also how the league modules report a perfectly
# normal empty day, so an error string alone never proves a fetch failure.
# These are the exact normal-empty reports in targets/mlb.py, nba.py, nhl.py
# ("MLB 休季中（11–2 月無例行賽）", "當日 MLB 無排定賽事…", "當日 NBA 無排定賽事",
# "當日 NHL 無排定賽事"); carrying old predictions over those would present
# yesterday's games as today's.
_NORMAL_EMPTY_MARKERS = ("無排定賽事", "休季中", "無例行賽")

# Prediction / history fields kept from the previous good file. fetch_status,
# updated_at_*, target_date and the confidence block always stay new, so the
# reader can see both that this run failed and how old the predictions are.
_CARRIED_FIELDS = (
    "predictions",
    "history",
    "prediction_history",
    "historical_draws",
    "strategy_v2_history",
    "evaluation_summary",
    "live_reconciliation_summary",
    "strategy_v2",
    "dimensions_summary",
    "wheeling_summary",
)


def _is_fetch_failure_shell(result: dict[str, Any]) -> bool:
    """True only for a live run that failed to fetch and produced no predictions.

    Conservative on purpose: offline / input-payload runs, the off-season and
    ordinary no-game days are all legitimate empty results, not failures.
    """
    if result.get("predictions"):
        return False
    if result.get("data_status") not in _DEGRADED_STATUSES:
        return False
    fetch = result.get("fetch_status") or {}
    if fetch.get("mode") != "live_fetch":
        return False
    if result.get("season_status") == "休季" or fetch.get("season_status") == "休季":
        return False
    error = str(fetch.get("error") or "")
    if any(marker in error for marker in _NORMAL_EMPTY_MARKERS):
        return False
    return bool(error) or bool(fetch.get("live_fetch_failed"))


def apply_carried_over(
    result: dict[str, Any], previous: dict[str, Any] | None
) -> dict[str, Any]:
    """Keep the previous predictions/history when this run is a failure shell.

    One target failing must not blank out its last good predictions (nor stop
    the other targets being delivered). The result is marked
    ``carried_over: true`` with the source target date and timestamps.
    """
    if not previous or not previous.get("predictions"):
        return result
    if not _is_fetch_failure_shell(result):
        return result

    merged = dict(result)
    for field in _CARRIED_FIELDS:
        if previous.get(field) not in (None, [], {}):
            merged[field] = copy.deepcopy(previous[field])
    merged["carried_over"] = True
    merged["carried_over_source_target_date"] = previous.get("target_date")
    merged["carried_over_from_updated_at_taipei"] = previous.get("updated_at_taipei")
    merged["carried_over_from_updated_at_utc"] = previous.get("updated_at_utc")
    merged["carried_over_reason"] = (
        "本次即時抓取失敗且無新預測，保留上一版 predictions／歷史欄位；"
        f"來源目標日期 {previous.get('target_date')}，"
        f"原資料時間 {previous.get('updated_at_taipei')}"
    )
    return merged


def run_targets(
    *,
    target: str,
    data_dir: Path,
    target_date: str | None = None,
    offline: bool = False,
    input_path: Path | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Execute ONLY the selected target(s) and persist each to its independent data/<target>.json."""
    selected = resolve_targets(target)
    report_date = target_date or today_taipei_str()

    loaded_input: dict[str, Any] | None = None
    if input_path is not None:
        loaded_input = load_json_file(input_path)
        if loaded_input is None:
            raise FileNotFoundError(f"無法讀取輸入檔或 JSON 格式錯誤：{input_path}")

    results: dict[str, dict[str, Any]] = {}
    saved_files: list[str] = []

    for name in selected:
        evaluator_cls = EVALUATOR_REGISTRY[name]
        data_file = data_dir / f"{name}.json"
        evaluator = evaluator_cls(data_path=data_file)
        effective_date = target_date or default_date_for_target(name)

        # Support either flat target payload or multi-target dict keyed by target name
        target_input: dict[str, Any] | None = None
        if loaded_input is not None:
            if name in loaded_input and isinstance(loaded_input[name], dict):
                target_input = loaded_input[name]
            elif len(selected) == 1:
                target_input = loaded_input

        # Read the previous file before running, and save centrally after the
        # carried-over check, so a failure shell never lands on disk first.
        previous = load_json_file(data_file)
        result = evaluator.run(
            target_date=effective_date,
            offline=offline,
            input_payload=target_input,
            save=False,
        )
        result = apply_carried_over(result, previous)
        results[name] = result
        if save:
            save_json_file(data_file, result)
            saved_files.append(str(data_file))

    return {
        "schema_version": "1.0",
        "requested_target": target.strip().lower(),
        "executed_targets": selected,
        "skipped_targets": [t for t in VALID_TARGETS if t not in selected],
        "target_date": report_date,
        "executed_at_utc": now_utc_iso(),
        "executed_at_taipei": now_taipei_iso(),
        "saved_files": saved_files,
        "results": results,
    }


def _format_human_summary(report: dict[str, Any]) -> str:
    lines: list[str] = [
        f"=== Target Evaluation Summary ({report['target_date']} | {report['executed_at_taipei']}) ===",
        f"Executed: {', '.join(report['executed_targets'])} | Skipped: {', '.join(report['skipped_targets']) or 'none'}",
    ]
    for name in report["executed_targets"]:
        res = report["results"][name]
        stars_label = res.get("stars_label", "★☆☆☆☆")
        stars = res.get("confidence_stars", 1)
        status = res.get("data_status", "insufficient_data")
        reason = res.get("confidence_reason", "")
        missing = res.get("missing_fields", [])
        pred_count = len(res.get("predictions", []))
        lines.append(
            f"- [{name.upper()}] status={status} | confidence={stars}/5 ({stars_label}) | predictions={pred_count}"
        )
        lines.append(f"  reason: {reason}")
        if missing:
            lines.append(f"  missing_fields: {', '.join(missing)}")
    if report["saved_files"]:
        lines.append(f"Saved files: {', '.join(report['saved_files'])}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="統一執行 539 / MLB / NBA / NHL 純數據基準線預測與評估"
    )
    parser.add_argument(
        "--target",
        required=True,
        type=str.lower,
        choices=[*VALID_TARGETS, "all"],
        help="指定執行目標：539、mlb、nba、nhl 或 all（未選中項目不執行）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="以標準 JSON 格式輸出結果至 stdout",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="目標日期 YYYY-MM-DD（預設為 Asia/Taipei 當日）",
    )
    parser.add_argument(
        "--data-dir",
        default=str(Path(__file__).resolve().parent / "data"),
        help="獨立 JSON 紀錄檔目錄（預設為 ./data）",
    )
    parser.add_argument(
        "--input",
        default=None,
        help="選填：指定本機 JSON 輸入檔（供離線測試或自訂特徵餵入）",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="離線模式：不發送外部網路請求，僅使用既有本機快取或 --input",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="試跑模式：不寫入 data/*.json",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    # Ensure UTF-8 stdout on Windows consoles so ★/☆ and Traditional Chinese print cleanly
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)

    report = run_targets(
        target=args.target,
        data_dir=Path(args.data_dir),
        target_date=args.date,
        offline=args.offline,
        input_path=Path(args.input) if args.input else None,
        save=not args.no_save,
    )

    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_human_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
