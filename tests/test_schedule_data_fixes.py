"""Schedule/data fixes: 539 draw calendar, frozen predictions, fetch retries,
carried-over predictions, and run-ledger fields in the rendered output.

Calendar anchor (Asia/Taipei): 2026-12-12 is a Saturday, 12-13 Sunday,
12-14 Monday, 12-15 Tuesday, 12-16 Wednesday. 今彩539 draws Mon-Sat 20:30.
"""

from __future__ import annotations

import copy
import json
import random
import sys
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import render_report  # noqa: E402
import run_target  # noqa: E402
from targets.common import TAIPEI_TZ, fetch_json_url, save_json_file  # noqa: E402
from targets.lottery_539 import (  # noqa: E402
    Lottery539Evaluator,
    assess_539_freshness,
    expected_latest_539_draw_date,
    fetch_taiwan_539_draws,
    update_and_reconcile_prediction_history,
)


def _taipei(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=TAIPEI_TZ)


def _scheduled_draws_ending(latest: date, count: int) -> list[dict]:
    """``count`` draws on scheduled (Mon-Sat) days ending at ``latest``."""
    rng = random.Random(539)
    days: list[date] = []
    cursor = latest
    while len(days) < count:
        if cursor.weekday() != 6:
            days.append(cursor)
        cursor -= timedelta(days=1)
    days.reverse()
    return [
        {
            "period": str(115000000 + i + 1),
            "draw_date": day.isoformat(),
            "numbers": sorted(rng.sample(range(1, 40), 5)),
        }
        for i, day in enumerate(days)
    ]


