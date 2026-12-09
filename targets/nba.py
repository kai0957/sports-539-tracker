"""NBA pure-data winner-accuracy baseline evaluator with live ESPN auto-fetch + optional The Odds API.

Key feature focus (inspired by `NBA-Betting` & `sportsai`):
- Offense / defense / pace ratings (OffRtg, DefRtg, Pace) [critical]
- Back-to-back (B2B) & rest days differential [critical]
- Injury status impact (live ESPN injury report or manual points impact) [critical]
- Home / away win records [supporting]
- Market odds no-vig edge (via ODDS_API_KEY) [supporting]

Primary KPI: winner_accuracy (straight-up game winner).
Expected points are strictly stored under `expected_score_ref` as a reference field.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .base_sport import BaseSportEvaluator
from .common import fetch_json_url
from .odds_feed import attach_odds_to_games, fetch_consensus_moneylines

ESPN_NBA_SCOREBOARD_API = (
    "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
)
ESPN_NBA_STANDINGS_API = (
    "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings"
)
ESPN_NBA_INJURIES_API = (
    "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
)
ESPN_NBA_TEAM_STATS_API = (
    "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team_id}/statistics"
)

_INJURY_STATUS_WEIGHTS = {
    "out": -2.2,
    "suspension": -2.2,
    "doubtful": -1.4,
    "questionable": -0.5,
    "day-to-day": -0.5,
}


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


def _parse_espn_record_pct(competitor: dict[str, Any]) -> float | None:
    for rec in competitor.get("records", []):
        if rec.get("type") in ("total", "overall") or rec.get("name") == "overall":
            summary = str(rec.get("summary") or "")
            if "-" in summary:
                parts = summary.split("-")
                if len(parts) >= 2:
                    try:
                        w, l = int(parts[0]), int(parts[1])
                        if w + l > 0:
                            return round(w / (w + l), 4)
                    except ValueError:
                        return None
    return None


def _fetch_espn_standings_map() -> dict[str, dict[str, float | None]]:
    """Fetch all 30 NBA teams' win%, avgPointsFor, avgPointsAgainst keyed by ESPN team id."""
    data, _ = fetch_json_url(ESPN_NBA_STANDINGS_API, timeout=8.0)
    result: dict[str, dict[str, float | None]] = {}
    if not isinstance(data, dict):
        return result
    for conf in data.get("children", []):
        entries = ((conf.get("standings") or {}).get("entries")) or []
        for entry in entries:
            tid = str((entry.get("team") or {}).get("id") or "")
            if not tid:
                continue
            stats_map = {
                s.get("name"): _num(s.get("value"))
                for s in entry.get("stats", [])
                if isinstance(s, dict)
            }
            result[tid] = {
                "win_pct": stats_map.get("winPercent"),
                "ppg_for": stats_map.get("avgPointsFor"),
                "ppg_against": stats_map.get("avgPointsAgainst"),
            }
    return result


def _fetch_espn_team_pace(team_id: str) -> float | None:
    """Estimate team possessions/game (pace) = FGA + 0.44*FTA - OREB + TOV from ESPN stats."""
    data, _ = fetch_json_url(ESPN_NBA_TEAM_STATS_API.format(team_id=team_id), timeout=6.0)
    if not isinstance(data, dict):
        return None
    cats = ((data.get("results") or {}).get("stats") or {}).get("categories") or []
    vals: dict[str, float] = {}
    for cat in cats:
        for st in cat.get("stats", []):
            name = st.get("name")
            v = _num(st.get("value"))
            if name in (
                "avgFieldGoalsAttempted",
                "avgFreeThrowsAttempted",
                "avgOffensiveRebounds",
                "avgTurnovers",
            ) and v is not None:
                vals[name] = v
    if len(vals) < 4:
        return None
    pace = (
        vals["avgFieldGoalsAttempted"]
        + 0.44 * vals["avgFreeThrowsAttempted"]
        - vals["avgOffensiveRebounds"]
        + vals["avgTurnovers"]
    )
    return round(pace, 2) if 80.0 <= pace <= 120.0 else None


