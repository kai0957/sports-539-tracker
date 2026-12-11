"""Shared pure-data baseline evaluator interface for MLB, NBA, and NHL.

Architecture inspired by `sportsai`, `NBA-Betting`, `NHL-Betting-Predictor`,
`Smarkets_Sports_Quant_Trading`, and `odds-tools`:
- Primary KPI: Winner accuracy (moneyline / straight-up winner).
- Expected score is strictly a reference field (`expected_score_ref`), never the main KPI.
- Zero heavy ML training in daily cron: uses transparent, interpretable feature scoring,
  logistic win-probability calibration, optional no-vig market edge comparison,
  and strict confidence star capping when critical or supporting data is missing.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from .common import (
    ConfidenceAssessment,
    DATA_STATUS_INSUFFICIENT,
    DATA_STATUS_OK,
    DATA_STATUS_PARTIAL,
    assess_confidence,
    format_stars,
    load_json_file,
    now_taipei_iso,
    now_utc_iso,
    save_json_file,
    today_taipei_str,
)
from .odds_utils import compute_no_vig_probs, compute_winner_metrics, logistic


class BaseSportEvaluator(ABC):
    """Unified baseline evaluator for team sports (MLB / NBA / NHL)."""

    target_name: str = ""
    league_label: str = ""
    reference_inspirations: list[str] = []
    # Logical feature groups checked per game
    required_feature_groups: list[str] = []
    critical_feature_groups: list[str] = []
    # Logistic scaling & home-advantage prior
    home_advantage_logit: float = 0.16
    logit_scale: float = 1.0

    def __init__(self, data_path: Path) -> None:
        self.data_path = data_path

    @abstractmethod
    def fetch_live_games(self, target_date: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Attempt lightweight public fetch for `target_date`.

        Must NEVER fabricate synthetic games on error. Return (games, fetch_meta).
        """

    @abstractmethod
    def score_game_features(
        self, game: dict[str, Any]
    ) -> tuple[float, dict[str, Any], list[str], dict[str, Any], list[str]]:
        """Compute interpretable baseline signal for one game.

        Returns:
            raw_logit: signed logit favoring home team (>0 favors home, <0 favors away)
            feature_breakdown: structured feature dict saved in JSON
            present_groups: list of feature groups that had valid real data
            expected_score_ref: reference-only expected score dict
            notes: human-readable signal notes
        """

    def _evaluate_single_game(self, game: dict[str, Any]) -> dict[str, Any]:
        game_id = str(game.get("game_id") or f"{game.get('away_team', 'AWAY')}@{game.get('home_team', 'HOME')}")
        home_team = str(game.get("home_team") or "UNKNOWN_HOME")
        away_team = str(game.get("away_team") or "UNKNOWN_AWAY")
        game_date = str(game.get("game_date") or today_taipei_str())

        (
            feature_logit,
            feature_breakdown,
            present_groups,
            expected_score_ref,
            signal_notes,
        ) = self.score_game_features(game)

        # Market odds comparison (optional non-critical group unless listed in subclass)
        odds_info = compute_no_vig_probs(
            game.get("home_odds"),
            game.get("away_odds"),
        )
        if odds_info is not None and "market_odds" not in present_groups:
            present_groups.append("market_odds")

        total_logit = self.home_advantage_logit + feature_logit * self.logit_scale
        home_prob = round(logistic(total_logit), 4)
        away_prob = round(1.0 - home_prob, 4)

        predicted_winner = "home" if home_prob >= 0.5 else "away"
        predicted_team = home_team if predicted_winner == "home" else away_team
        win_prob = max(home_prob, away_prob)

        # Normalize win-probability conviction from [0.50, 0.78] -> [0.25, 0.95]
        conviction_score = min(1.0, max(0.0, (win_prob - 0.50) / 0.28 * 0.70 + 0.25))

        extra_reasons = list(signal_notes)
        market_edge = None
        if odds_info is not None:
            fair_pick_prob = (
                odds_info["fair_home_prob"]
                if predicted_winner == "home"
                else odds_info["fair_away_prob"]
            )
            market_edge = round(win_prob - fair_pick_prob, 4)
            # Mildly reward alignment/positive edge, dampen if contradicting market heavily
            if market_edge >= 0.03:
                conviction_score = min(1.0, conviction_score + 0.08)
                extra_reasons.append(f"相對去水市場機率具正向邊際 +{market_edge:.1%}")
            elif market_edge <= -0.05:
                conviction_score = max(0.20, conviction_score - 0.12)
                extra_reasons.append(f"低於去水市場機率 {market_edge:.1%}，已保守降權")

        confidence = assess_confidence(
            base_score=conviction_score,
            required_fields=self.required_feature_groups,
            present_fields=present_groups,
            critical_fields=self.critical_feature_groups,
            extra_reasons=extra_reasons,
        )

        # Unconfirmed-goalie fallback estimate (NHL): count the feature, but
        # never allow more than 2 stars for that game.
        if (
            confidence.data_status != DATA_STATUS_INSUFFICIENT
            and isinstance(feature_breakdown, dict)
            and isinstance(feature_breakdown.get("starting_goalies"), dict)
            and feature_breakdown["starting_goalies"].get("goalie_source") == "most_started_fallback"
            and confidence.confidence_stars > 2
        ):
            confidence = ConfidenceAssessment(
                data_status=confidence.data_status,
                confidence_stars=2,
                stars_label=format_stars(2),
                confidence_reason=confidence.confidence_reason
                + "；先發門將未確認，以出賽最多門將估算，星度上限 2 顆",
                missing_fields=list(confidence.missing_fields),
                recommendation="謹慎參考（先發門將未確認）",
            )

        # When insufficient_data, do not overclaim strong edge in probabilities
        if confidence.data_status == DATA_STATUS_INSUFFICIENT:
            predicted_winner_display = None
            predicted_team_display = None
        else:
            predicted_winner_display = predicted_winner
            predicted_team_display = predicted_team

        result: dict[str, Any] = {
            "game_id": game_id,
            "game_date": game_date,
            "away_team": away_team,
            "home_team": home_team,
            "primary_kpi": "winner_accuracy",
            "predicted_winner": predicted_winner_display,
            "predicted_team": predicted_team_display,
            "home_win_probability": home_prob,
            "away_win_probability": away_prob,
            "predicted_win_probability": round(win_prob, 4),
            "expected_score_ref": {
                **expected_score_ref,
                "is_primary_kpi": False,
                "note": "比分僅供參考，主 KPI 為勝負準確率",
            },
            "market_reference": {
                **(odds_info or {}),
                "model_edge": market_edge,
            },
            "features": feature_breakdown,
            **confidence.to_dict(),
        }

        # Preserve actual outcome if already settled (e.g., from input/backfill)
        if game.get("actual_winner") in ("home", "away"):
            w = str(game["actual_winner"])
            result["actual_winner"] = w
            result["actual_winner_team"] = home_team if w == "home" else away_team
            if game.get("actual_home_score") is not None:
                result["actual_home_score"] = game["actual_home_score"]
            if game.get("actual_away_score") is not None:
                result["actual_away_score"] = game["actual_away_score"]
            result["is_correct"] = (
                predicted_winner_display == w
                if predicted_winner_display in ("home", "away")
                else None
            )

        return result

    def _merge_history(
        self,
        existing_history: list[dict[str, Any]],
        new_predictions: list[dict[str, Any]],
        settled_outcomes: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Merge predictions into historical ledger keyed by game_id without losing past records."""
        by_id: dict[str, dict[str, Any]] = {}
        for item in existing_history:
            gid = item.get("game_id")
            if gid:
                by_id[str(gid)] = dict(item)

        for pred in new_predictions:
            gid = str(pred["game_id"])
            prev = by_id.get(gid, {})
            merged = {**prev, **pred}
            # Never overwrite an already-settled actual_winner with None
            if prev.get("actual_winner") in ("home", "away") and "actual_winner" not in pred:
                merged["actual_winner"] = prev["actual_winner"]
                if "actual_winner_team" in prev:
                    merged["actual_winner_team"] = prev["actual_winner_team"]
                if "actual_home_score" in prev:
                    merged["actual_home_score"] = prev["actual_home_score"]
                if "actual_away_score" in prev:
                    merged["actual_away_score"] = prev["actual_away_score"]
            by_id[gid] = merged

        for gid, outcome in settled_outcomes.items():
            if gid not in by_id:
                continue
            if isinstance(outcome, dict):
                winner = outcome.get("winner")
                h_sc = outcome.get("home_score")
                a_sc = outcome.get("away_score")
            else:
                winner = outcome
                h_sc = None
                a_sc = None
            if winner in ("home", "away"):
                rec = by_id[gid]
                rec["actual_winner"] = str(winner)
                rec["actual_winner_team"] = (
                    rec.get("home_team") if winner == "home" else rec.get("away_team")
                )
                if h_sc is not None:
                    rec["actual_home_score"] = h_sc
                if a_sc is not None:
                    rec["actual_away_score"] = a_sc
                pred_w = rec.get("predicted_winner")
                rec["is_correct"] = (pred_w == winner) if pred_w in ("home", "away") else None

        # Keep chronological order (newest last) and bound to last 500 games to keep JSON compact
        ordered = sorted(
            by_id.values(),
            key=lambda x: (str(x.get("game_date", "")), str(x.get("game_id", ""))),
        )
        return ordered[-500:]

    def run(
        self,
        *,
        target_date: str | None = None,
        offline: bool = False,
        input_payload: dict[str, Any] | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        run_date = target_date or today_taipei_str()
        existing = load_json_file(self.data_path) or {}
        existing_history = existing.get("history", [])
        if not isinstance(existing_history, list):
            existing_history = []

        games: list[dict[str, Any]] = []
        settled_outcomes: dict[str, Any] = {}
        fetch_meta: dict[str, Any] = {
            "mode": "input_payload" if input_payload is not None else ("offline" if offline else "live_fetch"),
            "target_date": run_date,
            "error": None,
        }

        if input_payload is not None:
            raw_games = input_payload.get("games", [])
            if isinstance(raw_games, list):
                games = [g for g in raw_games if isinstance(g, dict)]
            raw_settled = input_payload.get("settled_outcomes", {})
            if isinstance(raw_settled, dict):
                for k, v in raw_settled.items():
                    if v in ("home", "away") or (isinstance(v, dict) and v.get("winner") in ("home", "away")):
                        settled_outcomes[str(k)] = v
            fetch_meta["source"] = input_payload.get("source", "local_input")
            fetch_meta["games_found"] = len(games)
        elif offline:
            fetch_meta["source"] = "offline_cache"
            fetch_meta["games_found"] = 0
            fetch_meta["error"] = "離線模式未提供當日賽事輸入檔"
        else:
            fetched_games, live_meta = self.fetch_live_games(run_date)
            games = fetched_games
            extra_settled = live_meta.pop("settled_outcomes", None)
            if isinstance(extra_settled, dict):
                for k, v in extra_settled.items():
                    if v in ("home", "away") or (isinstance(v, dict) and v.get("winner") in ("home", "away")):
                        settled_outcomes[str(k)] = v
            fetch_meta.update(live_meta)
            fetch_meta["games_found"] = len(games)
            # Extract any already-final games as settled outcomes
            for g in games:
                if g.get("actual_winner") in ("home", "away") and g.get("game_id"):
                    settled_outcomes[str(g["game_id"])] = {
                        "winner": str(g["actual_winner"]),
                        "home_score": g.get("actual_home_score"),
                        "away_score": g.get("actual_away_score"),
                    }

        predictions = [self._evaluate_single_game(g) for g in games]
        merged_history = self._merge_history(existing_history, predictions, settled_outcomes)
        evaluation_metrics = compute_winner_metrics(merged_history)

        # Compute target-level summary confidence
        if not predictions:
            reason_parts = [f"{run_date} 無可評估之 {self.league_label} 賽事資料（休賽季、無賽程或資料抓取失敗）"]
            if fetch_meta.get("error"):
                reason_parts.append(f"來源訊息：{fetch_meta['error']}")
            top_confidence = assess_confidence(
                base_score=0.0,
                required_fields=["schedule_games", *self.required_feature_groups],
                present_fields=[],
                critical_fields=["schedule_games", *self.critical_feature_groups],
                force_insufficient_reason="；".join(reason_parts),
            )
        else:
            statuses = [p["data_status"] for p in predictions]
            all_missing = sorted(
                {f for p in predictions for f in p.get("missing_fields", [])}
            )
            avg_stars = sum(p["confidence_stars"] for p in predictions) / len(predictions)
            if all(s == DATA_STATUS_INSUFFICIENT for s in statuses):
                top_confidence = assess_confidence(
                    base_score=0.0,
                    required_fields=self.required_feature_groups,
                    present_fields=[
                        f for f in self.required_feature_groups if f not in all_missing
                    ],
                    critical_fields=self.critical_feature_groups,
                    force_insufficient_reason=f"當日 {len(predictions)} 場賽事均缺少關鍵特徵欄位",
                )
            elif any(s != DATA_STATUS_OK for s in statuses):
                partial_cnt = sum(1 for s in statuses if s == DATA_STATUS_PARTIAL)
                insuff_cnt = sum(1 for s in statuses if s == DATA_STATUS_INSUFFICIENT)
                # Cap top-level stars to integer floor of average, max 3 when any game is incomplete
                capped_score = min(0.65, max(0.25, (avg_stars - 0.5) / 5.0))
                present_non_missing = [
                    f for f in self.required_feature_groups if f not in all_missing
                ]
                # Ensure partial status at top level even if all_missing is empty (e.g. mixed games)
                req_for_top = list(self.required_feature_groups)
                if not all_missing:
                    req_for_top.append("all_games_complete")
                top_confidence = assess_confidence(
                    base_score=capped_score,
                    required_fields=req_for_top,
                    present_fields=present_non_missing,
                    critical_fields=[],
                    extra_reasons=[
                        f"共 {len(predictions)} 場（完整 {statuses.count(DATA_STATUS_OK)} 場、部分缺漏 {partial_cnt} 場、資料不足 {insuff_cnt} 場）"
                    ],
                )
            else:
                # All games OK -> derive top-level base_score from average stars cleanly
                norm_score = min(0.95, max(0.30, (avg_stars - 0.5) / 4.5))
                top_confidence = assess_confidence(
                    base_score=norm_score,
                    required_fields=self.required_feature_groups,
                    present_fields=self.required_feature_groups,
                    critical_fields=self.critical_feature_groups,
                    extra_reasons=[
                        f"當日共 {len(predictions)} 場賽事，所有關鍵與次要特徵齊全（平均星度 {avg_stars:.2f}）"
                    ],
                )

        payload: dict[str, Any] = {
            "schema_version": "1.0",
            "target": self.target_name,
            "league": self.league_label,
            "primary_kpi": "winner_accuracy",
            "updated_at_utc": now_utc_iso(),
            "updated_at_taipei": now_taipei_iso(),
            "target_date": run_date,
            "model_design": {
                "type": "lightweight_pure_data_baseline",
                "heavy_ml_in_cron": False,
                "reference_inspirations": self.reference_inspirations,
                "required_feature_groups": self.required_feature_groups,
                "critical_feature_groups": self.critical_feature_groups,
            },
            "fetch_status": fetch_meta,
            "season_status": fetch_meta.get("season_status"),
            **top_confidence.to_dict(),
            "evaluation_summary": evaluation_metrics,
            "predictions": predictions,
            "history": merged_history,
        }

        if save:
            save_json_file(self.data_path, payload)

        return payload
