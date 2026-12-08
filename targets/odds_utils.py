"""Lightweight odds, implied probability, no-vig normalization, and calibration helpers.

Inspired by lightweight ideas from `odds-tools` and `Smarkets_Sports_Quant_Trading`:
- Convert American or Decimal moneyline odds to implied probabilities.
- Remove bookmaker overround (vig) to obtain fair market probabilities.
- Compute model edge (model_prob - fair_market_prob) and Brier score for winner evaluation.
"""

from __future__ import annotations

import math
from typing import Any


def logistic(x: float) -> float:
    """Numerically stable sigmoid mapping a linear rating edge to probability."""
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def american_to_decimal(american_odds: float) -> float | None:
    if american_odds == 0:
        return None
    if american_odds > 0:
        return round(1.0 + american_odds / 100.0, 4)
    return round(1.0 + 100.0 / abs(american_odds), 4)


def decimal_to_implied_prob(decimal_odds: float) -> float | None:
    if decimal_odds <= 1.0:
        return None
    return 1.0 / decimal_odds


def parse_odds_to_decimal(raw_value: Any) -> float | None:
    """Accept decimal odds (> 1.0, < 50) or American odds (<= -100 or >= 100)."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    try:
        val = float(raw_value)
    except (TypeError, ValueError):
        return None
    if val <= -100.0 or val >= 100.0:
        return american_to_decimal(val)
    if 1.01 <= val < 100.0:
        return val
    return None


def compute_no_vig_probs(
    home_odds: Any,
    away_odds: Any,
) -> dict[str, float] | None:
    """Remove bookmaker overround proportionally to get fair home/away probabilities."""
    home_dec = parse_odds_to_decimal(home_odds)
    away_dec = parse_odds_to_decimal(away_odds)
    if home_dec is None or away_dec is None:
        return None
    p_home_raw = decimal_to_implied_prob(home_dec)
    p_away_raw = decimal_to_implied_prob(away_dec)
    if p_home_raw is None or p_away_raw is None:
        return None
    total = p_home_raw + p_away_raw
    if total <= 0:
        return None
    return {
        "home_decimal_odds": round(home_dec, 4),
        "away_decimal_odds": round(away_dec, 4),
        "overround": round(total - 1.0, 4),
        "fair_home_prob": round(p_home_raw / total, 4),
        "fair_away_prob": round(p_away_raw / total, 4),
    }


def compute_winner_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize historical winner-accuracy KPI, Brier score, and accuracy by star tier."""
    evaluated = [
        r
        for r in records
        if r.get("actual_winner") in ("home", "away")
        and r.get("predicted_winner") in ("home", "away")
    ]
    total = len(evaluated)
    if total == 0:
        return {
            "primary_kpi": "winner_accuracy",
            "total_evaluated": 0,
            "correct_picks": 0,
            "winner_accuracy": None,
            "brier_score": None,
            "by_confidence_stars": {},
        }

    correct = 0
    brier_sum = 0.0
    by_stars: dict[str, dict[str, Any]] = {}

    for rec in evaluated:
        pred = rec["predicted_winner"]
        actual = rec["actual_winner"]
        is_hit = 1 if pred == actual else 0
        correct += is_hit

        p_home = rec.get("home_win_probability")
        if isinstance(p_home, (int, float)):
            y_home = 1.0 if actual == "home" else 0.0
            brier_sum += (float(p_home) - y_home) ** 2
        else:
            brier_sum += 0.25

        star_key = str(int(rec.get("confidence_stars", 1)))
        bucket = by_stars.setdefault(
            star_key, {"total": 0, "correct": 0, "accuracy": 0.0}
        )
        bucket["total"] += 1
        bucket["correct"] += is_hit

    for bucket in by_stars.values():
        bucket["accuracy"] = round(bucket["correct"] / bucket["total"], 4)

    return {
        "primary_kpi": "winner_accuracy",
        "total_evaluated": total,
        "correct_picks": correct,
        "winner_accuracy": round(correct / total, 4),
        "brier_score": round(brier_sum / total, 4),
        "by_confidence_stars": dict(sorted(by_stars.items())),
    }