def _fetch_espn_injuries_map() -> tuple[dict[str, dict[str, Any]], bool]:
    """Fetch live NBA injuries across all teams. Returns (by_team_name_lower, feed_ok)."""
    data, err = fetch_json_url(ESPN_NBA_INJURIES_API, timeout=8.0)
    if err or not isinstance(data, dict) or not isinstance(data.get("injuries"), list):
        return {}, False

    by_team: dict[str, dict[str, Any]] = {}
    for team_block in data.get("injuries", []):
        t_name = str(team_block.get("displayName") or "").strip().lower()
        if not t_name:
            continue
        impact = 0.0
        notes: list[str] = []
        for item in team_block.get("injuries", []):
            status_raw = str(item.get("status") or "").strip()
            weight = _INJURY_STATUS_WEIGHTS.get(status_raw.lower(), 0.0)
            if weight < 0:
                impact += weight
                athlete = (item.get("athlete") or {}).get("displayName") or "Unknown"
                notes.append(f"{athlete} ({status_raw})")
        by_team[t_name] = {
            "impact": round(max(-8.0, impact), 2),
            "notes": ", ".join(notes[:5]) if notes else "無傷兵通報",
        }
    return by_team, True


def _fetch_recent_nba_schedule_context(
    target_date: str, lookback_days: int = 3
) -> tuple[dict[str, int], dict[str, dict[str, Any]]]:
    """Scan past `lookback_days` ESPN scoreboards to compute rest_days & auto-settle finished games."""
    last_played_days_ago: dict[str, int] = {}
    settled_outcomes: dict[str, dict[str, Any]] = {}
    try:
        base_dt = datetime.strptime(target_date, "%Y-%m-%d")
    except ValueError:
        return last_played_days_ago, settled_outcomes

    for delta in range(1, lookback_days + 1):
        d_str = (base_dt - timedelta(days=delta)).strftime("%Y%m%d")
        data, _ = fetch_json_url(f"{ESPN_NBA_SCOREBOARD_API}?dates={d_str}", timeout=6.0)
        if not isinstance(data, dict):
            continue
        for ev in data.get("events", []):
            comps = ev.get("competitions", [])
            if not comps:
                continue
            comp = comps[0]
            competitors = comp.get("competitors", [])
            home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
            away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
            for c in (home_c, away_c):
                if c:
                    tid = str((c.get("team") or {}).get("id") or "")
                    if tid and tid not in last_played_days_ago:
                        last_played_days_ago[tid] = delta
            if delta <= 2 and home_c and away_c:
                done = bool(((comp.get("status") or {}).get("type") or {}).get("completed"))
                if done:
                    hs = _num(home_c.get("score"))
                    as_ = _num(away_c.get("score"))
                    if hs is not None and as_ is not None and hs != as_:
                        settled_outcomes[f"nba-{ev.get('id')}"] = {
                            "winner": "home" if hs > as_ else "away",
                            "home_score": int(hs),
                            "away_score": int(as_),
                        }
    return last_played_days_ago, settled_outcomes


