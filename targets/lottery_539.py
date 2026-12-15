"""Taiwan Daily 539 (今彩539) pure-data statistical baseline, normal filter, wheeling, and prize reconciliation.

Core 5 statistical dimensions:
1. Hot/cold frequency across recent 20 / 50 / 100 draws.
2. Current omission (gap since last hit) and historical maximum omission.
3. Odd/even ratio normal filter (3:2 or 2:3).
4. Big/small ratio normal filter (3:2 or 2:3; Small = 1..19, Big = 20..39).
5. Sum range normal filter (75..125).

Includes:
- Normal-distribution filtering + greedy coverage wheeling (縮水選號).
- Walk-forward historical hit distribution (0..5 hits, >=2 hits rate, >=3 hits rate) + recent draw-by-draw checks.
- Live `prediction_history` persistence & automatic prize reconciliation against newly drawn official results.
- Strict confidence downgrade: `insufficient_data` + 1 star ("★☆☆☆☆") whenever historical
  draws are absent or below the minimum 20-draw baseline.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import replace as _dc_replace
from datetime import date, datetime, time, timedelta
from itertools import combinations
from math import comb
from pathlib import Path
from typing import Any

from .common import (
    DATA_STATUS_INSUFFICIENT,
    DATA_STATUS_STALE,
    TAIPEI_TZ,
    assess_confidence,
    fetch_json_url,
    fetch_text_url,
    format_stars,
    load_json_file,
    now_taipei_iso,
    now_utc_iso,
    save_json_file,
    today_taipei_str,
)

BALL_MIN = 1
BALL_MAX = 39
DRAW_SIZE = 5
SMALL_MAX = 19  # 1..19 small, 20..39 big
SUM_MIN = 75
SUM_MAX = 125
VALID_ODD_COUNTS = {2, 3}  # 2:3 or 3:2
VALID_BIG_COUNTS = {2, 3}  # 2:3 or 3:2

REQUIRED_539_FIELDS = [
    "historical_draws",
    "window_20_draws",
    "window_50_draws",
    "window_100_draws",
    "omission_history",
]
CRITICAL_539_FIELDS = [
    "historical_draws",
    "window_20_draws",
    "omission_history",
]

TAIWAN_LOTTERY_539_API = (
    "https://api.taiwanlottery.com/TLCAPIWeB/Lottery/Daily539Result"
)
# Backup source (verified 2026-12-11): top-lottery.com per-period pages, e.g.
# https://top-lottery.com/open/539/115000298 — meta description carries
# "今彩539第 115000298 期於 2026 年 12 月 10 日（四） 開獎，獎號為 02、14、30、32、39。"
TOP_LOTTERY_539_URL = "https://top-lottery.com/open/539/{period}"
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.taiwanlottery.com/",
}
# Official 539 fixed prizes (NT$) by matched balls: 2->50, 3->300, 4->20000, 5->8000000.
PRIZE_539 = {2: 50, 3: 300, 4: 20000, 5: 8000000}
TICKET_COST_539 = 50

# 今彩539：週一至週六 20:30 開獎、週日休市（Asia/Taipei）。
# 來源：台彩開獎時間頁 https://www.taiwanlottery.com/run_lottery/schedule
# （2026-12-15 查證）。國定假日停開無法只靠星期推得，見 assess_539_freshness：
# 缺一期先 partial＋警告照常輸出，缺兩期以上才 stale。
DRAW_539_TIME_TAIPEI = time(20, 30)
DRAW_539_WEEKDAYS = {0, 1, 2, 3, 4, 5}  # datetime.weekday(): Mon=0 .. Sat=5, Sun=6


def _as_taipei_datetime(value: datetime) -> datetime:
    """Naive datetimes are treated as Asia/Taipei; aware ones are converted."""
    if value.tzinfo is None:
        return value.replace(tzinfo=TAIPEI_TZ)
    return value.astimezone(TAIPEI_TZ)


def _evaluation_datetime(run_date: str, now: datetime | None = None) -> datetime:
    """Datetime used for freshness checks.

    Tests / callers may inject ``now`` directly. Otherwise combine the
    requested ``run_date`` with the current Taipei time of day, so an
    explicit ``--date`` is judged against that date rather than silently
    against today.
    """
    if now is not None:
        return _as_taipei_datetime(now)
    current = datetime.now(TAIPEI_TZ)
    try:
        return datetime.combine(
            date.fromisoformat(run_date), current.timetz().replace(tzinfo=None), TAIPEI_TZ
        )
    except ValueError:
        return current


def expected_latest_539_draw_date(now: datetime) -> date:
    """Latest 539 draw date that should exist at ``now`` (Asia/Taipei).

    Mon-Sat draw at 20:30, Sunday closed: before 20:30 the expected draw is
    the previous scheduled draw day; at/after 20:30 on a draw day it is today.
    """
    local = _as_taipei_datetime(now)
    candidate = local.date()
    if candidate.weekday() not in DRAW_539_WEEKDAYS or local.time() < DRAW_539_TIME_TAIPEI:
        candidate -= timedelta(days=1)
        while candidate.weekday() not in DRAW_539_WEEKDAYS:
            candidate -= timedelta(days=1)
    return candidate


def assess_539_freshness(
    latest_draw_date: str | date | None, now: datetime
) -> dict[str, Any]:
    """Judge cached/fetched 539 data against the scheduled draw calendar.

    Returns a JSON-ready dict. ``freshness_status`` is ``current`` when the
    latest draw is at least the expected one, ``partial`` when exactly one
    scheduled draw is missing (this is also what a public-holiday closure
    looks like, so the data is still delivered with a warning), ``stale``
    when two or more scheduled draws are missing, and ``unknown`` when there
    is no usable latest date.
    """
    expected = expected_latest_539_draw_date(now)
    latest: date | None
    if isinstance(latest_draw_date, date):
        latest = latest_draw_date
    else:
        try:
            latest = date.fromisoformat(str(latest_draw_date or ""))
        except ValueError:
            latest = None

    if latest is None:
        return {
            "freshness_status": "unknown",
            "expected_latest_draw_date": expected.isoformat(),
            "latest_draw_date": None,
            "missing_draws": None,
            "is_stale": False,
            "warning": None,
        }

    missing = 0
    cursor = latest + timedelta(days=1)
    while cursor <= expected:
        if cursor.weekday() in DRAW_539_WEEKDAYS:
            missing += 1
        cursor += timedelta(days=1)

    if missing == 0:
        status, warning = "current", None
    elif missing == 1:
        status = "partial"
        warning = (
            f"539 最新開獎 {latest.isoformat()}，比應有最新開獎 {expected.isoformat()} "
            "缺一期（可能是假日停開、開獎結果尚未上架或來源延遲）；標 partial 照常輸出"
        )
    else:
        status = "stale"
        warning = (
            f"539 最新開獎 {latest.isoformat()}，比應有最新開獎 {expected.isoformat()} "
            f"缺 {missing} 期，資料已過期（stale）"
        )
    return {
        "freshness_status": status,
        "expected_latest_draw_date": expected.isoformat(),
        "latest_draw_date": latest.isoformat(),
        "missing_draws": missing,
        "is_stale": status == "stale",
        "warning": warning,
    }


def classify_539_prize(hit_count: int) -> str:
    """Map matched ball count (0..5) to official Taiwan Daily 539 prize tier."""
    if hit_count >= 5:
        return "頭獎 (5碼)"
    if hit_count == 4:
        return "貳獎 (4碼)"
    if hit_count == 3:
        return "參獎 (3碼)"
    if hit_count == 2:
        return "肆獎 (2碼)"
    return "未中獎"


def _normalize_draw(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalize a single 539 draw record."""
    nums_raw = raw.get("numbers")
    if not isinstance(nums_raw, list):
        return None
    nums: list[int] = []
    for x in nums_raw:
        try:
            v = int(x)
        except (TypeError, ValueError):
            return None
        if BALL_MIN <= v <= BALL_MAX and v not in nums:
            nums.append(v)
    if len(nums) != DRAW_SIZE:
        return None
    nums.sort()
    period = str(raw.get("period") or raw.get("draw_id") or "")
    draw_date = str(raw.get("draw_date") or raw.get("date") or "")
    if not period and not draw_date:
        return None
    if not period:
        period = draw_date
    return {
        "period": period,
        "draw_date": draw_date,
        "numbers": nums,
    }


