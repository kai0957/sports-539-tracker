"""Optional live consensus moneyline fetcher using The Odds API (v4).

Activated automatically when the environment variable `ODDS_API_KEY` is set
(e.g., via GitHub Repository Secrets in Actions). Never writes the API key
to logs or JSON outputs.
"""

from __future__ import annotations

import os
import re
import urllib.parse
from statistics import median
from typing import Any

from .common import fetch_json_url

ODDS_API_BASE = "https://api.the-odds-api.com/v4/sports"

SPORT_KEY_MAP = {
    "mlb": "baseball_mlb",
    "nba": "basketball_nba",
    "nhl": "icehockey_nhl",
}

_TEAM_ALIASES = {
    "la clippers": "los angeles clippers",
    "la lakers": "los angeles lakers",
    "ny knicks": "new york knicks",
    "ny rangers": "new york rangers",
    "ny islanders": "new york islanders",
    "ny yankees": "new york yankees",
    "ny mets": "new york mets",
    "st louis blues": "st. louis blues",
    "st louis cardinals": "st. louis cardinals",
    "utah hockey club": "utah mammoth",
}


def normalize_team_name(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (name or "").lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return _TEAM_ALIASES.get(cleaned, cleaned)


def _teams_match(a: str, b: str) -> bool:
    na, nb = normalize_team_name(a), normalize_team_name(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    # Match by trailing nickname (e.g. "celtics" vs "boston celtics") when unique
    return na.split()[-1] == nb.split()[-1] and len(na.split()[-1]) >= 4


def fetch_consensus_moneylines(
    target_name: str,
    *,
    api_key: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch consensus decimal h2h odds from The Odds API when ODDS_API_KEY is configured."""
    key = (api_key if api_key is not None else os.environ.get("ODDS_API_KEY", "")).strip()
    sport_key = SPORT_KEY_MAP.get(target_name.lower())
    if not sport_key:
        return [], {"enabled": False, "status": "unsupported_target"}
    if not key:
        return [], {
            "enabled": False,
            "status": "disabled_no_api_key",
            "note": "未設定 ODDS_API_KEY，略過盤口賠率抓取（設好 GitHub Secret 後即自動啟用）",
        }

    query = urllib.parse.urlencode(
        {
            "apiKey": key,
            "regions": "us",
            "markets": "h2h",
            "oddsFormat": "decimal",
        }
    )
    url = f"{ODDS_API_BASE}/{sport_key}/odds?{query}"
    data, err = fetch_json_url(url, timeout=8.0)
    if err or not isinstance(data, list):
        # Scrub API key from any error string defensively
        safe_err = (err or "Invalid The Odds API response").replace(key, "***")
        return [], {
            "enabled": True,
            "status": "fetch_error",
            "error": safe_err,
        }

    consensus_games: list[dict[str, Any]] = []
    for event in data:
        if not isinstance(event, dict):
            continue
        home_team = str(event.get("home_team") or "")
        away_team = str(event.get("away_team") or "")
        home_prices: list[float] = []
        away_prices: list[float] = []

        for book in event.get("bookmakers", []):
            for market in book.get("markets", []):
                if market.get("key") != "h2h":
                    continue
                for outcome in market.get("outcomes", []):
                    o_name = str(outcome.get("name") or "")
                    price = outcome.get("price")
                    if not isinstance(price, (int, float)) or price <= 1.0:
                        continue
                    if _teams_match(o_name, home_team):
                        home_prices.append(float(price))
                    elif _teams_match(o_name, away_team):
                        away_prices.append(float(price))

        if home_prices and away_prices:
            consensus_games.append(
                {
                    "home_team": home_team,
                    "away_team": away_team,
                    "home_odds": round(float(median(home_prices)), 4),
                    "away_odds": round(float(median(away_prices)), 4),
                    "bookmaker_count": min(len(home_prices), len(away_prices)),
                }
            )

    return consensus_games, {
        "enabled": True,
        "status": "ok",
        "matched_events": len(consensus_games),
    }


def attach_odds_to_games(
    games: list[dict[str, Any]],
    odds_events: list[dict[str, Any]],
) -> int:
    """In-place match consensus odds onto game dicts by home/away team name."""
    attached = 0
    for game in games:
        if game.get("home_odds") is not None and game.get("away_odds") is not None:
            continue
        g_home = str(game.get("home_team") or "")
        g_away = str(game.get("away_team") or "")
        for ev in odds_events:
            if _teams_match(g_home, ev["home_team"]) and _teams_match(g_away, ev["away_team"]):
                game["home_odds"] = ev["home_odds"]
                game["away_odds"] = ev["away_odds"]
                game["odds_bookmaker_count"] = ev.get("bookmaker_count")
                attached += 1
                break
    return attached
