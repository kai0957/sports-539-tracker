#!/usr/bin/env python3
"""把這一班的產出 commit、push，並驗證遠端真的收到了。

以前 workflow 是 commit → pull --rebase → push 一次定生死：push 撞到遠端
先進、網路抖一下，整班資料就留在 runner 上消失，帳本還以為送了。這裡改成：

- 只 stage 允許清單內的檔案（含 data/run_ledger.json），無 diff 安靜結束。
- commit 只做一次；之後 pull --rebase → push → fetch 驗證，失敗退避重試，
  上限 3 次。重試不重複 commit（冪等），rebase 失敗會先 abort 再重來，
  不會卡在半套 rebase 狀態。
- 驗證比內容不比 SHA：rebase 會改 SHA，比 SHA 沒意義。fetch 後讀遠端
  data/run_ledger.json，slots 跟本機帳本一致才算送達。本機還沒有帳本時
  （帳本上線前手動跑單一 target）退而驗 HEAD 在遠端歷史裡。
- 3 次都失敗 exit 非 0：寧可紅燈，也不要帳本說 delivered、遠端沒有。

git 身分（user.name / user.email）由呼叫端（workflow）先設好，本腳本不碰。
git 執行與 sleep 都可注入，測試用假 runner，不需要真 repo 與網路。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

ROOT = Path(__file__).resolve().parent.parent

ALLOWED_FILES: tuple[str, ...] = (
    "data/539.json",
    "data/mlb.json",
    "data/nba.json",
    "data/nhl.json",
    "data/run_ledger.json",
    "docs/index.html",
    "docs/today.html",
    "docs/history.html",
    "docs/today.json",
    "docs/history.json",
    "docs/robots.txt",
    "docs/sitemap.xml",
    "docs/.nojekyll",
    "README.md",
)

LEDGER_REL = "data/run_ledger.json"
MAX_ATTEMPTS = 3
BACKOFF_BASE_SECONDS = 5.0

# runner(args) -> 有 returncode / stdout / stderr 的物件（subprocess.CompletedProcess 形狀）
GitRunner = Callable[[Sequence[str]], Any]


class DeliveryError(RuntimeError):
    """傳遞或驗證在重試上限內仍失敗。"""


def _default_runner(root: Path) -> GitRunner:
    def run(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=root,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )

    return run


def _err_text(proc: Any) -> str:
    text = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
    return text[:300] or f"exit {proc.returncode}"


def _verify_remote(run: GitRunner, root: Path) -> str | None:
    """fetch 已完成的前提下驗證 FETCH_HEAD；通過回 None，否則回失敗原因。

    用 FETCH_HEAD 而不是 origin/<branch>：actions/checkout 的 fetch refspec
    依設定而異，FETCH_HEAD 是這次 fetch 的確切結果，不靠猜。
    """
    ledger_path = root / LEDGER_REL
    if ledger_path.exists():
        try:
            local_slots = json.loads(ledger_path.read_text(encoding="utf-8")).get("slots")
        except (OSError, json.JSONDecodeError) as exc:
            return f"本機帳本讀不了：{exc}"
        shown = run(["show", f"FETCH_HEAD:{LEDGER_REL}"])
        if shown.returncode != 0:
            return f"遠端沒有 {LEDGER_REL}（{_err_text(shown)}）"
        try:
            remote_slots = json.loads(shown.stdout).get("slots")
        except json.JSONDecodeError:
            return "遠端帳本不是合法 JSON"
        if remote_slots != local_slots:
            return "遠端帳本 slots 與本機不一致"
        return None
    ancestor = run(["merge-base", "--is-ancestor", "HEAD", "FETCH_HEAD"])
    if ancestor.returncode != 0:
        return "本機 commit 不在遠端歷史裡"
    return None


def deliver(
    *,
    root: Path,
    branch: str,
    message: str,
    remote: str = "origin",
    max_attempts: int = MAX_ATTEMPTS,
    runner: GitRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """stage →（無 diff 回 False）→ commit 一次 → 重試 push＋驗證。成功回 True。"""
    run = runner or _default_runner(root)

    files = [rel for rel in ALLOWED_FILES if (root / rel).is_file()]
    if not files:
        print("No output files found to commit.")
        return False
    added = run(["add", "--", *files])
    if added.returncode != 0:
        raise DeliveryError(f"git add 失敗：{_err_text(added)}")

    diff = run(["diff", "--cached", "--quiet"])
    if diff.returncode == 0:
        print("No changes to commit; skipping.")
        return False
    if diff.returncode != 1:  # 1 = 有 diff；其他是 git 本身出錯
        raise DeliveryError(f"git diff 失敗：{_err_text(diff)}")

    committed = run(["commit", "-m", message])
    if committed.returncode != 0:
        raise DeliveryError(f"git commit 失敗：{_err_text(committed)}")

    last_reason = "未知原因"
    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            sleep(BACKOFF_BASE_SECONDS * 2 ** (attempt - 2))
        last_reason = _attempt_push(run, root, branch=branch, remote=remote) or ""
        if not last_reason:
            print(f"Delivered and verified on attempt {attempt}/{max_attempts}.")
            return True
        print(f"Attempt {attempt}/{max_attempts} failed: {last_reason}")
    raise DeliveryError(f"傳遞 {max_attempts} 次仍失敗，最後原因：{last_reason}")


def _attempt_push(run: GitRunner, root: Path, *, branch: str, remote: str) -> str | None:
    """一次 pull --rebase → push → fetch → 驗證；成功回 None，否則回原因。"""
    pulled = run(["pull", "--rebase", remote, branch])
    if pulled.returncode != 0:
        # 衝突或中斷會留下半套 rebase；不 abort 的話後面每次重試都直接死。
        run(["rebase", "--abort"])
        return f"pull --rebase 失敗：{_err_text(pulled)}"
    pushed = run(["push", remote, f"HEAD:{branch}"])
    if pushed.returncode != 0:
        return f"push 失敗：{_err_text(pushed)}"
    fetched = run(["fetch", remote, branch])
    if fetched.returncode != 0:
        return f"fetch 驗證失敗：{_err_text(fetched)}"
    return _verify_remote(run, root)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="commit 本班產出、重試 push 並驗證遠端帳本")
    parser.add_argument(
        "--branch",
        default=os.environ.get("GITHUB_REF_NAME"),
        help="目標分支（預設 $GITHUB_REF_NAME）",
    )
    parser.add_argument("--message", required=True, help="commit 訊息")
    parser.add_argument("--remote", default="origin")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    if not args.branch:
        print("::error::--branch 未給且 $GITHUB_REF_NAME 不存在")
        return 2
    try:
        deliver(root=ROOT, branch=args.branch, message=args.message, remote=args.remote)
    except DeliveryError as exc:
        print(f"::error::{exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
