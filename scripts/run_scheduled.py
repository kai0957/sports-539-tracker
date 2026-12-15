#!/usr/bin/env python3
"""排程檢查點入口：查班次帳本，有到期未送的班次才跑一次 targets all。

workflow 一天設多個檢查點，每班都進來這裡：
- 無到期未送班次 → 印 "no due slots"、exit 0、完全不改任何檔案
  （並在 $GITHUB_OUTPUT 寫 changed=false，讓 workflow 跳過 render /
  commit——render 的時間戳每跑必變，不擋的話每個檢查點都會製造噪音
  commit，帳本擋重複就白做了）。
- 有班次（可能不止一班，例如早班漏了、晚班也到期）→ targets all 只跑
  一次，再逐班依 due / deadline 記帳：截止前 delivered / late，過截止
  missed＋原因。程式本身永遠算「今天」是既有行為：過截止那次跑的意義是
  補開獎結算與最新資料，帳本不會宣稱該班預測準時。
- 執行丟例外 → 班次標 failed、帳本照存、changed=true，然後 exit 1。
  workflow 的 render / commit 步驟掛 !cancelled()，所以失敗紀錄仍會被
  送出，job 同時紅燈，不會默默吞掉。

帳本在這裡更新完並存檔，render 由 workflow 後續步驟做，render 讀到的
帳本才是這一班的結果。

手動 workflow_dispatch 選單一 target 不走這裡（原 run_target、不動帳本）；
dispatch 選 all 走這裡，語意就是「立刻查帳補班」——已送達就不重跑，沒有
--force。真要強制刷新某一項，用單一 target；強制重跑 all 又不動帳本，
只會讓資料時間跟帳本對不起來。
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from targets.common import TAIPEI_TZ  # noqa: E402
from targets.run_ledger import (  # noqa: E402
    find_due_slots,
    load_ledger,
    parse_now,
    record_attempt,
    save_ledger,
)

# runner 介面＝run_target.run_targets；測試注入假 runner，不碰網路與模型。
Runner = Callable[..., dict[str, Any]]


def _default_runner(**kwargs: Any) -> dict[str, Any]:
    # 延遲 import：查帳發現無 due 時不必載入全部 evaluator，測試也隔離。
    from run_target import run_targets

    return run_targets(**kwargs)


def _summarize(report: dict[str, Any]) -> tuple[dict[str, str], str | None]:
    """從 run_targets 報告抽各 target 狀態與錯誤摘要（進帳本 attempts）。"""
    statuses: dict[str, str] = {}
    errors: list[str] = []
    for name, result in (report.get("results") or {}).items():
        if not isinstance(result, dict):
            continue
        statuses[name] = str(result.get("data_status", "unknown"))
        err = (result.get("fetch_status") or {}).get("error")
        if err:
            errors.append(f"{name}: {err}")
    summary = "; ".join(errors)[:500] if errors else None
    return statuses, summary


def run_scheduled(
    *,
    now: datetime,
    trigger: str,
    data_dir: Path,
    ledger_path: Path | None = None,
    offline: bool = False,
    runner: Runner | None = None,
) -> dict[str, Any]:
    """查帳並視需要跑一次。回傳 {changed, slots: {slot_id: status}, error}。"""
    ledger_path = ledger_path or (data_dir / "run_ledger.json")
    ledger, existed = load_ledger(ledger_path)
    due = find_due_slots(ledger, now, bootstrap=not existed)
    if not due:
        return {"changed": False, "slots": {}, "targets": {}, "error": None}

    report: dict[str, Any] | None = None
    run_error: str | None = None
    try:
        report = (runner or _default_runner)(
            target="all", data_dir=data_dir, offline=offline
        )
    except Exception as exc:  # noqa: BLE001 - 失敗也要記帳，不能讓這班無聲消失
        run_error = f"{type(exc).__name__}: {exc}"[:500]

    if report is not None:
        target_statuses, error_summary = _summarize(report)
        data_generated_at = report.get("executed_at_taipei") or now.astimezone(
            TAIPEI_TZ
        ).replace(microsecond=0).isoformat()
    else:
        target_statuses, error_summary, data_generated_at = {}, run_error, None

    slots: dict[str, str] = {}
    for slot in due:
        slots[slot["slot_id"]] = record_attempt(
            slot,
            now=now,
            trigger=trigger,
            target_statuses=target_statuses,
            error=error_summary,
            data_generated_at=data_generated_at,
            run_failed=report is None,
        )
    save_ledger(ledger_path, ledger)
    return {"changed": True, "slots": slots, "targets": target_statuses, "error": run_error}


def _write_github_output(changed: bool) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as fh:
            fh.write(f"changed={'true' if changed else 'false'}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="查班次帳本，有到期未送班次才跑 targets all")
    parser.add_argument(
        "--now",
        default=None,
        help="假時間 ISO（測試用），例如 2026-12-15T10:37:00+08:00；無時區當台北",
    )
    parser.add_argument(
        "--trigger",
        default="manual",
        help="觸發方式，記進帳本 attempts（例如 schedule:7 1 * * * / workflow_dispatch）",
    )
    parser.add_argument("--offline", action="store_true", help="離線模式，透傳給 run_targets")
    parser.add_argument(
        "--data-dir",
        default=str(ROOT / "data"),
        help="資料目錄（預設 ./data，帳本也在這裡）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    now = parse_now(args.now) if args.now else datetime.now(TAIPEI_TZ)

    result = run_scheduled(
        now=now,
        trigger=args.trigger,
        data_dir=Path(args.data_dir),
        offline=args.offline,
    )
    # 先寫 output 再決定 exit code：失敗那班 changed=true 仍要讓 workflow
    # 把帳本 render / commit 出去。
    _write_github_output(result["changed"])

    if not result["changed"]:
        print("no due slots")
        return 0
    for slot_id, status in result["slots"].items():
        print(f"{slot_id}: {status}")
    if result["targets"]:
        print("targets: " + ", ".join(f"{k}={v}" for k, v in result["targets"].items()))
    if result["error"]:
        print(f"::error::scheduled run failed: {result['error']}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