class Test539DrawCalendar(unittest.TestCase):
    def test_expected_latest_draw_date(self) -> None:
        cases = {
            "2026-12-14T09:00": "2026-12-12",  # Monday before the draw -> Saturday
            "2026-12-14T20:29": "2026-12-12",
            "2026-12-14T20:30": "2026-12-14",
            "2026-12-14T21:00": "2026-12-14",  # Monday after the draw
            "2026-12-13T09:00": "2026-12-12",  # Sunday closed
            "2026-12-13T23:59": "2026-12-12",
            "2026-12-12T09:00": "2026-12-11",  # Saturday before the draw -> Friday
            "2026-12-15T09:00": "2026-12-14",
        }
        for now_text, expected in cases.items():
            with self.subTest(now=now_text):
                self.assertEqual(
                    expected_latest_539_draw_date(_taipei(now_text)).isoformat(), expected
                )

    def test_monday_before_draw_with_saturday_latest_is_not_stale(self) -> None:
        fresh = assess_539_freshness("2026-12-12", _taipei("2026-12-14T09:07"))
        self.assertEqual(fresh["freshness_status"], "current")
        self.assertEqual(fresh["missing_draws"], 0)
        self.assertFalse(fresh["is_stale"])
        self.assertIsNone(fresh["warning"])

    def test_sunday_is_not_stale(self) -> None:
        fresh = assess_539_freshness("2026-12-12", _taipei("2026-12-13T22:00"))
        self.assertEqual(fresh["freshness_status"], "current")
        self.assertFalse(fresh["is_stale"])

    def test_monday_after_draw_missing_new_draw_is_partial_with_warning(self) -> None:
        fresh = assess_539_freshness("2026-12-12", _taipei("2026-12-14T21:30"))
        self.assertEqual(fresh["freshness_status"], "partial")
        self.assertEqual(fresh["missing_draws"], 1)
        self.assertFalse(fresh["is_stale"])
        self.assertIn("缺一期", fresh["warning"])

    def test_holiday_missing_one_draw_is_partial(self) -> None:
        # Tuesday morning, latest still Saturday: Monday looks like a holiday
        # closure, which the weekday calendar cannot know about.
        fresh = assess_539_freshness("2026-12-12", _taipei("2026-12-15T09:07"))
        self.assertEqual(fresh["expected_latest_draw_date"], "2026-12-14")
        self.assertEqual(fresh["freshness_status"], "partial")
        self.assertEqual(fresh["missing_draws"], 1)

    def test_missing_two_draws_is_stale(self) -> None:
        fresh = assess_539_freshness("2026-12-12", _taipei("2026-12-16T09:07"))
        self.assertEqual(fresh["expected_latest_draw_date"], "2026-12-15")
        self.assertEqual(fresh["missing_draws"], 2)
        self.assertEqual(fresh["freshness_status"], "stale")
        self.assertTrue(fresh["is_stale"])

    def test_backup_missing_next_period_before_draw_is_no_new_draw_yet(self) -> None:
        backup_meta = {
            "source": "backup",
            "fetched_count": 0,
            "error": "115000302: 備援頁面解析失敗",
            "warnings": [],
            "next_period_unavailable": True,
            "unavailable_period": "115000302",
        }
        with (
            patch(
                "targets.lottery_539.fetch_json_url",
                return_value=(None, "HTTP 403: Forbidden"),
            ),
            patch(
                "targets.lottery_539._fetch_top_lottery_draws",
                return_value=([], backup_meta),
            ),
        ):
            draws, meta = fetch_taiwan_539_draws(
                "2026-12-14",
                "115000301",
                latest_cached_draw_date="2026-12-12",
                now=_taipei("2026-12-14T09:07"),
            )
        self.assertEqual(draws, [])
        self.assertTrue(meta["no_new_draw_yet"])
        self.assertFalse(meta["live_fetch_failed"])
        self.assertIsNone(meta["error"])
        self.assertTrue(any("403" in w for w in meta["warnings"]))

    def test_backup_missing_due_draw_is_still_a_fetch_failure(self) -> None:
        backup_meta = {
            "source": "backup",
            "fetched_count": 0,
            "error": "115000302: 備援頁面解析失敗",
            "warnings": [],
            "next_period_unavailable": True,
            "unavailable_period": "115000302",
        }
        with (
            patch(
                "targets.lottery_539.fetch_json_url",
                return_value=(None, "HTTP 403: Forbidden"),
            ),
            patch(
                "targets.lottery_539._fetch_top_lottery_draws",
                return_value=([], backup_meta),
            ),
        ):
            _draws, meta = fetch_taiwan_539_draws(
                "2026-12-16",
                "115000301",
                latest_cached_draw_date="2026-12-12",
                now=_taipei("2026-12-16T09:07"),
            )
        self.assertFalse(meta["no_new_draw_yet"])
        self.assertTrue(meta["live_fetch_failed"])
        self.assertIn("403", meta["error"])

    def test_run_missing_one_draw_delivers_partial_predictions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_path = Path(tmp) / "539.json"
            save_json_file(
                data_path,
                {
                    "historical_draws": _scheduled_draws_ending(date(2026, 12, 12), 100),
                    "prediction_history": [],
                },
            )
            failed = (
                [],
                {
                    "source": "official",
                    "fetched_count": 0,
                    "error": "2026-12: HTTP 403: Forbidden",
                    "warnings": [],
                    "live_fetch_failed": True,
                    "no_new_draw_yet": False,
                },
            )
            with (
                patch("targets.lottery_539.fetch_taiwan_539_draws", return_value=failed),
                patch("targets.lottery_539._fetch_top_lottery_backfill", return_value=[]),
            ):
                out = Lottery539Evaluator(data_path).run(
                    target_date="2026-12-14",
                    save=False,
                    now=_taipei("2026-12-14T21:30"),
                )
            self.assertEqual(out["data_status"], "partial")
            self.assertTrue(out["predictions"], "partial data must still be delivered")
            self.assertIn("latest_expected_draw", out["missing_fields"])
            self.assertFalse(out["fetch_status"]["is_stale"])
            self.assertEqual(out["fetch_status"]["missing_draws"], 1)
            self.assertIn("缺一期", out["confidence_reason"])


class TestFrozen539Prediction(unittest.TestCase):
    def test_unsettled_entry_is_not_rewritten_on_rerun(self) -> None:
        draws = _scheduled_draws_ending(date(2026, 12, 12), 30)
        latest_period = draws[-1]["period"]
        issued = {
            "issued_date": "2026-12-13",
            "base_latest_period": latest_period,
            "base_latest_draw_date": "2026-12-12",
            "confidence_stars": 3,
            "stars_label": "★★★☆☆",
            "tickets": [
                {"ticket_index": 1, "numbers": [1, 2, 3, 4, 5], "filter_metrics": {"sum": 15}}
            ],
            "settled": False,
        }
        history, _summary = update_and_reconcile_prediction_history(
            [copy.deepcopy(issued)],
            draws,
            [
                {
                    "ticket_index": 1,
                    "numbers": [35, 36, 37, 38, 39],
                    "filter_metrics": {"sum": 185},
                }
            ],
            run_date="2026-12-14",
            top_confidence_stars=1,
            top_stars_label="★☆☆☆☆",
        )
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["issued_date"], "2026-12-13")
        self.assertEqual(history[0]["tickets"][0]["numbers"], [1, 2, 3, 4, 5])
        self.assertEqual(history[0]["confidence_stars"], 3)
        self.assertEqual(history[0]["stars_label"], "★★★☆☆")
        self.assertFalse(history[0]["settled"])


class _FakeResponse:
    def __init__(self, body: bytes = b'{"ok": true}') -> None:
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._body

    def info(self) -> dict:
        return {}


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid/x", code, "err", {}, None)