class NBAEvaluator(BaseSportEvaluator):
    target_name = "nba"
    league_label = "NBA"
    reference_inspirations = [
        "NBA-Betting (攻防效率 NetRtg、節奏 Pace、背靠背 B2B 與休息天數)",
        "sportsai (統一純數據基準評估介面)",
        "Smarkets_Sports_Quant_Trading (去水公平機率與邊際優勢)",
        "odds-tools (隱含勝率校準)",
    ]
    required_feature_groups = [
        "off_def_pace_ratings",
        "rest_and_b2b",
        "injury_status",
        "home_away_records",
        "market_odds",
    ]
    # Research-validated: missing injury status in NBA is a critical blind spot -> force 1 star
    critical_feature_groups = [
        "off_def_pace_ratings",
        "rest_and_b2b",
        "injury_status",
    ]
    # NBA historical home court advantage ~57.5% -> logit ≈ 0.30
    home_advantage_logit = 0.30
    # Shrink correlated ratings/records/rest sum for realistic NBA calibration (~0.15..0.88)
    logit_scale = 0.50

    def fetch_live_games(
        self, target_date: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        date_compact = target_date.replace("-", "")
        url = f"{ESPN_NBA_SCOREBOARD_API}?dates={date_compact}"
        data, err = fetch_json_url(url, timeout=8.0)
        if err or not isinstance(data, dict):
            return [], {"source": ESPN_NBA_SCOREBOARD_API, "error": err or "Invalid NBA API payload"}

        events = data.get("events", [])
        last_played_map, settled_outcomes = _fetch_recent_nba_schedule_context(target_date, lookback_days=3)

        if not events:
            return [], {
                "source": ESPN_NBA_SCOREBOARD_API,
                "error": "當日 NBA 無排定賽事",
                "settled_outcomes": settled_outcomes,
            }

        standings_map = _fetch_espn_standings_map()
        injuries_map, injury_feed_ok = _fetch_espn_injuries_map()
        pace_cache: dict[str, float | None] = {}

        def _get_pace(tid: str) -> float | None:
            if not tid:
                return None
            if tid not in pace_cache:
                pace_cache[tid] = _fetch_espn_team_pace(tid)
            return pace_cache[tid]

        games: list[dict[str, Any]] = []
        for event in events:
            comps = event.get("competitions", [])
            if not comps:
                continue
            comp = comps[0]
            competitors = comp.get("competitors", [])
            home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
            away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
            if not home_c or not away_c:
                continue

            home_t = home_c.get("team") or {}
            away_t = away_c.get("team") or {}
            home_tid = str(home_t.get("id") or "")
            away_tid = str(away_t.get("id") or "")
            home_team = home_t.get("displayName") or "UNKNOWN_HOME"
            away_team = away_t.get("displayName") or "UNKNOWN_AWAY"

            h_st = standings_map.get(home_tid, {})
            a_st = standings_map.get(away_tid, {})
            h_pace = _get_pace(home_tid)
            a_pace = _get_pace(away_tid)

            h_off = (
                round(100.0 * h_st["ppg_for"] / h_pace, 2)
                if (h_st.get("ppg_for") is not None and h_pace)
                else None
            )
            h_def = (
                round(100.0 * h_st["ppg_against"] / h_pace, 2)
                if (h_st.get("ppg_against") is not None and h_pace)
                else None
            )
            a_off = (
                round(100.0 * a_st["ppg_for"] / a_pace, 2)
                if (a_st.get("ppg_for") is not None and a_pace)
                else None
            )
            a_def = (
                round(100.0 * a_st["ppg_against"] / a_pace, 2)
                if (a_st.get("ppg_against") is not None and a_pace)
                else None
            )

            # Rest days = (days since last game) - 1; 0 rest days = back-to-back
            h_delta = last_played_map.get(home_tid)
            a_delta = last_played_map.get(away_tid)
            h_rest = (h_delta - 1) if h_delta is not None else 3
            a_rest = (a_delta - 1) if a_delta is not None else 3
            h_b2b = h_rest == 0
            a_b2b = a_rest == 0

            # Injury feed: if feed succeeded and team isn't listed -> 0.0 (confirmed no listed injuries)
            if injury_feed_ok:
                h_inj_info = injuries_map.get(home_team.lower(), {"impact": 0.0, "notes": "無傷兵通報"})
                a_inj_info = injuries_map.get(away_team.lower(), {"impact": 0.0, "notes": "無傷兵通報"})
                h_inj = h_inj_info["impact"]
                a_inj = a_inj_info["impact"]
                h_inj_notes = h_inj_info["notes"]
                a_inj_notes = a_inj_info["notes"]
            else:
                h_inj = a_inj = None
                h_inj_notes = a_inj_notes = None

            status_done = bool(((comp.get("status") or {}).get("type") or {}).get("completed"))
            actual_winner = None
            actual_h_score = None
            actual_a_score = None
            if status_done:
                h_sc = _num(home_c.get("score"))
                a_sc = _num(away_c.get("score"))
                if h_sc is not None and a_sc is not None and h_sc != a_sc:
                    actual_winner = "home" if h_sc > a_sc else "away"
                    actual_h_score = int(h_sc)
                    actual_a_score = int(a_sc)

            games.append(
                {
                    "game_id": f"nba-{event.get('id')}",
                    "game_date": target_date,
                    "home_team": home_team,
                    "away_team": away_team,
                    "home_win_pct": h_st.get("win_pct") or _parse_espn_record_pct(home_c),
                    "away_win_pct": a_st.get("win_pct") or _parse_espn_record_pct(away_c),
                    "home_off_rtg": h_off,
                    "home_def_rtg": h_def,
                    "away_off_rtg": a_off,
                    "away_def_rtg": a_def,
                    "home_pace": h_pace,
                    "away_pace": a_pace,
                    "home_rest_days": h_rest,
                    "away_rest_days": a_rest,
                    "home_is_b2b": h_b2b,
                    "away_is_b2b": a_b2b,
                    "home_injury_impact": h_inj,
                    "away_injury_impact": a_inj,
                    "home_injury_notes": h_inj_notes,
                    "away_injury_notes": a_inj_notes,
                    "actual_winner": actual_winner,
                    "actual_home_score": actual_h_score,
                    "actual_away_score": actual_a_score,
                }
            )

        odds_events, odds_meta = fetch_consensus_moneylines("nba")
        odds_matched = attach_odds_to_games(games, odds_events) if odds_events else 0

        return games, {
            "source": ESPN_NBA_SCOREBOARD_API,
            "enriched_sources": [
                "espn_nba_standings",
                "espn_nba_team_statistics_pace",
                "espn_nba_3day_schedule_b2b",
                "espn_nba_injuries" if injury_feed_ok else "espn_nba_injuries_unavailable",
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

        # 1. Offense / Defense / Pace ratings
        h_off = _num(game.get("home_off_rtg"))
        h_def = _num(game.get("home_def_rtg"))
        a_off = _num(game.get("away_off_rtg"))
        a_def = _num(game.get("away_def_rtg"))
        h_pace = _num(game.get("home_pace"))
        a_pace = _num(game.get("away_pace"))
        rtg_contrib = None
        net_diff = None
        if None not in (h_off, h_def, a_off, a_def, h_pace, a_pace):
            present.append("off_def_pace_ratings")
            home_net = h_off - h_def
            away_net = a_off - a_def
            net_diff = round(home_net - away_net, 2)
            rtg_contrib = round(net_diff * 0.115, 4)
            logit += rtg_contrib
            notes.append(f"攻防淨效率差 {net_diff:+.1f}（平均節奏 {(h_pace + a_pace) / 2:.1f}）")

        # 2. Back-to-back & rest days
        h_rest = _num(game.get("home_rest_days"))
        a_rest = _num(game.get("away_rest_days"))
        h_b2b = _bool_or_none(game.get("home_is_b2b"))
        a_b2b = _bool_or_none(game.get("away_is_b2b"))
        rest_contrib = None
        if h_rest is not None and a_rest is not None and h_b2b is not None and a_b2b is not None:
            present.append("rest_and_b2b")
            b2b_edge = (0.30 if a_b2b else 0.0) - (0.30 if h_b2b else 0.0)
            rest_edge = max(-2.0, min(2.0, h_rest - a_rest)) * 0.08
            rest_contrib = round(b2b_edge + rest_edge, 4)
            logit += rest_contrib
            notes.append(
                f"體能/背靠背修正 {rest_contrib:+.2f}（主休 {int(h_rest)} 天 B2B={h_b2b} vs 客休 {int(a_rest)} 天 B2B={a_b2b}）"
            )

        # 3. Injury status (negative number = points lost by team, 0.0 = confirmed healthy)
        h_inj = _num(game.get("home_injury_impact"))
        a_inj = _num(game.get("away_injury_impact"))
        inj_contrib = None
        if h_inj is not None and a_inj is not None:
            present.append("injury_status")
            inj_diff = h_inj - a_inj
            inj_contrib = round(inj_diff * 0.10, 4)
            logit += inj_contrib
            notes.append(f"傷兵影響淨差 {inj_diff:+.1f} 分")

        # 4. Home / away win records
        h_wp = _num(game.get("home_win_pct"))
        a_wp = _num(game.get("away_win_pct"))
        rec_contrib = None
        if h_wp is not None and a_wp is not None:
            present.append("home_away_records")
            rec_contrib = round((h_wp - a_wp) * 0.90, 4)
            logit += rec_contrib

        # Reference-only expected score
        avg_pace = (h_pace + a_pace) / 2.0 if (h_pace is not None and a_pace is not None) else 99.0
        if None not in (h_off, h_def, a_off, a_def):
            home_pts = avg_pace * ((h_off + a_def) / 200.0) + 1.5
            away_pts = avg_pace * ((a_off + h_def) / 200.0) - 1.5
        else:
            home_pts, away_pts = 113.5, 111.0
        if h_b2b:
            home_pts -= 2.2
        if a_b2b:
            away_pts -= 2.2
        if h_inj is not None:
            home_pts += h_inj * 0.6
        if a_inj is not None:
            away_pts += a_inj * 0.6

        expected_score_ref = {
            "home_points_ref": round(max(85.0, min(145.0, home_pts)), 1),
            "away_points_ref": round(max(85.0, min(145.0, away_pts)), 1),
            "projected_pace_ref": round(avg_pace, 1),
        }

        features = {
            "off_def_pace_ratings": {
                "home_off_rtg": h_off,
                "home_def_rtg": h_def,
                "away_off_rtg": a_off,
                "away_def_rtg": a_def,
                "home_pace": h_pace,
                "away_pace": a_pace,
                "net_rating_diff": net_diff,
                "logit_contribution": rtg_contrib,
            },
            "rest_and_b2b": {
                "home_rest_days": h_rest,
                "away_rest_days": a_rest,
                "home_is_b2b": h_b2b,
                "away_is_b2b": a_b2b,
                "logit_contribution": rest_contrib,
            },
            "injury_status": {
                "home_injury_impact": h_inj,
                "away_injury_impact": a_inj,
                "home_injury_notes": game.get("home_injury_notes"),
                "away_injury_notes": game.get("away_injury_notes"),
                "logit_contribution": inj_contrib,
            },
            "home_away_records": {
                "home_win_pct": h_wp,
                "away_win_pct": a_wp,
                "logit_contribution": rec_contrib,
            },
        }
        return logit, features, present, expected_score_ref, notes