def _dedup_sort_draws(draws: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    for raw in draws:
        norm = _normalize_draw(raw)
        if norm is not None:
            by_key[norm["period"]] = norm
    return sorted(
        by_key.values(),
        key=lambda d: (str(d.get("draw_date", "")), str(d.get("period", ""))),
    )



def _random_539_baseline() -> dict[str, Any]:
    """Hypergeometric random-selection baseline for 5/39 pick-5 (no skill).

    P(exactly k matches) = C(5,k) * C(34,5-k) / C(39,5).
    Best-of-5 tickets >=2 = 1 - (1 - P(>=2))^5 (independent tickets).
    Expected payout per ticket = sum_k P(k) * prize(k).
    """
    total = comb(39, 5)

    def p_exact(k: int) -> float:
        return comb(5, k) * comb(34, 5 - k) / total

    p_ge2 = sum(p_exact(k) for k in range(2, 6))
    p_ge3 = sum(p_exact(k) for k in range(3, 6))
    expected_payout = round(sum(p_exact(k) * PRIZE_539.get(k, 0) for k in range(6)), 2)
    return {
        "method": "hypergeometric_random_baseline_5_of_39",
        "single_ticket_ge_2_rate": round(p_ge2, 4),
        "single_ticket_ge_3_rate": round(p_ge3, 4),
        "best_of_5_ge_2_rate": round(1.0 - (1.0 - p_ge2) ** 5, 4),
        "expected_payout_per_ticket_twd": expected_payout,
        "ticket_cost_twd": TICKET_COST_539,
        "expected_return_rate": round(expected_payout / TICKET_COST_539, 4),
        "note": "隨機選號期望值：單注 >=2 碼約 11.4%、>=3 碼約 1.0%；5 注最佳 >=2 碼約 45.4%。若回測低於此基準，代表選號方法未優於隨機。",
    }


def _parse_top_lottery_page(html_text: str, period: str) -> dict[str, Any] | None:
    """Parse one top-lottery.com 539 period page via its meta description."""
    m = re.search(
        r"今彩539第\s*"
        + re.escape(period)
        + r"\s*期於\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日[^>]*?獎號為\s*([0-9]{2}(?:[、，,\s]+[0-9]{2}){4})",
        html_text,
    )
    if m is None:
        return None
    nums = [int(x) for x in re.findall(r"\d{2}", m.group(4))]
    if len(nums) != DRAW_SIZE:
        return None
    return {
        "period": period,
        "draw_date": f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}",
        "numbers": sorted(nums),
    }


