"""NHL pure-data winner-accuracy baseline evaluator with live NHL Web API + optional The Odds API.

Key feature focus (inspired by `NHL-Betting-Predictor` & `sportsai`):
- Starting goalies (confirmed starter + SV%, GAA) [critical]
- Team offense / defense (GF/G, GA/G) [critical]
- Home / away win records [critical]
- Recent 10-game form (L10 points percentage) [supporting]
- Back-to-back / rest context [supporting]
- Market odds no-vig edge (via ODDS_API_KEY) [supporting]

Primary KPI: winner_accuracy (straight-up game winner).
Expected goals are strictly stored under `expected_score_ref` as a reference field.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .base_sport import BaseSportEvaluator
from .common import fetch_json_url
from .odds_feed import attach_odds_to_games, fetch_consensus_moneylines

NHL_API_BASE = "https://api-web.nhle.com/v1"
NHL_SCORE_API = f"{NHL_API_BASE}/score"
NHL_STANDINGS_API = f"{NHL_API_BASE}/standings"


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _bool_or_none(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    return None


def _fetch_nhl_standings_map(target_date: str) -> dict[str, dict[str, float | None]]:
    """Fetch all 32 NHL teams' winPctg, GF/G, GA/G, and L10 points% in one bulk call."""
    data, err = fetch_json_url(f"{NHL_STANDINGS_API}/{target_date}", timeout=8.0)
    if err or not isinstance(data, dict):
        data, _ = fetch_json_url(f"{NHL_STANDINGS_API}/now", timeout=8.0)
    result: dict[str, dict[str, float | None]] = {}
    if not isinstance(data, dict):
        return result

    for row in data.get("standings", []):
        abbrev = str((row.get("teamAbbrev") or {}).get("default") or "").upper()
        if not abbrev:
            continue
        gp = _num(row.get("gamesPlayed")) or 0.0
        gf = _num(row.get("goalFor"))
        ga = _num(row.get("goalAgainst"))
        l10_w = _num(row.get("l10Wins"))
        l10_l = _num(row.get("l10Losses"))
        l10_ot = _num(row.get("l10OtLosses"))
        l10_pts_pct = None
        if None not in (l10_w, l10_l, l10_ot):
            l10_gp = l10_w + l10_l + l10_ot
            if l10_gp > 0:
                l10_pts_pct = round((2.0 * l10_w + l10_ot) / (2.0 * l10_gp), 4)

        result[abbrev] = {
            "win_pct": _num(row.get("winPctg")),
            "gf_per_game": round(gf / gp, 3) if (gf is not None and gp > 0) else None,
            "ga_per_game": round(ga / gp, 3) if (ga is not None and gp > 0) else None,
            "recent_10_pts_pct": l10_pts_pct,
        }
    return result


def _fetch_nhl_club_goalies(abbrev: str) -> list[dict[str, Any]]:
    """Fetch season goalie roster stats (SV%, GAA, gamesStarted) for a club."""
    data, _ = fetch_json_url(f"{NHL_API_BASE}/club-stats/{abbrev}/now", timeout=6.0)
    if not isinstance(data, dict):
        return []
    goalies: list[dict[str, Any]] = []
    for g in data.get("goalies", []):
        first = (g.get("firstName") or {}).get("default") or ""
        last = (g.get("lastName") or {}).get("default") or ""
        goalies.append(
            {
                "player_id": g.get("playerId"),
                "name": f"{first} {last}".strip() or None,
                "games_started": int(g.get("gamesStarted") or 0),
                "sv_pct": _num(g.get("savePercentage")),
                "gaa": _num(g.get("goalsAgainstAverage")),
            }
        )
    goalies.sort(key=lambda x: x["games_started"], reverse=True)
    return goalies


def _fetch_boxscore_confirmed_starters(game_id: Any) -> dict[str, int | None]:
    """Check NHL gamecenter boxscore for officially locked starting goalie playerIds."""
    data, _ = fetch_json_url(f"{NHL_API_BASE}/gamecenter/{game_id}/boxscore", timeout=6.0)
    if not isinstance(data, dict):
        return {"home": None, "away": None}
    pbg = data.get("playerByGameStats") or {}
    starters: dict[str, int | None] = {"home": None, "away": None}
    for side, key in (("home", "homeTeam"), ("away", "awayTeam")):
        goalies = (pbg.get(key) or {}).get("goalies") or []
        starter = next((g for g in goalies if g.get("starter") is True), None)
        if starter and starter.get("playerId") is not None:
            starters[side] = int(starter["playerId"])
    return starters