class TestFetchJsonRetries(unittest.TestCase):
    def test_429_is_retried_with_backoff_then_succeeds(self) -> None:
        with (
            patch(
                "targets.common.urllib.request.urlopen",
                side_effect=[_http_error(429), _http_error(429), _FakeResponse()],
            ) as urlopen,
            patch("time.sleep") as sleep,
        ):
            data, err = fetch_json_url("https://example.invalid/x")
        self.assertIsNone(err)
        self.assertEqual(data, {"ok": True})
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.5, 1.0])

    def test_5xx_retries_are_capped_at_three_attempts(self) -> None:
        with (
            patch(
                "targets.common.urllib.request.urlopen",
                side_effect=[_http_error(503)] * 5,
            ) as urlopen,
            patch("time.sleep"),
        ):
            data, err = fetch_json_url("https://example.invalid/x")
        self.assertIsNone(data)
        self.assertIn("503", err)
        self.assertEqual(urlopen.call_count, 3)

    def test_403_is_not_retried(self) -> None:
        with (
            patch(
                "targets.common.urllib.request.urlopen",
                side_effect=[_http_error(403), _FakeResponse()],
            ) as urlopen,
            patch("time.sleep") as sleep,
        ):
            data, err = fetch_json_url("https://example.invalid/x")
        self.assertIsNone(data)
        self.assertIn("403", err)
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()


def _payload(name: str, **overrides) -> dict:
    base = {
        "schema_version": "1.0",
        "target": name,
        "target_date": "2026-12-15",
        "updated_at_taipei": "2026-12-15T09:07:00+08:00",
        "updated_at_utc": "2026-12-15T01:07:00+00:00",
        "data_status": "ok",
        "confidence_stars": 3,
        "stars_label": "★★★☆☆",
        "confidence_reason": "ok",
        "missing_fields": [],
        "recommendation": "可參考",
        "fetch_status": {"mode": "live_fetch", "error": None},
        "predictions": [{"game_id": f"{name}-1", "game_date": "2026-12-15"}],
        "history": [{"game_id": f"{name}-old"}],
        "evaluation_summary": {"total_evaluated": 1},
    }
    base.update(overrides)
    return base


def _fake_evaluator(payload: dict):
    class _Fake:
        def __init__(self, data_path: Path) -> None:
            self.data_path = data_path

        def run(self, **_kwargs) -> dict:
            return copy.deepcopy(payload)

    return _Fake