def _fetch_top_lottery_draws(latest_cached_period: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Backup fetch: walk forward from the cached latest period on top-lottery.com.

    Stops at the first period page that 404s / fails to parse (not yet drawn).
    Only recent draws are fetched here; the 5-month history lives in the cache.

    The meta also names that first unavailable period. On its own a missing /
    unparsable next page cannot tell "not drawn yet" from "source broken";
    the caller decides with the draw calendar (see ``assess_539_freshness``).
    """
    if not latest_cached_period or not str(latest_cached_period).isdigit():
        return [], {
            "source": TOP_LOTTERY_539_URL,
            "fetched_count": 0,
            "error": "無快取期別可推算備援起始期",
            "next_period_unavailable": False,
            "unavailable_period": None,
        }
    collected: list[dict[str, Any]] = []
    errors: list[str] = []
    unavailable_period: str | None = None
    start = int(latest_cached_period)
    for period_int in range(start + 1, start + 15):
        period = str(period_int)
        html_text, err = fetch_text_url(TOP_LOTTERY_539_URL.format(period=period), timeout=8.0)
        if err or html_text is None:
            # Transient hiccup (e.g. IncompleteRead): retry once before giving up.
            html_text, err = fetch_text_url(TOP_LOTTERY_539_URL.format(period=period), timeout=8.0)
        if err or html_text is None:
            # First missing period = not drawn yet (or source down); stop probing.
            errors.append(f"{period}: {err}")
            unavailable_period = period
            break
        norm = _parse_top_lottery_page(html_text, period)
        if norm is None:
            # top-lottery serves a page for the next period before the draw,
            # just without the result in its meta description.
            errors.append(f"{period}: 備援頁面解析失敗")
            unavailable_period = period
            break
        collected.append(norm)
    return _dedup_sort_draws(collected), {
        "source": TOP_LOTTERY_539_URL,
        "fetched_count": len(collected),
        "error": "; ".join(errors) if errors and not collected else None,
        "warnings": errors if errors and collected else [],
        "next_period_unavailable": unavailable_period is not None,
        "unavailable_period": unavailable_period,
    }



def _fetch_top_lottery_backfill(earliest_cached_period: str | None, needed: int) -> list[dict[str, Any]]:
    """往前補抓舊期別（top-lottery 逐期頁），直到補滿 needed 期或失敗。

    2026-12-12 驗證可回溯至 115000100（2026-04-23），與快取連續銜接；
    已知期別核對：115000298=02,14,30,32,39；115000299=28,29,31,36,37。
    每期失敗重試一次，連續失敗即停，不編造資料。
    """
    if not earliest_cached_period or not str(earliest_cached_period).isdigit() or needed <= 0:
        return []
    collected: list[dict[str, Any]] = []
    start = int(earliest_cached_period)
    for period_int in range(start - 1, start - 1 - min(needed, 150), -1):
        period = str(period_int)
        norm = None
        for _ in range(2):
            html_text, err = fetch_text_url(TOP_LOTTERY_539_URL.format(period=period), timeout=8.0)
            if html_text:
                norm = _parse_top_lottery_page(html_text, period)
                if norm:
                    break
        if norm is None:
            break
        collected.append(norm)
    return _dedup_sort_draws(collected)


def fetch_taiwan_539_draws(
    target_date: str,
    latest_cached_period: str | None = None,
    *,
    latest_cached_draw_date: str | None = None,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch 539 draws: official API first (browser-like headers), top-lottery.com backup.

    Returns (draws, meta) where meta always carries `live_fetch_failed` and
    `no_new_draw_yet`. When neither source returns a new draw but the cache
    already holds the latest draw the calendar says should exist (before
    20:30, or Sunday), that is `no_new_draw_yet`, NOT a fetch failure: the
    backup simply has no result page for a period that has not been drawn.
    Source errors are kept in `warnings` so they stay visible without
    blocking delivery.
    """
    year_month = target_date[:7] if len(target_date) >= 7 else today_taipei_str()[:7]
    try:
        year = int(year_month[:4])
        month = int(year_month[5:7])
    except ValueError:
        now_s = today_taipei_str()
        year, month = int(now_s[:4]), int(now_s[5:7])

    collected: list[dict[str, Any]] = []
    errors: list[str] = []

    for offset in range(5):
        m = month - offset
        y = year
        while m <= 0:
            m += 12
            y -= 1
        ym = f"{y:04d}-{m:02d}"
        url = f"{TAIWAN_LOTTERY_539_API}?period&month={ym}&pageSize=50"
        data, err = fetch_json_url(url, timeout=6.0, headers=BROWSER_HEADERS)
        if err:
            errors.append(f"{ym}: {err}")
            if "Network error" in err or "timed out" in err:
                break
            continue

        content = (data or {}).get("content", {}) if isinstance(data, dict) else {}
        items = content.get("daily539Res", []) if isinstance(content, dict) else []
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            nums = item.get("drawNumberSize") or item.get("drawNumberAppear")
            period = item.get("period")
            l_date = str(item.get("lotteryDate") or "")[:10]
            norm = _normalize_draw(
                {"period": str(period or l_date), "draw_date": l_date, "numbers": nums}
            )
            if norm is not None:
                collected.append(norm)

    deduped = _dedup_sort_draws(collected)
    if deduped:
        return deduped, {
            "source": TAIWAN_LOTTERY_539_API,
            "fetched_count": len(deduped),
            "error": None,
            "warnings": errors,
            "live_fetch_failed": False,
            "no_new_draw_yet": False,
            "backup_source": None,
        }

    # Primary returned nothing: try the HTML backup source.
    backup_draws, backup_meta = _fetch_top_lottery_draws(latest_cached_period)
    if backup_draws:
        return backup_draws, {
            "source": TOP_LOTTERY_539_URL,
            "fetched_count": len(backup_draws),
            "error": None,
            "warnings": errors + [f"台彩官方 API 失敗，已改用備援來源：{'; '.join(errors)}"],
            "live_fetch_failed": False,
            "no_new_draw_yet": False,
            "backup_source": TOP_LOTTERY_539_URL,
        }
    all_errors = errors + ([backup_meta.get("error")] if backup_meta.get("error") else [])
    freshness = assess_539_freshness(
        latest_cached_draw_date, _evaluation_datetime(target_date, now)
    )
    if freshness["freshness_status"] == "current":
        # Nothing new is due yet (before 20:30 / Sunday closed). The backup
        # having no result for the next period is the expected state, so do
        # not report a fetch failure; keep the source errors as warnings.
        return [], {
            "source": TAIWAN_LOTTERY_539_API,
            "fetched_count": 0,
            "error": None,
            "warnings": all_errors,
            "live_fetch_failed": False,
            "no_new_draw_yet": True,
            "unavailable_period": backup_meta.get("unavailable_period"),
            "backup_source": TOP_LOTTERY_539_URL,
        }
    return [], {
        "source": TAIWAN_LOTTERY_539_API,
        "fetched_count": 0,
        "error": "; ".join(all_errors) if all_errors else "官方與備援來源皆未取回開獎",
        "warnings": [],
        "live_fetch_failed": True,
        "no_new_draw_yet": False,
        "unavailable_period": backup_meta.get("unavailable_period"),
        "backup_source": TOP_LOTTERY_539_URL,
    }


def compute_five_dimensions(draws: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute the 5 core statistical dimensions on chronologically ordered draws."""
    n = len(draws)
    windows = {20: draws[-20:], 50: draws[-50:], 100: draws[-100:]}
    freq: dict[int, dict[int, int]] = {}
    for w_size, w_draws in windows.items():
        c: Counter[int] = Counter()
        for d in w_draws:
            c.update(d["numbers"])
        freq[w_size] = {b: c.get(b, 0) for b in range(BALL_MIN, BALL_MAX + 1)}

    omission: dict[int, dict[str, Any]] = {}
    for ball in range(BALL_MIN, BALL_MAX + 1):
        gaps: list[int] = []
        gap = 0
        seen_once = False
        for d in draws:
            if ball in d["numbers"]:
                gaps.append(gap)
                seen_once = True
                gap = 0
            else:
                gap += 1
        current_omission = gap
        max_omission = max(gaps + [current_omission]) if n > 0 else 0
        avg_omission = round(sum(gaps) / len(gaps), 2) if gaps else float(current_omission)
        rebound_ratio = round(current_omission / max_omission, 4) if max_omission > 0 else 0.0
        omission[ball] = {
            "current_omission": current_omission,
            "max_omission": max_omission,
            "avg_omission": avg_omission,
            "rebound_ratio": rebound_ratio,
        }

    recent_eval = draws[-100:]
    odd_even_counts: Counter[str] = Counter()
    big_small_counts: Counter[str] = Counter()
    sum_in_range = 0
    odd_in_normal = 0
    big_in_normal = 0
    all_normal = 0
    sum_values: list[int] = []

    for d in recent_eval:
        nums = d["numbers"]
        odd_c = sum(1 for x in nums if x % 2 == 1)
        even_c = DRAW_SIZE - odd_c
        big_c = sum(1 for x in nums if x > SMALL_MAX)
        small_c = DRAW_SIZE - big_c
        s_val = sum(nums)
        sum_values.append(s_val)

        odd_even_counts[f"{odd_c}:{even_c}"] += 1
        big_small_counts[f"{big_c}:{small_c}"] += 1

        ok_odd = odd_c in VALID_ODD_COUNTS
        ok_big = big_c in VALID_BIG_COUNTS
        ok_sum = SUM_MIN <= s_val <= SUM_MAX
        if ok_odd:
            odd_in_normal += 1
        if ok_big:
            big_in_normal += 1
        if ok_sum:
            sum_in_range += 1
        if ok_odd and ok_big and ok_sum:
            all_normal += 1

    eval_n = len(recent_eval)
    w20_n = max(1, len(windows[20]))
    w50_n = max(1, len(windows[50]))
    w100_n = max(1, len(windows[100]))
    ball_scores: dict[int, float] = {}
    for ball in range(BALL_MIN, BALL_MAX + 1):
        r20 = freq[20][ball] / w20_n
        r50 = freq[50][ball] / w50_n
        r100 = freq[100][ball] / w100_n
        heat_rate = 0.45 * r20 + 0.35 * r50 + 0.20 * r100
        om = omission[ball]
        rebound_bonus = 0.08 * min(1.0, om["rebound_ratio"])
        ball_scores[ball] = round(heat_rate + rebound_bonus, 5)

    ranked_by_heat = sorted(
        range(BALL_MIN, BALL_MAX + 1),
        key=lambda b: (freq[20][b], freq[50][b], freq[100][b], -b),
        reverse=True,
    )
    ranked_by_omission = sorted(
        range(BALL_MIN, BALL_MAX + 1),
        key=lambda b: (omission[b]["current_omission"], omission[b]["rebound_ratio"], -b),
        reverse=True,
    )

    return {
        "total_draws": n,
        "window_counts": {
            "last_20": len(windows[20]),
            "last_50": len(windows[50]),
            "last_100": len(windows[100]),
        },
        "hot_cold_frequency": {
            "top_hot_10": [
                {
                    "ball": b,
                    "freq_20": freq[20][b],
                    "freq_50": freq[50][b],
                    "freq_100": freq[100][b],
                    "composite_score": ball_scores[b],
                }
                for b in ranked_by_heat[:10]
            ],
            "top_cold_10": [
                {
                    "ball": b,
                    "freq_20": freq[20][b],
                    "freq_50": freq[50][b],
                    "freq_100": freq[100][b],
                    "composite_score": ball_scores[b],
                }
                for b in list(reversed(ranked_by_heat))[:10]
            ],
        },
        "omission_analysis": {
            "top_overdue_10": [
                {"ball": b, **omission[b]} for b in ranked_by_omission[:10]
            ],
            "global_max_omission": max(
                (omission[b]["max_omission"] for b in omission), default=0
            ),
        },
        "odd_even_distribution": {
            "target_ratios": ["3:2", "2:3"],
            "counts": dict(sorted(odd_even_counts.items())),
            "normal_ratio_rate": round(odd_in_normal / eval_n, 4) if eval_n else None,
        },
        "big_small_distribution": {
            "split_rule": f"small=1..{SMALL_MAX}, big={SMALL_MAX + 1}..{BALL_MAX}",
            "target_ratios": ["3:2", "2:3"],
            "counts": dict(sorted(big_small_counts.items())),
            "normal_ratio_rate": round(big_in_normal / eval_n, 4) if eval_n else None,
        },
        "sum_distribution": {
            "target_range": [SUM_MIN, SUM_MAX],
            "mean": round(sum(sum_values) / eval_n, 2) if eval_n else None,
            "min": min(sum_values) if sum_values else None,
            "max": max(sum_values) if sum_values else None,
            "in_range_rate": round(sum_in_range / eval_n, 4) if eval_n else None,
        },
        "combined_normal_pass_rate": round(all_normal / eval_n, 4) if eval_n else None,
        "_ball_scores": ball_scores,
        "_omission": omission,
    }


def _passes_normal_filter(combo: tuple[int, ...]) -> tuple[bool, dict[str, Any]]:
    odd_c = sum(1 for x in combo if x % 2 == 1)
    big_c = sum(1 for x in combo if x > SMALL_MAX)
    s_val = sum(combo)
    max_run = 1
    run = 1
    for i in range(1, len(combo)):
        if combo[i] == combo[i - 1] + 1:
            run += 1
            max_run = max(max_run, run)
        else:
            run = 1
    passed = (
        odd_c in VALID_ODD_COUNTS
        and big_c in VALID_BIG_COUNTS
        and SUM_MIN <= s_val <= SUM_MAX
        and max_run <= 3
    )
    return passed, {
        "odd_even": f"{odd_c}:{DRAW_SIZE - odd_c}",
        "big_small": f"{big_c}:{DRAW_SIZE - big_c}",
        "sum": s_val,
        "max_consecutive": max_run,
    }


def generate_filtered_wheeled_picks(
    dims: dict[str, Any],
    *,
    pool_size: int = 10,
    max_tickets: int = 5,
    max_overlap: int = 2,
) -> dict[str, Any]:
    """Build candidate pool, apply 5-dimension normal filter, and wheel-reduce to diverse tickets."""
    ball_scores: dict[int, float] = dims["_ball_scores"]
    omission: dict[int, dict[str, Any]] = dims["_omission"]

    by_composite = sorted(
        range(BALL_MIN, BALL_MAX + 1),
        key=lambda b: (ball_scores[b], -b),
        reverse=True,
    )
    by_rebound = sorted(
        range(BALL_MIN, BALL_MAX + 1),
        key=lambda b: (omission[b]["rebound_ratio"], omission[b]["current_omission"], -b),
        reverse=True,
    )

    pool: list[int] = []
    for b in by_composite[:7]:
        pool.append(b)
    for b in by_rebound:
        if len(pool) >= pool_size:
            break
        if b not in pool:
            pool.append(b)
    for b in by_composite:
        if len(pool) >= pool_size:
            break
        if b not in pool:
            pool.append(b)
    pool.sort()

    raw_combos = list(combinations(pool, DRAW_SIZE))
    filtered: list[tuple[float, tuple[int, ...], dict[str, Any]]] = []
    for combo in raw_combos:
        ok, meta = _passes_normal_filter(combo)
        if not ok:
            continue
        combo_score = round(sum(ball_scores[b] for b in combo), 5)
        filtered.append((combo_score, combo, meta))

    filtered.sort(key=lambda item: (item[0], item[1]), reverse=True)

    selected: list[tuple[float, tuple[int, ...], dict[str, Any]]] = []
    covered_balls: set[int] = set()

    for overlap_limit in (max_overlap, max_overlap + 1):
        if len(selected) >= max_tickets:
            break
        remaining = [c for c in filtered if c not in selected]
        while remaining and len(selected) < max_tickets:
            best_idx = None
            best_key = (-1, -1.0)
            for idx, (score, combo, _meta) in enumerate(remaining):
                if any(len(set(combo) & set(s[1])) > overlap_limit for s in selected):
                    continue
                new_coverage = len(set(combo) - covered_balls)
                rank_key = (new_coverage, score)
                if rank_key > best_key:
                    best_key = rank_key
                    best_idx = idx
            if best_idx is None:
                break
            chosen = remaining.pop(best_idx)
            selected.append(chosen)
            covered_balls.update(chosen[1])

    tickets = [
        {
            "ticket_index": idx + 1,
            "numbers": list(combo),
            "score": score,
            "filter_metrics": meta,
        }
        for idx, (score, combo, meta) in enumerate(selected)
    ]

    return {
        "candidate_pool": pool,
        "raw_combinations": len(raw_combos),
        "filtered_combinations": len(filtered),
        "reduction_rate": round(1.0 - (len(tickets) / len(raw_combos)), 4)
        if raw_combos
        else 0.0,
        "pool_coverage": sorted(covered_balls),
        "pool_coverage_rate": round(len(covered_balls) / len(pool), 4) if pool else 0.0,
        "tickets": tickets,
    }


def _reconcile_tickets_against_draw(
    tickets: list[dict[str, Any]], actual_draw: dict[str, Any]
) -> dict[str, Any]:
    actual_nums = list(actual_draw["numbers"])
    actual_set = set(actual_nums)
    checks: list[dict[str, Any]] = []
    best_hit = 0
    winning_count = 0

    for idx, t in enumerate(tickets, start=1):
        t_nums = list(t.get("numbers", []))
        matched = sorted(set(t_nums) & actual_set)
        hits = len(matched)
        best_hit = max(best_hit, hits)
        if hits >= 2:
            winning_count += 1
        checks.append(
            {
                "ticket_index": t.get("ticket_index", idx),
                "numbers": t_nums,
                "matched_numbers": matched,
                "hit_count": hits,
                "prize_tier": classify_539_prize(hits),
            }
        )

    return {
        "actual_period": actual_draw["period"],
        "actual_draw_date": actual_draw["draw_date"],
        "actual_numbers": actual_nums,
        "best_hit_count": best_hit,
        "best_prize_tier": classify_539_prize(best_hit),
        "winning_tickets_count": winning_count,
        "ticket_checks": checks,
    }


def update_and_reconcile_prediction_history(
    existing_history: list[dict[str, Any]],
    merged_draws: list[dict[str, Any]],
    new_predictions: list[dict[str, Any]],
    *,
    run_date: str,
    top_confidence_stars: int,
    top_stars_label: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Persist issued 5-ticket sets and auto-reconcile each against the next official draw."""
    history: list[dict[str, Any]] = [
        dict(entry) for entry in existing_history if isinstance(entry, dict)
    ]

    # Map base_latest_period -> index in merged_draws so we can find the immediate next draw
    period_to_idx = {str(d["period"]): idx for idx, d in enumerate(merged_draws)}

    # 1. Reconcile any unsettled past entries whenever a strictly newer draw exists
    for entry in history:
        if entry.get("settled") is True:
            continue
        base_period = str(entry.get("base_latest_period") or "")
        next_draw: dict[str, Any] | None = None
        if base_period in period_to_idx:
            pos = period_to_idx[base_period]
            if pos + 1 < len(merged_draws):
                next_draw = merged_draws[pos + 1]
        elif base_period:
            # Fallback lexicographical/period comparison when base_period aged out
            newer = [d for d in merged_draws if str(d["period"]) > base_period]
            if newer:
                next_draw = newer[0]

        if next_draw is not None:
            recon = _reconcile_tickets_against_draw(entry.get("tickets", []), next_draw)
            entry.update(recon)
            entry["settled"] = True

    # 2. Record today's newly issued prediction set, keyed by base_latest_period.
    # First issue wins: an unsettled entry is frozen, so re-runs (extra cron
    # checkpoints, late catch-ups, manual runs) never rewrite its issued_date,
    # numbers or stars. Only settlement above may touch an existing entry.
    if merged_draws and new_predictions:
        latest_period = str(merged_draws[-1]["period"])
        latest_draw_date = str(merged_draws[-1]["draw_date"])
        compact_tickets = [
            {
                "ticket_index": t["ticket_index"],
                "numbers": list(t["numbers"]),
                "filter_metrics": t.get("filter_metrics", {}),
            }
            for t in new_predictions
        ]
        existing_same = next(
            (e for e in history if str(e.get("base_latest_period")) == latest_period),
            None,
        )
        if existing_same is None:
            history.append(
                {
                    "issued_date": run_date,
                    "base_latest_period": latest_period,
                    "base_latest_draw_date": latest_draw_date,
                    "confidence_stars": top_confidence_stars,
                    "stars_label": top_stars_label,
                    "tickets": compact_tickets,
                    "settled": False,
                }
            )

    # Keep chronological order (oldest -> newest), capped at last 120 issued sets
    history.sort(
        key=lambda e: (str(e.get("base_latest_period", "")), str(e.get("issued_date", "")))
    )
    history = history[-120:]

    # 3. Aggregate live reconciliation summary across settled entries
    settled_entries = [e for e in history if e.get("settled") is True]
    ticket_hits: Counter[int] = Counter()
    best_hits: Counter[int] = Counter()
    total_tickets = 0

    for e in settled_entries:
        best_hits[int(e.get("best_hit_count", 0))] += 1
        for chk in e.get("ticket_checks", []):
            ticket_hits[int(chk.get("hit_count", 0))] += 1
            total_tickets += 1

    settled_n = len(settled_entries)
    ge_2_tickets = sum(ticket_hits[k] for k in range(2, DRAW_SIZE + 1))
    ge_3_tickets = sum(ticket_hits[k] for k in range(3, DRAW_SIZE + 1))
    best_ge_2 = sum(best_hits[k] for k in range(2, DRAW_SIZE + 1))
    best_ge_3 = sum(best_hits[k] for k in range(3, DRAW_SIZE + 1))

    live_summary = {
        "total_settled_draws": settled_n,
        "pending_draws": sum(1 for e in history if not e.get("settled")),
        "total_tickets_evaluated": total_tickets,
        "ticket_hit_distribution": {str(k): ticket_hits.get(k, 0) for k in range(DRAW_SIZE + 1)},
        "ticket_ge_2_rate": round(ge_2_tickets / total_tickets, 4) if total_tickets else None,
        "ticket_ge_3_rate": round(ge_3_tickets / total_tickets, 4) if total_tickets else None,
        "best_of_wheeled_ge_2_rate": round(best_ge_2 / settled_n, 4) if settled_n else None,
        "best_of_wheeled_ge_3_rate": round(best_ge_3 / settled_n, 4) if settled_n else None,
        "latest_settled": settled_entries[-1] if settled_entries else None,
    }
    return history, live_summary


def run_walk_forward_hit_backtest(
    draws: list[dict[str, Any]],
    *,
    min_history: int = 20,
    max_eval_draws: int = 60,
) -> dict[str, Any]:
    """Evaluate causal (no-lookahead) hit distribution across 0..5 matches, >=2 and >=3 rates."""
    total = len(draws)
    if total <= min_history:
        return {
            "evaluated_draws": 0,
            "hit_distribution": {str(k): 0 for k in range(DRAW_SIZE + 1)},
            "hit_rates": {str(k): None for k in range(DRAW_SIZE + 1)},
            "ge_2_count": 0,
            "ge_2_rate": None,
            "ge_3_count": 0,
            "ge_3_rate": None,
            "best_of_wheeled_ge_2_rate": None,
            "best_of_wheeled_ge_3_rate": None,
            "recent_backtest_checks": [],
            "random_baseline": _random_539_baseline(),
            "note": f"歷史期數 {total} 期不足以進行無前視偏差回測（至少需 {min_history + 1} 期）",
        }

    start_idx = max(min_history, total - max_eval_draws)
    primary_hits: Counter[int] = Counter()
    best_set_hits: Counter[int] = Counter()
    recent_checks: list[dict[str, Any]] = []
    evaluated = 0

    for idx in range(start_idx, total):
        past = draws[:idx]
        actual_draw = draws[idx]
        actual_set = set(actual_draw["numbers"])
        dims = compute_five_dimensions(past)
        wheeled = generate_filtered_wheeled_picks(dims, pool_size=10, max_tickets=5)
        tickets = wheeled["tickets"]
        if not tickets:
            continue
        evaluated += 1
        top_hit = len(set(tickets[0]["numbers"]) & actual_set)
        best_hit = max(len(set(t["numbers"]) & actual_set) for t in tickets)
        primary_hits[top_hit] += 1
        best_set_hits[best_hit] += 1

        if idx >= total - 5:
            recent_checks.append(_reconcile_tickets_against_draw(tickets, actual_draw))

    if evaluated == 0:
        return {
            "evaluated_draws": 0,
            "hit_distribution": {str(k): 0 for k in range(DRAW_SIZE + 1)},
            "hit_rates": {str(k): None for k in range(DRAW_SIZE + 1)},
            "ge_2_count": 0,
            "ge_2_rate": None,
            "ge_3_count": 0,
            "ge_3_rate": None,
            "best_of_wheeled_ge_2_rate": None,
            "best_of_wheeled_ge_3_rate": None,
            "recent_backtest_checks": [],
            "random_baseline": _random_539_baseline(),
            "note": "回測期間無通過常態過濾之有效注組",
        }

    ge_2 = sum(primary_hits[k] for k in range(2, DRAW_SIZE + 1))
    ge_3 = sum(primary_hits[k] for k in range(3, DRAW_SIZE + 1))
    best_ge_2 = sum(best_set_hits[k] for k in range(2, DRAW_SIZE + 1))
    best_ge_3 = sum(best_set_hits[k] for k in range(3, DRAW_SIZE + 1))

    return {
        "evaluated_draws": evaluated,
        "evaluation_mode": "walk_forward_top1_ticket_and_wheeled_set",
        "hit_distribution": {str(k): primary_hits.get(k, 0) for k in range(DRAW_SIZE + 1)},
        "hit_rates": {
            str(k): round(primary_hits.get(k, 0) / evaluated, 4)
            for k in range(DRAW_SIZE + 1)
        },
        "ge_2_count": ge_2,
        "ge_2_rate": round(ge_2 / evaluated, 4),
        "ge_3_count": ge_3,
        "ge_3_rate": round(ge_3 / evaluated, 4),
        "best_of_wheeled_hit_distribution": {
            str(k): best_set_hits.get(k, 0) for k in range(DRAW_SIZE + 1)
        },
        "best_of_wheeled_ge_2_rate": round(best_ge_2 / evaluated, 4),
        "best_of_wheeled_ge_3_rate": round(best_ge_3 / evaluated, 4),
        "random_baseline": _random_539_baseline(),
        "recent_backtest_checks": list(reversed(recent_checks)),
    }


class Lottery539Evaluator:
    """Unified runner for Taiwan Daily 539."""

    target_name = "539"

    def __init__(self, data_path: Path) -> None:
        self.data_path = data_path

    def run(
        self,
        *,
        target_date: str | None = None,
        offline: bool = False,
        input_payload: dict[str, Any] | None = None,
        save: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        run_date = target_date or today_taipei_str()
        evaluated_at = _evaluation_datetime(run_date, now)
        existing = load_json_file(self.data_path) or {}
        existing_draws = existing.get("historical_draws", [])
        if not isinstance(existing_draws, list):
            existing_draws = []
        existing_pred_history = existing.get("prediction_history", [])
        if not isinstance(existing_pred_history, list):
            existing_pred_history = []
        existing_v2_history = existing.get("strategy_v2_history", [])
        if not isinstance(existing_v2_history, list):
            existing_v2_history = []

        fetch_meta: dict[str, Any] = {
            "mode": "input_payload" if input_payload is not None else ("offline" if offline else "live_fetch"),
            "target_date": run_date,
            "error": None,
        }

        incoming_draws: list[dict[str, Any]] = []
        if input_payload is not None:
            raw_draws = input_payload.get("historical_draws", input_payload.get("draws", []))
            if isinstance(raw_draws, list):
                incoming_draws = [d for d in raw_draws if isinstance(d, dict)]
            fetch_meta["source"] = input_payload.get("source", "local_input")
            fetch_meta["fetched_count"] = len(incoming_draws)
            merged_draws = _dedup_sort_draws(incoming_draws)
        elif offline:
            fetch_meta["source"] = "offline_cache"
            fetch_meta["fetched_count"] = 0
            merged_draws = _dedup_sort_draws(existing_draws)
        else:
            latest_cached_period = None
            latest_cached_draw_date = None
            if existing_draws:
                cached_sorted = _dedup_sort_draws(existing_draws)
                if cached_sorted:
                    last_period = str(cached_sorted[-1].get("period", ""))
                    if last_period.isdigit():
                        latest_cached_period = last_period
                    latest_cached_draw_date = str(cached_sorted[-1].get("draw_date") or "") or None
            live_draws, live_meta = fetch_taiwan_539_draws(
                run_date,
                latest_cached_period,
                latest_cached_draw_date=latest_cached_draw_date,
                now=evaluated_at,
            )
            fetch_meta.update(live_meta)
            merged_draws = _dedup_sort_draws(existing_draws + live_draws)
            # 歷史不足 200 期時往前補抓（策略 v2 需 100 期窗口 + 回測樣本）
            if len(merged_draws) < 200 and merged_draws:
                older = _fetch_top_lottery_backfill(
                    str(merged_draws[0]["period"]), 200 - len(merged_draws))
                if older:
                    merged_draws = _dedup_sort_draws(older + merged_draws)
                    fetch_meta["backfilled_count"] = len(older)

        n_draws = len(merged_draws)

        # Freshness against the draw calendar (Mon-Sat 20:30, Sunday closed),
        # not "older than yesterday": on Monday daytime the latest draw is
        # Saturday and that is current, not stale. One missing scheduled
        # draw (holiday closure looks the same) is partial + warning and is
        # still delivered; two or more is stale. A caller-supplied input
        # payload is a fixture, so it is reported but not downgraded.
        freshness = assess_539_freshness(
            str(merged_draws[-1].get("draw_date") or "") if merged_draws else None,
            evaluated_at,
        )
        apply_freshness = fetch_meta.get("mode") != "input_payload"
        is_stale = bool(apply_freshness and freshness["is_stale"])
        missing_draws = freshness["missing_draws"] or 0
        freshness_warning = freshness["warning"] if apply_freshness else None
        fetch_meta["freshness"] = freshness
        fetch_meta["expected_latest_draw_date"] = freshness["expected_latest_draw_date"]
        fetch_meta["missing_draws"] = freshness["missing_draws"]
        fetch_meta["is_stale"] = is_stale
        fetch_meta.setdefault("no_new_draw_yet", False)
        if freshness_warning:
            warnings = fetch_meta.get("warnings")
            fetch_meta["warnings"] = [
                *(warnings if isinstance(warnings, list) else []),
                freshness_warning,
            ]
        max_stars = 2 if is_stale else 3
        # A missing expected draw is a real missing field, so assess_confidence
        # itself yields partial (and names it) instead of a bolted-on status.
        required_fields = list(REQUIRED_539_FIELDS)
        if apply_freshness and missing_draws:
            required_fields.append("latest_expected_draw")

        present_fields: list[str] = []
        if n_draws > 0:
            present_fields.append("historical_draws")
        if n_draws >= 20:
            present_fields.append("window_20_draws")
            present_fields.append("omission_history")
        if n_draws >= 50:
            present_fields.append("window_50_draws")
        if n_draws >= 100:
            present_fields.append("window_100_draws")

        if n_draws == 0:
            force_reason = "無歷史開獎資料，無法計算 20/50/100 期冷熱頻率與遺漏分析"
            if fetch_meta.get("error"):
                force_reason += f"（來源錯誤：{fetch_meta['error']}）"
            top_confidence = assess_confidence(
                base_score=0.0,
                required_fields=REQUIRED_539_FIELDS,
                present_fields=[],
                critical_fields=CRITICAL_539_FIELDS,
                sample_size=0,
                min_samples_partial=20,
                min_samples_ok=100,
                max_stars_when_ok=3,
                force_insufficient_reason=force_reason,
            )
            pred_history, live_recon_summary = update_and_reconcile_prediction_history(
                existing_pred_history,
                [],
                [],
                run_date=run_date,
                top_confidence_stars=1,
                top_stars_label="★☆☆☆☆",
            )
            payload: dict[str, Any] = {
                "schema_version": "1.0",
                "target": self.target_name,
                "game_name": "今彩539",
                "updated_at_utc": now_utc_iso(),
                "updated_at_taipei": now_taipei_iso(),
                "target_date": run_date,
                "fetch_status": fetch_meta,
                **top_confidence.to_dict(),
                "dimensions_summary": None,
                "wheeling_summary": {
                    "candidate_pool": [],
                    "raw_combinations": 0,
                    "filtered_combinations": 0,
                    "reduction_rate": 0.0,
                    "pool_coverage": [],
                    "pool_coverage_rate": 0.0,
                },
                "predictions": [],
                "evaluation_summary": run_walk_forward_hit_backtest([]),
                "live_reconciliation_summary": live_recon_summary,
                "prediction_history": pred_history,
                "historical_draws": [],
            }
            if save:
                save_json_file(self.data_path, payload)
            return payload

        dims = compute_five_dimensions(merged_draws)
        wheeled = generate_filtered_wheeled_picks(dims, pool_size=10, max_tickets=5)
        backtest = run_walk_forward_hit_backtest(merged_draws, min_history=20, max_eval_draws=60)

        normal_rate = dims.get("combined_normal_pass_rate") or 0.0
        coverage_rate = wheeled.get("pool_coverage_rate") or 0.0
        base_score = min(0.75, 0.35 + 0.25 * normal_rate + 0.15 * coverage_rate)

        extra_notes = [
            f"有效歷史開獎 {n_draws} 期（最新期別：{merged_draws[-1]['period']}）",
            "今彩539屬獨立隨機開獎，純統計基準最高上限為 3 顆星",
            *([freshness_warning] if freshness_warning else []),
        ]
        force_insufficient = (
            f"歷史開獎僅 {n_draws} 期，不足 20 期最低統計基準，無法建立可靠冷熱與遺漏分布"
            if n_draws < 20
            else None
        )

        top_confidence = assess_confidence(
            base_score=base_score,
            required_fields=required_fields,
            present_fields=present_fields,
            critical_fields=CRITICAL_539_FIELDS,
            sample_size=n_draws,
            min_samples_partial=20,
            min_samples_ok=100,
            max_stars_when_ok=max_stars,
            extra_reasons=extra_notes,
            force_insufficient_reason=force_insufficient,
        )
        if is_stale and top_confidence.data_status != DATA_STATUS_INSUFFICIENT:
            # insufficient_data stays insufficient: relabelling it stale would
            # let predictions be generated from too little history.
            capped = min(top_confidence.confidence_stars, 2)
            top_confidence = _dc_replace(
                top_confidence,
                data_status=DATA_STATUS_STALE,
                confidence_stars=capped,
                stars_label=format_stars(capped),
                confidence_reason=(
                    f"{freshness_warning}，星度上限 2 顆；" + top_confidence.confidence_reason
                ),
                recommendation="謹慎參考（資料已過期）",
            )

        predictions: list[dict[str, Any]] = []
        if top_confidence.data_status != DATA_STATUS_INSUFFICIENT:
            for t in wheeled["tickets"]:
                ticket_conf = assess_confidence(
                    base_score=max(0.30, base_score - 0.03 * (t["ticket_index"] - 1)),
                    required_fields=required_fields,
                    present_fields=present_fields,
                    critical_fields=CRITICAL_539_FIELDS,
                    sample_size=n_draws,
                    min_samples_partial=20,
                    min_samples_ok=100,
                    max_stars_when_ok=max_stars,
                    extra_reasons=[
                        f"通過常態過濾（奇偶 {t['filter_metrics']['odd_even']}、大小 {t['filter_metrics']['big_small']}、和值 {t['filter_metrics']['sum']}）",
                        *([freshness_warning] if freshness_warning else []),
                    ],
                )
                if is_stale:
                    capped = min(ticket_conf.confidence_stars, 2)
                    ticket_conf = _dc_replace(
                        ticket_conf,
                        data_status=DATA_STATUS_STALE,
                        confidence_stars=capped,
                        stars_label=format_stars(capped),
                    )
                predictions.append({**t, **ticket_conf.to_dict()})

        # An already-issued, unsettled set for this base period is frozen:
        # deliver those exact numbers again rather than whatever a re-run
        # recomputes. Current freshness/status above still describes today.
        frozen_entry = next(
            (
                e
                for e in existing_pred_history
                if isinstance(e, dict)
                and str(e.get("base_latest_period")) == str(merged_draws[-1]["period"])
                and not e.get("settled")
            ),
            None,
        )

        pred_history, live_recon_summary = update_and_reconcile_prediction_history(
            existing_pred_history,
            merged_draws,
            predictions,
            run_date=run_date,
            top_confidence_stars=top_confidence.confidence_stars,
            top_stars_label=top_confidence.stars_label,
        )

        # 策略 v2（8碼核心池）平行輸出；STRATEGY_539=v2 時改為主預測，預設不影響現行輸出
        from .strategy_539_v2 import (
            backtest_current, backtest_v2, generate_v2_tickets, update_v2_ledger,
        )
        v2_gen = generate_v2_tickets(merged_draws) if n_draws >= 100 else None
        v2_history, v2_ledger = update_v2_ledger(
            existing_v2_history, merged_draws,
            (v2_gen or {}).get("tickets", []), run_date=run_date)
        strategy_v2 = None
        if v2_gen is not None:
            strategy_v2 = {
                **v2_gen,
                "backtest": backtest_v2(merged_draws),
                "backtest_current_same_window": backtest_current(merged_draws),
                "random_baseline": _random_539_baseline(),
                "ledger_summary": v2_ledger,
                "history_draws_total": n_draws,
                "conclusion": "回測與隨機/現行策略比較見 backtest 欄位；539為獨立隨機開獎，結構符合度不是中獎機率。",
            }
            from .strategy_539_variants import VARIANTS, backtest_variant, randomness_audit
            strategy_v2["variants_backtest"] = {
                name: backtest_variant(merged_draws, fn) for name, fn in VARIANTS.items()
            }
            strategy_v2["randomness_audit"] = randomness_audit(merged_draws)
            strategy_v2["multiple_comparison_warning"] = (
                "同時比較多種變體再挑最好的是過擬合；約200期樣本下最佳變體看起來贏屬隨機預期，"
                "需看 Wilson 95% CI 與隨機基準，不以最大值單獨下結論。"
            )
            if os.environ.get("STRATEGY_539") == "v2" and predictions:
                for pred, t in zip(predictions, v2_gen["tickets"]):
                    pred["numbers"] = t["numbers"]
                    pred["filter_metrics"] = {
                        "odd_even": t["odd_even"], "big_small": t["big_small"],
                        "sum": t["sum"], "structure": t["structure"],
                        "conformity_score": t["conformity_score"],
                    }

        if frozen_entry and predictions:
            frozen_tickets = {
                t.get("ticket_index"): t
                for t in (frozen_entry.get("tickets") or [])
                if isinstance(t, dict)
            }
            for pred in predictions:
                frozen = frozen_tickets.get(pred.get("ticket_index"))
                if frozen and frozen.get("numbers"):
                    pred["numbers"] = list(frozen["numbers"])
                    if frozen.get("filter_metrics"):
                        pred["filter_metrics"] = dict(frozen["filter_metrics"])

        public_dims = {k: v for k, v in dims.items() if not k.startswith("_")}
        public_wheeling = {k: v for k, v in wheeled.items() if k != "tickets"}

        payload = {
            "schema_version": "1.0",
            "target": self.target_name,
            "game_name": "今彩539",
            "updated_at_utc": now_utc_iso(),
            "updated_at_taipei": now_taipei_iso(),
            "target_date": run_date,
            "fetch_status": fetch_meta,
            **top_confidence.to_dict(),
            "dimensions_summary": public_dims,
            "wheeling_summary": public_wheeling,
            "predictions": predictions,
            "evaluation_summary": backtest,
            "live_reconciliation_summary": live_recon_summary,
            "prediction_history": pred_history,
            "strategy_v2": strategy_v2,
            "strategy_v2_history": v2_history,
            "historical_draws": merged_draws[-300:],
        }

        if save:
            save_json_file(self.data_path, payload)

        return payload