def _fetch_recent_nhl_schedule_context(
    target_date: str, lookback_days: int = 2
) -> tuple[dict[str, int], dict[str, dict[str, Any]]]:
    """Scan past `lookback_days` NHL score endpoints to compute B2B/rest & auto-settle finished games."""
    last_played_days_ago: dict[str, int] = {}
    settled_outcomes: dict[str, dict[str, Any]] = {}
    try:
        base_dt = datetime.strptime(target_date, "%Y-%m-%d")
    except ValueError:
        return last_played_days_ago, settled_outcomes

    for delta in range(1, lookback_days + 1):
        d_str = (base_dt - timedelta(days=delta)).strftime("%Y-%m-%d")
        data, _ = fetch_json_url(f"{NHL_SCORE_API}/{d_str}", timeout=6.0)
        if not isinstance(data, dict):
            continue
        for g in data.get("games", []):
            h_obj = g.get("homeTeam") or {}
            a_obj = g.get("awayTeam") or {}
            for obj in (h_obj, a_obj):
                ab = str(obj.get("abbrev") or "").upper()
                if ab and ab not in last_played_days_ago:
                    last_played_days_ago[ab] = delta
            if delta <= 2 and str(g.get("gameState") or "") in ("FINAL", "OFF"):
                hs = _num(h_obj.get("score"))
                as_ = _num(a_obj.get("score"))
                if hs is not None and as_ is not None and hs != as_:
                    settled_outcomes[f"nhl-{g.get('id')}"] = {
                        "winner": "home" if hs > as_ else "away",
                        "home_score": int(hs),
                        "away_score": int(as_),
                    }
    return last_played_days_ago, settled_outcomes


