"""MLB pure-data winner-accuracy baseline evaluator with live MLB Stats API + optional The Odds API.

Key feature focus:
- Starting pitchers (ERA, WHIP, optional FIP / K-BB per 9) [critical]
- Lineup offense (OPS / runs per game) [critical]
- Home / away win records [critical]
- Bullpen / team pitching ERA [supporting]
- Market odds no-vig edge (via ODDS_API_KEY) [supporting]

Primary KPI: winner_accuracy (straight-up game winner).
Expected runs are strictly stored under `expected_score_ref` as a reference field.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .base_sport import BaseSportEvaluator
from .common import fetch_json_url
from .odds_feed import attach_odds_to_games, fetch_consensus_moneylines

MLB_API_BASE = "https://statsapi.mlb.com/api/v1"
MLB_SCHEDULE_API = f"{MLB_API_BASE}/schedule"


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _fetch_mlb_team_stats(season: int) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    """Fetch bulk team hitting & pitching stats for all 30 MLB teams in 2 lightweight calls."""
    hitting: dict[int, dict[str, Any]] = {}
    pitching: dict[int, dict[str, Any]] = {}

    h_data, _ = fetch_json_url(
        f"{MLB_API_BASE}/teams/stats?season={season}&group=hitting&stats=season&sportIds=1",
        timeout=8.0,
    )
    if isinstance(h_data, dict):
        for stat_block in h_data.get("stats", []):
            for split in stat_block.get("splits", []):
                tid = (split.get("team") or {}).get("id")
                st = split.get("stat") or {}
                if tid is not None:
                    gp = _num(st.get("gamesPlayed")) or 0.0
                    runs = _num(st.get("runs"))
                    hitting[int(tid)] = {
                        "ops": _num(st.get("ops")),
                        "runs_per_game": round(runs / gp, 3) if (runs is not None and gp > 0) else None,
                    }

    p_data, _ = fetch_json_url(
        f"{MLB_API_BASE}/teams/stats?season={season}&group=pitching&stats=season&sportIds=1",
        timeout=8.0,
    )
    if isinstance(p_data, dict):
        for stat_block in p_data.get("stats", []):
            for split in stat_block.get("splits", []):
                tid = (split.get("team") or {}).get("id")
                st = split.get("stat") or {}
                if tid is not None:
                    pitching[int(tid)] = {
                        "era": _num(st.get("era")),
                        "whip": _num(st.get("whip")),
                    }
    return hitting, pitching


def _fetch_mlb_pitcher_season_stats(person_id: int, season: int) -> dict[str, float | None]:
    """Fetch individual probable starter season ERA, WHIP, and K-BB/9."""
    url = (
        f"{MLB_API_BASE}/people/{person_id}"
        f"?hydrate=stats(group=[pitching],type=[season],season={season})"
    )
    data, _ = fetch_json_url(url, timeout=6.0)
    if not isinstance(data, dict):
        return {}
    people = data.get("people") or []
    if not people:
        return {}
    for stat_block in people[0].get("stats", []):
        splits = stat_block.get("splits") or []
        if not splits:
            continue
        st = splits[0].get("stat") or {}
        k9 = _num(st.get("strikeoutsPer9Inn"))
        bb9 = _num(st.get("walksPer9Inn"))
        return {
            "era": _num(st.get("era")),
            "whip": _num(st.get("whip")),
            "k_bb_per_9": round(k9 - bb9, 2) if (k9 is not None and bb9 is not None) else None,
        }
    return {}


MLB_OFFSEASON_MONTHS = {11, 12, 1, 2}  # MLB 例行賽為 3–10 月；11–2 月為休季


def is_mlb_offseason(target_date: str) -> bool:
    """True when the date falls in the MLB off-season (Nov–Feb)."""
    try:
        return int(target_date[5:7]) in MLB_OFFSEASON_MONTHS
    except (ValueError, IndexError):
        return False


class MLBEvaluator(BaseSportEvaluator):
    target_name = "mlb"
    league_label = "MLB"
    reference_inspirations = [
        "sportsai (統一賽程/特徵基準介面)",
        "Smarkets_Sports_Quant_Trading (去水公平機率與邊際優勢檢核)",
        "odds-tools (美盤/歐盤隱含勝率轉換)",
    ]
    required_feature_groups = [
        "starting_pitchers",
        "lineup_offense",
        "home_away_records",
        "bullpen",
        "market_odds",
    ]
    critical_feature_groups = [
        "starting_pitchers",
        "lineup_offense",
        "home_away_records",
    ]
    # MLB historical home win rate is ~53.5% -> logit ≈ 0.14
    home_advantage_logit = 0.14
    # Shrink correlated feature sum so win probabilities stay realistically calibrated (~0.30..0.78)
    logit_scale = 0.50

    def fetch_live_games(
        self, target_date: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        url = (
            f"{MLB_SCHEDULE_API}?sportId=1&date={target_date}"
            "&hydrate=probablePitcher(note),team,linescore"
        )
        data, err = fetch_json_url(url, timeout=8.0)
        if err or not isinstance(data, dict):
            return [], {"source": MLB_SCHEDULE_API, "error": err or "Invalid MLB API payload"}

        raw_games: list[dict[str, Any]] = []
        for date_block in data.get("dates", []):
            raw_games.extend(date_block.get("games", []))

        # Check past 2 days' final outcomes to auto-settle previous predictions
        settled_outcomes: dict[str, dict[str, Any]] = {}
        try:
            base_dt = datetime.strptime(target_date, "%Y-%m-%d")
            for delta in (1, 2):
                prev_date = (base_dt - timedelta(days=delta)).strftime("%Y-%m-%d")
                prev_data, _ = fetch_json_url(f"{MLB_SCHEDULE_API}?sportId=1&date={prev_date}", timeout=6.0)
                if isinstance(prev_data, dict):
                    for db in prev_data.get("dates", []):
                        for pg in db.get("games", []):
                            if (pg.get("status") or {}).get("abstractGameState") == "Final":
                                teams = pg.get("teams", {})
                                hs = _num((teams.get("home") or {}).get("score"))
                                as_ = _num((teams.get("away") or {}).get("score"))
                                if hs is not None and as_ is not None and hs != as_:
                                    settled_outcomes[f"mlb-{pg.get('gamePk')}"] = {
                                        "winner": "home" if hs > as_ else "away",
                                        "home_score": int(hs),
                                        "away_score": int(as_),
                                    }
        except ValueError:
            pass

        if not raw_games:
            offseason = is_mlb_offseason(target_date)
            return [], {
                "source": MLB_SCHEDULE_API,
                "season_status": "休季" if offseason else None,
                "error": (
                    "MLB 休季中（11–2 月無例行賽）"
                    if offseason
                    else "當日 MLB 無排定賽事（可能為休賽季或無賽程）"
                ),
                "settled_outcomes": settled_outcomes,
            }

        try:
            season = int(target_date[:4])
        except ValueError:
            season = datetime.now().year

        team_hitting, team_pitching = _fetch_mlb_team_stats(season)
        pitcher_cache: dict[int, dict[str, float | None]] = {}

        def _get_pitcher(pid: Any) -> dict[str, float | None]:
            if pid is None:
                return {}
            key = int(pid)
            if key not in pitcher_cache:
                pitcher_cache[key] = _fetch_mlb_pitcher_season_stats(key, season)
            return pitcher_cache[key]

        games: list[dict[str, Any]] = []
        for g in raw_games:
            teams = g.get("teams", {})
            home = teams.get("home", {})
            away = teams.get("away", {})
            home_team_obj = home.get("team") or {}
            away_team_obj = away.get("team") or {}
            home_tid = home_team_obj.get("id")
            away_tid = away_team_obj.get("id")

            h_prob = home.get("probablePitcher") or {}
            a_prob = away.get("probablePitcher") or {}
            h_sp = _get_pitcher(h_prob.get("id"))
            a_sp = _get_pitcher(a_prob.get("id"))

            h_hit = team_hitting.get(int(home_tid), {}) if home_tid is not None else {}
            a_hit = team_hitting.get(int(away_tid), {}) if away_tid is not None else {}
            h_pit = team_pitching.get(int(home_tid), {}) if home_tid is not None else {}
            a_pit = team_pitching.get(int(away_tid), {}) if away_tid is not None else {}

            h_pct = _num((home.get("leagueRecord") or {}).get("pct"))
            a_pct = _num((away.get("leagueRecord") or {}).get("pct"))

            status_state = (g.get("status") or {}).get("abstractGameState")
            actual_winner = None
            actual_h_score = None
            actual_a_score = None
            if status_state == "Final":
                h_score = _num(home.get("score"))
                a_score = _num(away.get("score"))
                if h_score is not None and a_score is not None and h_score != a_score:
                    actual_winner = "home" if h_score > a_score else "away"
                    actual_h_score = int(h_score)
                    actual_a_score = int(a_score)

            games.append(
                {
                    "game_id": f"mlb-{g.get('gamePk')}",
                    "game_date": target_date,
                    "home_team": home_team_obj.get("name") or "UNKNOWN_HOME",
                    "away_team": away_team_obj.get("name") or "UNKNOWN_AWAY",
                    "home_starter_name": h_prob.get("fullName"),
                    "away_starter_name": a_prob.get("fullName"),
                    "home_starter_era": h_sp.get("era"),
                    "away_starter_era": a_sp.get("era"),
                    "home_starter_whip": h_sp.get("whip"),
                    "away_starter_whip": a_sp.get("whip"),
                    "home_starter_k_bb": h_sp.get("k_bb_per_9"),
                    "away_starter_k_bb": a_sp.get("k_bb_per_9"),
                    "home_lineup_ops": h_hit.get("ops"),
                    "away_lineup_ops": a_hit.get("ops"),
                    "home_runs_per_game": h_hit.get("runs_per_game"),
                    "away_runs_per_game": a_hit.get("runs_per_game"),
                    "home_bullpen_era": h_pit.get("era"),
                    "away_bullpen_era": a_pit.get("era"),
                    "home_win_pct": h_pct,
                    "away_win_pct": a_pct,
                    "actual_winner": actual_winner,
                    "actual_home_score": actual_h_score,
                    "actual_away_score": actual_a_score,
                }
            )

        odds_events, odds_meta = fetch_consensus_moneylines("mlb")
        odds_matched = attach_odds_to_games(games, odds_events) if odds_events else 0

        return games, {
            "source": MLB_SCHEDULE_API,
            "enriched_sources": ["mlb_team_stats", "mlb_probable_pitcher_stats"],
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

        # 1. Starting pitchers (ERA + WHIP, plus optional FIP / K-BB per 9)
        h_era = _num(game.get("home_starter_era"))
        a_era = _num(game.get("away_starter_era"))
        h_whip = _num(game.get("home_starter_whip"))
        a_whip = _num(game.get("away_starter_whip"))
        h_fip = _num(game.get("home_starter_fip"))
        a_fip = _num(game.get("away_starter_fip"))
        h_kbb = _num(game.get("home_starter_k_bb"))
        a_kbb = _num(game.get("away_starter_k_bb"))
        sp_diff = None
        if h_era is not None and a_era is not None and h_whip is not None and a_whip is not None:
            present.append("starting_pitchers")
            era_edge = a_era - h_era
            whip_edge = a_whip - h_whip
            extra_sp = 0.0
            if h_fip is not None and a_fip is not None:
                extra_sp += 0.18 * (a_fip - h_fip)
            if h_kbb is not None and a_kbb is not None:
                extra_sp += 0.06 * (h_kbb - a_kbb)
            sp_diff = round(0.28 * era_edge + 0.65 * whip_edge + extra_sp, 4)
            logit += sp_diff
            notes.append(f"先發投手評分差 {sp_diff:+.2f}（主 ERA {h_era:.2f} vs 客 {a_era:.2f}）")

        # 2. Lineup offense (OPS or runs_per_game)
        h_ops = _num(game.get("home_lineup_ops"))
        a_ops = _num(game.get("away_lineup_ops"))
        h_rpg = _num(game.get("home_runs_per_game"))
        a_rpg = _num(game.get("away_runs_per_game"))
        lineup_diff = None
        if h_ops is not None and a_ops is not None:
            present.append("lineup_offense")
            lineup_diff = round((h_ops - a_ops) * 4.2, 4)
            logit += lineup_diff
            notes.append(f"打線 OPS 優勢 {h_ops - a_ops:+.3f}")
        elif h_rpg is not None and a_rpg is not None:
            present.append("lineup_offense")
            lineup_diff = round((h_rpg - a_rpg) * 0.25, 4)
            logit += lineup_diff
            notes.append(f"場均得分優勢 {h_rpg - a_rpg:+.2f}")

        # 3. Home/away win records
        h_wp = _num(game.get("home_win_pct"))
        a_wp = _num(game.get("away_win_pct"))
        record_diff = None
        if h_wp is not None and a_wp is not None:
            present.append("home_away_records")
            record_diff = round((h_wp - a_wp) * 1.4, 4)
            logit += record_diff
            notes.append(f"主客戰績勝率差 {h_wp - a_wp:+.3f}")

        # 4. Bullpen / team pitching ERA (supporting)
        h_bp = _num(game.get("home_bullpen_era"))
        a_bp = _num(game.get("away_bullpen_era"))
        bp_diff = None
        if h_bp is not None and a_bp is not None:
            present.append("bullpen")
            bp_diff = round((a_bp - h_bp) * 0.16, 4)
            logit += bp_diff
            notes.append(f"牛棚／團隊投手 ERA 差 {a_bp - h_bp:+.2f}")

        # Reference-only expected runs (NOT primary KPI)
        league_avg_runs = 4.4
        home_exp = league_avg_runs
        away_exp = league_avg_runs
        if a_era is not None and h_era is not None:
            home_exp += 0.35 * (a_era - 4.1)
            away_exp += 0.35 * (h_era - 4.1)
        if h_ops is not None and a_ops is not None:
            home_exp += 4.0 * (h_ops - 0.720)
            away_exp += 4.0 * (a_ops - 0.720)
        if h_bp is not None and a_bp is not None:
            home_exp += 0.12 * (a_bp - 4.0)
            away_exp += 0.12 * (h_bp - 4.0)

        expected_score_ref = {
            "home_runs_ref": round(max(1.5, min(9.5, home_exp)), 2),
            "away_runs_ref": round(max(1.5, min(9.5, away_exp)), 2),
        }

        features = {
            "starting_pitchers": {
                "home_starter_name": game.get("home_starter_name"),
                "away_starter_name": game.get("away_starter_name"),
                "home_era": h_era,
                "away_era": a_era,
                "home_whip": h_whip,
                "away_whip": a_whip,
                "home_fip": h_fip,
                "away_fip": a_fip,
                "home_k_bb": h_kbb,
                "away_k_bb": a_kbb,
                "logit_contribution": sp_diff,
            },
            "lineup_offense": {
                "home_ops": h_ops,
                "away_ops": a_ops,
                "home_runs_per_game": h_rpg,
                "away_runs_per_game": a_rpg,
                "logit_contribution": lineup_diff,
            },
            "bullpen": {
                "home_bullpen_era": h_bp,
                "away_bullpen_era": a_bp,
                "logit_contribution": bp_diff,
            },
            "home_away_records": {
                "home_win_pct": h_wp,
                "away_win_pct": a_wp,
                "logit_contribution": record_diff,
            },
        }
        return logit, features, present, expected_score_ref, notes