class TestCarriedOver(unittest.TestCase):
    def test_one_target_failing_carries_over_and_others_stay_normal(self) -> None:
        previous_nba = _payload(
            "nba",
            target_date="2026-12-14",
            updated_at_taipei="2026-12-14T19:37:00+08:00",
            predictions=[{"game_id": "nba-yesterday", "game_date": "2026-12-14"}],
            history=[{"game_id": "nba-history"}],
        )
        previous_mlb = _payload("mlb", target_date="2026-10-01")
        results = {
            "539": _payload("539"),
            # Normal empty day: off-season must NOT resurrect October's games.
            "mlb": _payload(
                "mlb",
                data_status="insufficient_data",
                season_status="休季",
                predictions=[],
                history=[],
                fetch_status={
                    "mode": "live_fetch",
                    "season_status": "休季",
                    "error": "MLB 休季中（11–2 月無例行賽）",
                },
            ),
            "nba": _payload(
                "nba",
                data_status="insufficient_data",
                predictions=[],
                history=[],
                evaluation_summary={},
                fetch_status={"mode": "live_fetch", "error": "HTTP 503: Service Unavailable"},
            ),
            "nhl": _payload("nhl"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            save_json_file(data_dir / "nba.json", previous_nba)
            save_json_file(data_dir / "mlb.json", previous_mlb)
            registry = {name: _fake_evaluator(p) for name, p in results.items()}
            with patch.dict(run_target.EVALUATOR_REGISTRY, registry):
                report = run_target.run_targets(
                    target="all", data_dir=data_dir, target_date="2026-12-15", save=True
                )

            nba = report["results"]["nba"]
            self.assertTrue(nba["carried_over"])
            self.assertEqual(nba["predictions"][0]["game_id"], "nba-yesterday")
            self.assertEqual(nba["history"], [{"game_id": "nba-history"}])
            self.assertEqual(nba["carried_over_source_target_date"], "2026-12-14")
            self.assertEqual(
                nba["carried_over_from_updated_at_taipei"], "2026-12-14T19:37:00+08:00"
            )
            # New run metadata stays new.
            self.assertEqual(nba["target_date"], "2026-12-15")
            self.assertEqual(nba["updated_at_taipei"], "2026-12-15T09:07:00+08:00")
            self.assertIn("503", nba["fetch_status"]["error"])
            self.assertEqual(nba["data_status"], "insufficient_data")

            self.assertFalse(report["results"]["mlb"].get("carried_over"))
            self.assertEqual(report["results"]["mlb"]["predictions"], [])
            for name in ("539", "nhl"):
                self.assertFalse(report["results"][name].get("carried_over"))
                self.assertEqual(report["results"][name]["data_status"], "ok")
                self.assertTrue(report["results"][name]["predictions"])

            saved = json.loads((data_dir / "nba.json").read_text(encoding="utf-8"))
            self.assertTrue(saved["carried_over"])
            self.assertEqual(saved["predictions"][0]["game_id"], "nba-yesterday")

    def test_normal_no_game_day_and_offline_run_do_not_carry_over(self) -> None:
        previous = _payload("nba", target_date="2026-12-14")
        no_games = _payload(
            "nba",
            data_status="insufficient_data",
            predictions=[],
            fetch_status={"mode": "live_fetch", "error": "當日 NBA 無排定賽事"},
        )
        self.assertEqual(run_target.apply_carried_over(no_games, previous)["predictions"], [])

        offline = _payload(
            "nba",
            data_status="insufficient_data",
            predictions=[],
            fetch_status={"mode": "offline", "error": "離線模式未提供當日賽事輸入檔"},
        )
        self.assertEqual(run_target.apply_carried_over(offline, previous)["predictions"], [])


class TestRenderLedgerFields(unittest.TestCase):
    def _ledger(self) -> dict:
        def slot(slot_id, due, status, **extra):
            return {
                "slot_id": slot_id,
                "due_at": due,
                "deadline_at": due,
                "status": status,
                "late": status == "late",
                "attempts": [],
                "delivered_at": None,
                "data_generated_at": None,
                "reason": None,
                **extra,
            }

        slots = [
            slot("2026-12-01-morning", "2026-12-01T09:07:00+08:00", "missed"),
            slot(
                "2026-12-14-morning",
                "2026-12-14T09:07:00+08:00",
                "delivered",
                delivered_at="2026-12-14T09:10:00+08:00",
            ),
            slot(
                "2026-12-14-evening",
                "2026-12-14T19:37:00+08:00",
                "missed",
                reason="539 已開獎",
            ),
            slot(
                "2026-12-15-morning",
                "2026-12-15T09:07:00+08:00",
                "late",
                delivered_at="2026-12-15T04:30:00+00:00",
            ),
        ]
        return {"schema_version": "1.0", "slots": {s["slot_id"]: s for s in slots}}

    def test_today_payload_slot_fields(self) -> None:
        payload = render_report.build_today_payload(
            {"539": None, "mlb": None, "nba": None, "nhl": None},
            self._ledger(),
            now=_taipei("2026-12-15T13:00"),
        )
        self.assertEqual(payload["slot_id"], "2026-12-15-morning")
        self.assertEqual(payload["delivered_at_taipei"], "2026-12-15T12:30:00+08:00")
        self.assertTrue(payload["late"])
        # Recent gap only; the 12-01 miss is outside the 7-day window.
        self.assertEqual(payload["missed_slots"], ["2026-12-14-evening"])

    def test_recent_slots_in_markdown_and_index_html(self) -> None:
        datasets = {"539": None, "mlb": None, "nba": None, "nhl": None}
        now = _taipei("2026-12-15T13:00")
        md = render_report.build_markdown_summary(datasets, self._ledger(), now=now)
        page = render_report.build_html_page(datasets, self._ledger(), now=now)
        for text in (md, page):
            self.assertIn("最近班次", text)
            self.assertIn("2026-12-14-morning", text)
            self.assertIn("delivered", text)
            self.assertIn("2026-12-14-evening", text)
            self.assertIn("missed", text)
            self.assertIn("2026-12-15-morning", text)
            self.assertIn("late", text)
            self.assertNotIn("2026-12-01-morning", text)

    def test_missing_ledger_is_tolerated(self) -> None:
        datasets = {"539": None, "mlb": None, "nba": None, "nhl": None}
        payload = render_report.build_today_payload(datasets, None, now=_taipei("2026-12-15T13:00"))
        self.assertIsNone(payload["slot_id"])
        self.assertIsNone(payload["delivered_at_taipei"])
        self.assertFalse(payload["late"])
        self.assertEqual(payload["missed_slots"], [])
        self.assertIn("尚無紀錄", render_report.build_markdown_summary(datasets, None))
        self.assertIn("尚無紀錄", render_report.build_html_page(datasets, None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
