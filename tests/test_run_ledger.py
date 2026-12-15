"""班次帳本、排程補跑與傳遞驗證的測試。

全部用假時間、假 runner、假 git：不碰網路、不跑預測模型、不需要真 repo。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from targets.run_ledger import parse_now  # noqa: E402


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_scheduled_mod = _load_script("run_scheduled")
deliver_mod = _load_script("deliver_and_verify")


class FakeRunner:
    """run_target.run_targets 的替身：數呼叫次數，回固定形狀報告。"""

    def __init__(self, *, fail_first: bool = False, fetch_error: str | None = None):
        self.calls = 0
        self.fail_first = fail_first
        self.fetch_error = fetch_error
        self.generated_at = "2026-12-15T10:37:00+08:00"

    def __call__(self, **kwargs):
        self.calls += 1
        assert kwargs["target"] == "all"
        if self.fail_first and self.calls == 1:
            raise RuntimeError("boom")
        results = {
            name: {"data_status": "ok", "fetch_status": {"error": None}}
            for name in ("539", "mlb", "nba", "nhl")
        }
        if self.fetch_error:
            results["nba"] = {
                "data_status": "insufficient_data",
                "fetch_status": {"error": self.fetch_error},
            }
        return {"executed_at_taipei": self.generated_at, "results": results}


class ScheduledRunTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        self.ledger_path = self.data_dir / "run_ledger.json"

    def tearDown(self):
        self._tmp.cleanup()

    def run_at(self, iso: str, runner: FakeRunner, trigger: str = "schedule:test"):
        runner.generated_at = parse_now(iso).isoformat()
        return run_scheduled_mod.run_scheduled(
            now=parse_now(iso),
            trigger=trigger,
            data_dir=self.data_dir,
            offline=True,
            runner=runner,
        )

    def ledger(self) -> dict:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def test_missed_morning_caught_by_checkpoint_is_late(self):
        # 09:07 那班被 GitHub 丟掉，10:37 檢查點接住：截止 18:00 前，標 late。
        runner = FakeRunner()
        result = self.run_at("2026-12-15T10:37:00+08:00", runner)
        self.assertTrue(result["changed"])
        self.assertEqual(result["slots"], {"2026-12-15-morning": "late"})
        self.assertEqual(runner.calls, 1)

        slot = self.ledger()["slots"]["2026-12-15-morning"]
        self.assertEqual(slot["due_at"], "2026-12-15T09:07:00+08:00")
        self.assertEqual(slot["deadline_at"], "2026-12-15T18:00:00+08:00")
        self.assertTrue(slot["late"])
        self.assertEqual(slot["delivered_at"], "2026-12-15T10:37:00+08:00")
        self.assertEqual(slot["data_generated_at"], "2026-12-15T10:37:00+08:00")
        self.assertEqual(len(slot["attempts"]), 1)
        self.assertEqual(slot["attempts"][0]["trigger"], "schedule:test")
        self.assertEqual(slot["attempts"][0]["targets"]["539"], "ok")
        self.assertIsNone(slot["attempts"][0]["error"])
        # 帳本第一次建立不回溯：上線前的班次不標假 missed。
        self.assertEqual(list(self.ledger()["slots"]), ["2026-12-15-morning"])

    def test_on_time_delivered_and_not_rerun(self):
        runner = FakeRunner()
        result = self.run_at("2026-12-15T09:12:00+08:00", runner)
        self.assertEqual(result["slots"], {"2026-12-15-morning": "delivered"})
        before = self.ledger_path.read_bytes()

        # 後面每個檢查點都查到已送達：不重跑、帳本一字不改。
        for iso in ("2026-12-15T10:37:00+08:00", "2026-12-15T12:37:00+08:00",
                    "2026-12-15T16:37:00+08:00"):
            again = self.run_at(iso, runner)
            self.assertFalse(again["changed"], iso)
        self.assertEqual(runner.calls, 1)
        self.assertEqual(self.ledger_path.read_bytes(), before)

    def test_past_deadline_is_missed_but_still_runs_settlement(self):
        runner = FakeRunner()
        self.run_at("2026-12-15T09:07:00+08:00", runner)
        # 晚班 19:37、20:07 都丟了，22:47 開獎後才接住。
        result = self.run_at("2026-12-15T22:47:00+08:00", runner)
        self.assertEqual(result["slots"], {"2026-12-15-evening": "missed"})
        self.assertEqual(runner.calls, 2)  # 結算照跑

        slot = self.ledger()["slots"]["2026-12-15-evening"]
        self.assertEqual(slot["deadline_at"], "2026-12-15T20:20:00+08:00")
        self.assertFalse(slot["late"])
        self.assertIsNone(slot["delivered_at"])  # 不宣稱準時送達
        self.assertIn("過截止", slot["reason"])
        self.assertEqual(slot["data_generated_at"], "2026-12-15T22:47:00+08:00")

        # missed 是終態，隔天檢查點不會再為它重跑（只處理隔天早班）。
        nxt = self.run_at("2026-12-16T09:07:00+08:00", runner)
        self.assertEqual(nxt["slots"], {"2026-12-16-morning": "delivered"})

    def test_no_due_slots_changes_nothing(self):
        runner = FakeRunner()
        result = self.run_at("2026-12-15T08:00:00+08:00", runner)
        self.assertFalse(result["changed"])
        self.assertEqual(runner.calls, 0)
        self.assertFalse(self.ledger_path.exists())  # 連帳本都不建

    def test_48h_lookback_with_existing_ledger(self):
        self.ledger_path.write_text(
            json.dumps({"schema_version": "1.0", "slots": {}}), encoding="utf-8"
        )
        runner = FakeRunner()
        result = self.run_at("2026-12-15T10:37:00+08:00", runner)
        self.assertEqual(runner.calls, 1)  # 多班到期也只跑一次 all
        self.assertEqual(
            result["slots"],
            {
                "2026-12-13-evening": "missed",
                "2026-12-14-morning": "missed",
                "2026-12-14-evening": "missed",
                "2026-12-15-morning": "late",
            },
        )  # 12-13 早班在 48 小時窗外，不回溯

    def test_failed_run_is_recorded_and_retried_next_checkpoint(self):
        runner = FakeRunner(fail_first=True)
        result = self.run_at("2026-12-15T09:07:00+08:00", runner)
        self.assertTrue(result["changed"])  # 失敗紀錄也要送出去
        self.assertEqual(result["slots"], {"2026-12-15-morning": "failed"})
        self.assertIn("boom", result["error"])

        retry = self.run_at("2026-12-15T10:37:00+08:00", runner)
        self.assertEqual(retry["slots"], {"2026-12-15-morning": "late"})
        slot = self.ledger()["slots"]["2026-12-15-morning"]
        self.assertEqual([a["outcome"] for a in slot["attempts"]], ["failed", "late"])

    def test_one_target_fetch_failure_does_not_block_slot(self):
        runner = FakeRunner(fetch_error="timeout")
        result = self.run_at("2026-12-15T19:37:00+08:00", runner)
        # 早班已過截止標 missed，晚班照送；nba 壞了只進 attempts 錯誤摘要。
        self.assertEqual(result["slots"]["2026-12-15-evening"], "delivered")
        slot = self.ledger()["slots"]["2026-12-15-evening"]
        self.assertEqual(slot["attempts"][0]["targets"]["nba"], "insufficient_data")
        self.assertIn("nba: timeout", slot["attempts"][0]["error"])

    def test_late_boundary_is_30_minutes_inclusive(self):
        runner = FakeRunner()
        self.run_at("2026-12-15T09:07:00+08:00", runner)
        # 20:07 接住 19:37 晚班，正好 30 分鐘，算 late。
        result = self.run_at("2026-12-15T20:07:00+08:00", runner)
        self.assertEqual(result["slots"], {"2026-12-15-evening": "late"})

    def test_parse_now_naive_and_utc(self):
        self.assertEqual(
            parse_now("2026-12-15T10:37:00").isoformat(), "2026-12-15T10:37:00+08:00"
        )
        self.assertEqual(
            parse_now("2026-12-15T02:37:00Z").isoformat(), "2026-12-15T10:37:00+08:00"
        )


class FakeGit:
    """git runner 替身：記呼叫、依劇本回 diff / pull / 遠端帳本內容。"""

    def __init__(self, remote_ledgers, *, diff_code=1, pull_codes=()):
        self.calls: list[list[str]] = []
        self._remote = list(remote_ledgers)
        self._diff_code = diff_code
        self._pull_codes = list(pull_codes)

    def __call__(self, args):
        args = list(args)
        self.calls.append(args)
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[0] == "diff":
            return SimpleNamespace(returncode=self._diff_code, stdout="", stderr="")
        if args[0] == "pull" and self._pull_codes:
            code = self._pull_codes.pop(0)
            return SimpleNamespace(returncode=code, stdout="", stderr="conflict" if code else "")
        if args[0] == "show":
            text = self._remote.pop(0) if len(self._remote) > 1 else self._remote[0]
            return SimpleNamespace(returncode=0, stdout=text, stderr="")
        return ok

    def count(self, cmd: str) -> int:
        return sum(1 for c in self.calls if c[0] == cmd)


class DeliverTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "data").mkdir()
        self.ledger = {
            "schema_version": "1.0",
            "slots": {"2026-12-15-morning": {"slot_id": "2026-12-15-morning", "status": "late"}},
        }
        (self.root / "data" / "run_ledger.json").write_text(
            json.dumps(self.ledger), encoding="utf-8"
        )
        self.sleeps: list[float] = []

    def tearDown(self):
        self._tmp.cleanup()

    def deliver(self, git: FakeGit) -> bool:
        return deliver_mod.deliver(
            root=self.root,
            branch="main",
            message="chore(data): test",
            runner=git,
            sleep=self.sleeps.append,
        )

    def test_verify_failure_retries_then_succeeds_without_recommit(self):
        stale = json.dumps({"schema_version": "1.0", "slots": {}})
        git = FakeGit([stale, json.dumps(self.ledger)])
        self.assertTrue(self.deliver(git))
        self.assertEqual(git.count("commit"), 1)  # 冪等：重試不重複 commit
        self.assertEqual(git.count("push"), 2)
        self.assertEqual(self.sleeps, [5.0])
        add = next(c for c in git.calls if c[0] == "add")
        self.assertIn("data/run_ledger.json", add)

    def test_retry_limit_raises(self):
        git = FakeGit([json.dumps({"schema_version": "1.0", "slots": {}})])
        with self.assertRaises(deliver_mod.DeliveryError):
            self.deliver(git)
        self.assertEqual(git.count("commit"), 1)
        self.assertEqual(git.count("push"), 3)
        self.assertEqual(self.sleeps, [5.0, 10.0])  # 退避

    def test_pull_failure_aborts_rebase_before_retry(self):
        git = FakeGit([json.dumps(self.ledger)], pull_codes=[1, 0])
        self.assertTrue(self.deliver(git))
        self.assertIn(["rebase", "--abort"], git.calls)
        self.assertEqual(git.count("commit"), 1)

    def test_no_diff_is_quiet_noop(self):
        git = FakeGit([json.dumps(self.ledger)], diff_code=0)
        self.assertFalse(self.deliver(git))
        self.assertEqual(git.count("commit"), 0)
        self.assertEqual(git.count("push"), 0)


class WorkflowTest(unittest.TestCase):
    def test_checkpoints_and_step_order(self):
        text = (ROOT / ".github" / "workflows" / "daily_target_eval.yml").read_text(
            encoding="utf-8"
        )
        # 台北 09:07 / 10:37 / 12:37 / 16:37 / 19:37 / 20:07 / 22:47 → UTC
        for cron in ("7 1", "37 2", "37 4", "37 8", "37 11", "7 12", "47 14"):
            self.assertIn(f'cron: "{cron} * * *"', text)
        # run -> render -> commit/verify -> 健康檢查（不擋傳遞）
        order = [
            text.index("run_scheduled.py"),
            text.index("render_report.py"),
            text.index("deliver_and_verify.py"),
            text.index("Check fetch failures"),
        ]
        self.assertEqual(order, sorted(order))
        self.assertIn("continue-on-error: true", text)


if __name__ == "__main__":
    unittest.main()