class NHLEvaluator(BaseSportEvaluator):
    target_name = "nhl"
    league_label = "NHL"
    reference_inspirations = [
        "NHL-Betting-Predictor (先發門將 SV%/GAA、得失球差與近 10 場走勢)",
        "sportsai (統一純數據基準評估介面)",
        "Smarkets_Sports_Quant_Trading (去水公平機率與邊際優勢)",
        "odds-tools (賠率轉換與校準)",
    ]
    required_feature_groups = [
        "starting_goalies",
        "team_offense_defense",
        "home_away_records",
        "recent_form",
        "rest_and_b2b",
        "market_odds",
    ]
    critical_feature_groups = [
        "starting_goalies",
        "team_offense_defense",
        "home_away_records",
    ]
    # NHL historical home win rate ~54% -> logit ≈ 0.16
    home_advantage_logit = 0.16
    # Shrink correlated goalie/GD/record/L10 sum for realistic NHL calibration (~0.25..0.80)
    logit_scale = 0.45

    def fetch_live_games(
        self, target_date: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        url = f"{NHL_SCORE_API}/{target_date}"
        data, err = fetch_json_url(url, timeout=8.0)
        if err or not isinstance(data, dict):
            return [], {"source": NHL_SCORE_API, "error": err or "Invalid NHL API payload"}

        raw_games = data.get("games", [])
        last_played_map, settled_outcomes = _fetch_recent_nhl_schedule_context(target_date, lookback_days=2)

        if not raw_games:
            return [], {
                "source": NHL_SCORE_API,
                "error": "當日 NHL 無排定賽事",
                "settled_outcomes": settled_outcomes,
            }

        standings_map = _fetch_nhl_standings_map(target_date)
        club_goalies_cache: dict[str, list[dict[str, Any]]] = {}

        def _get_goalies(abbrev: str) -> list[dict[str, Any]]:
            if not abbrev:
                return []
            if abbrev not in club_goalies_cache:
                club_goalies_cache[abbrev] = _fetch_nhl_club_goalies(abbrev)
            return club_goalies_cache[abbrev]

        def _pick_goalie(abbrev: str, confirmed_pid: int | None) -> dict[str, Any]:
            roster = _get_goalies(abbrev)
            if confirmed_pid is not None:
                found = next((x for x in roster if x.get("player_id") == confirmed_pid), None)
                if found:
                    return found
            return roster[0] if roster else {}

        games: list[dict[str, Any]] = []
        for g in raw_games:
            home_obj = g.get("homeTeam") or {}
            away_obj = g.get("awayTeam") or {}
            home_abbrev = str(home_obj.get("abbrev") or "").upper()
            away_abbrev = str(away_obj.get("abbrev") or "").upper()
            home_team = (home_obj.get("name") or {}).get("default") or home_abbrev or "UNKNOWN_HOME"
            away_team = (away_obj.get("name") or {}).get("default") or away_abbrev or "UNKNOWN_AWAY"

            h_st = standings_map.get(home_abbrev, {})
            a_st = standings_map.get(away_abbrev, {})

            # Check official boxscore starter lock; NEVER fake confirmation before official lock
            starters = _fetch_boxscore_confirmed_starters(g.get("id"))
            goalie_confirmed = starters["home"] is not None and starters["away"] is not None
            h_g = _pick_goalie(home_abbrev, starters["home"])
            a_g = _pick_goalie(away_abbrev, starters["away"])

            h_delta = last_played_map.get(home_abbrev)
            a_delta = last_played_map.get(away_abbrev)
            h_rest = (h_delta - 1) if h_delta is not None else 2
            a_rest = (a_delta - 1) if a_delta is not None else 2

            state = str(g.get("gameState") or "")
            actual_winner = None
            actual_h_score = None
            actual_a_score = None
            if state in ("FINAL", "OFF"):
                h_sc = _num(home_obj.get("score"))
                a_sc = _num(away_obj.get("score"))
                if h_sc is not None and a_sc is not None and h_sc != a_sc:
                    actual_winner = "home" if h_sc > a_sc else "away"
                    actual_h_score = int(h_sc)
                    actual_a_score = int(a_sc)

            games.append(
                {
                    "game_id": f"nhl-{g.get('id')}",
                    "game_date": target_date,
                    "home_team": home_team,
                    "away_team": away_team,
                    "goalie_confirmed": goalie_confirmed,
                    "home_goalie_name": h_g.get("name"),
                    "away_goalie_name": a_g.get("name"),
                    "home_goalie_sv_pct": h_g.get("sv_pct"),
                    "away_goalie_sv_pct": a_g.get("sv_pct"),
                    "home_goalie_gaa": h_g.get("gaa"),
                    "away_goalie_gaa": a_g.get("gaa"),
                    "home_gf_per_game": h_st.get("gf_per_game"),
                    "home_ga_per_game": h_st.get("ga_per_game"),
                    "away_gf_per_game": a_st.get("gf_per_game"),
                    "away_ga_per_game": a_st.get("ga_per_game"),
                    "home_win_pct": h_st.get("win_pct"),
                    "away_win_pct": a_st.get("win_pct"),
                    "home_recent_10_pts_pct": h_st.get("recent_10_pts_pct"),
                    "away_recent_10_pts_pct": a_st.get("recent_10_pts_pct"),
                    "home_rest_days": h_rest,
                    "away_rest_days": a_rest,
                    "home_is_b2b": h_rest == 0,
                    "away_is_b2b": a_rest == 0,
                    "actual_winner": actual_winner,
                    "actual_home_score": actual_h_score,
                    "actual_away_score": actual_a_score,
                }
            )

        odds_events, odds_meta = fetch_consensus_moneylines("nhl")
        odds_matched = attach_odds_to_games(games, odds_events) if odds_events else 0

        return games, {
            "source": NHL_SCORE_API,
            "enriched_sources": [
                "nhl_standings_gf_ga_l10",
                "nhl_2day_schedule_b2b",
                "nhl_boxscore_goalie_confirmation",
                "nhl_club_stats_goalies",
            ],
            "odds_feed": {**odds_meta, "matched_games": odds_matched},
            "settled_outcomes": settled_outcomes,
            "error": None,
        }

    def score_game_features(
        self, game: dict[str, Any]
    ) -> tuple[float, dict[str, Any], list[str], dict[str, Any], list[str]]:
        present: list[str] = []
        notes: list[str] = []
        logit = 0.0

        # 1. Starting goalies (SV% & GAA). When the official starter is not yet
        # locked, use the club's most-started goalie (roster[0]) as an estimate:
        # it counts as present, but the game is capped at 2 stars (see
        # BaseSportEvaluator._evaluate_single_game) and labelled as unconfirmed.
        goalie_confirmed = game.get("goalie_confirmed", True)
        h_sv = _num(game.get("home_goalie_sv_pct"))
        a_sv = _num(game.get("away_goalie_sv_pct"))
        h_gaa = _num(game.get("home_goalie_gaa"))
        a_gaa = _num(game.get("away_goalie_gaa"))
        goalie_contrib = None
        goalie_source = "confirmed" if goalie_confirmed is not False else "most_started_fallback"
        if None not in (h_sv, a_sv, h_gaa, a_gaa):
            present.append("starting_goalies")
            sv_edge = (h_sv - a_sv) * 24.0
            gaa_edge = (a_gaa - h_gaa) * 0.22
            goalie_contrib = round(sv_edge + gaa_edge, 4)
            logit += goalie_contrib
            if goalie_confirmed is False:
                notes.append(
                    f"先發門將未確認，以出賽最多門將估算（主 SV% {h_sv:.3f} vs 客 {a_sv:.3f}），星度上限 2 顆"
                )
            else:
                notes.append(
                    f"先發門將評分差 {goalie_contrib:+.2f}（主 SV% {h_sv:.3f} vs 客 {a_sv:.3f}）"
                )
        elif goalie_confirmed is False:
            notes.append("先發門將尚未於官方賽前名單正式鎖定，且無可用門將數據，已依規則強制降星")

        # 2. Team offense & defense (GF/G, GA/G)
        h_gf = _num(game.get("home_gf_per_game"))
        h_ga = _num(game.get("home_ga_per_game"))
        a_gf = _num(game.get("away_gf_per_game"))
        a_ga = _num(game.get("away_ga_per_game"))
        gd_contrib = None
        if None not in (h_gf, h_ga, a_gf, a_ga):
            present.append("team_offense_defense")
            home_gd = h_gf - h_ga
            away_gd = a_gf - a_ga
            gd_contrib = round((home_gd - away_gd) * 0.45, 4)
            logit += gd_contrib
            notes.append(f"場均淨勝球差 {home_gd - away_gd:+.2f}")

        # 3. Home/away win records
        h_wp = _num(game.get("home_win_pct"))
        a_wp = _num(game.get("away_win_pct"))
        rec_contrib = None
        if h_wp is not None and a_wp is not None:
            present.append("home_away_records")
            rec_contrib = round((h_wp - a_wp) * 1.1, 4)
            logit += rec_contrib

        # 4. Recent 10-game points percentage
        h_l10 = _num(game.get("home_recent_10_pts_pct"))
        a_l10 = _num(game.get("away_recent_10_pts_pct"))
        form_contrib = None
        if h_l10 is not None and a_l10 is not None:
            present.append("recent_form")
            form_contrib = round((h_l10 - a_l10) * 0.75, 4)
            logit += form_contrib
            notes.append(f"近 10 場走勢差 {h_l10 - a_l10:+.3f}")

        # 5. Back-to-back & rest context (supporting)
        h_rest = _num(game.get("home_rest_days"))
        a_rest = _num(game.get("away_rest_days"))
        h_b2b = _bool_or_none(game.get("home_is_b2b"))
        a_b2b = _bool_or_none(game.get("away_is_b2b"))
        rest_contrib = None
        if h_rest is not None and a_rest is not None and h_b2b is not None and a_b2b is not None:
            present.append("rest_and_b2b")
            b2b_edge = (0.24 if a_b2b else 0.0) - (0.24 if h_b2b else 0.0)
            rest_edge = max(-2.0, min(2.0, h_rest - a_rest)) * 0.04
            rest_contrib = round(b2b_edge + rest_edge, 4)
            logit += rest_contrib
            if h_b2b or a_b2b:
                notes.append(f"背靠背體能修正 {rest_contrib:+.2f}（主 B2B={h_b2b} vs 客 B2B={a_b2b}）")

        # Reference-only expected goals
        if None not in (h_gf, h_ga, a_gf, a_ga):
            home_xg = (h_gf + a_ga) / 2.0 + 0.12
            away_xg = (a_gf + h_ga) / 2.0 - 0.12
        else:
            home_xg, away_xg = 3.1, 2.9
        if h_gaa is not None and a_gaa is not None:
            home_xg += 0.18 * (a_gaa - 2.95)
            away_xg += 0.18 * (h_gaa - 2.95)

        expected_score_ref = {
            "home_goals_ref": round(max(1.2, min(6.5, home_xg)), 2),
            "away_goals_ref": round(max(1.2, min(6.5, away_xg)), 2),
        }

        features = {
            "starting_goalies": {
                "goalie_confirmed": bool(goalie_confirmed),
                "goalie_source": goalie_source,
                "home_goalie_name": game.get("home_goalie_name"),
                "away_goalie_name": game.get("away_goalie_name"),
                "home_sv_pct": h_sv,
                "away_sv_pct": a_sv,
                "home_gaa": h_gaa,
                "away_gaa": a_gaa,
                "logit_contribution": goalie_contrib,
            },
            "team_offense_defense": {
                "home_gf_per_game": h_gf,
                "home_ga_per_game": h_ga,
                "away_gf_per_game": a_gf,
                "away_ga_per_game": a_ga,
                "logit_contribution": gd_contrib,
            },
            "home_away_records": {
                "home_win_pct": h_wp,
                "away_win_pct": a_wp,
                "logit_contribution": rec_contrib,
            },
            "recent_form": {
                "home_recent_10_pts_pct": h_l10,
                "away_recent_10_pts_pct": a_l10,
                "logit_contribution": form_contrib,
            },
            "rest_and_b2b": {
                "home_rest_days": h_rest,
                "away_rest_days": a_rest,
                "home_is_b2b": h_b2b,
                "away_is_b2b": a_b2b,
                "logit_contribution": rest_contrib,
            },
        }
        return logit, features, present, expected_score_ref, notes
