"""今彩539 策略 v2：8 碼核心池 + 2熱2溫1冷 + 旋轉矩陣覆蓋 + 損益帳本。

Kai 2026-12-12 規格，計算全部在本 repo 完成（Gemini 只讀文件輸出）：
- 每日預算 NT$250（5 注 x NT$50），週一至週六開獎，週日休市不計投入。
- 近 100 期統計：近 20/50/100 期頻率（理論均值 2.56/6.41/12.82）分類冷熱，
  遺漏值（距上次開出期數）與近 100 期最大遺漏評估反彈冷號。
- 8 碼核心池配額：3 熱 + 3 溫 + 2 冷（反彈優先），奇偶、大小盡量 4:4。
- 5 注由 8 碼全部 56 種組合中以貪婪覆蓋選出：最大化新增 2 碼對/3 碼組覆蓋，
  同時計入結構符合度；全程 deterministic（同分以號碼組合字典序決勝），無隨機。
- 每注過濾：2熱2溫1冷、奇偶 3:2 或 2:3、大小 3:2 或 2:3（小=1..19、大=20..39）、
  和值 75..125。通過注數不足 5 時依序放寬（見 RELAXATION_LEVELS），並記錄放寬等級。
- 結構符合度（0..100）：2熱2溫1冷 30 分、奇偶 20 分、大小 20 分、和值 30 分。
  這是「結構吻合程度」，不是中獎機率；539 為獨立隨機開獎，任何選號的
  期望回報率都約 55.8%（見隨機基準），符合度高不代表比較容易中獎。

冷熱分類（明確門檻，依理論均值正規化）：
  heat_ratio = 0.5*(freq20/2.56) + 0.3*(freq50/6.41) + 0.2*(freq100/12.82)
  熱號 heat_ratio >= 1.25；冷號 heat_ratio <= 0.75；其餘溫號。
反彈冷號：冷號且 current_omission >= 8（期望間隔 39/5=7.8 期），
  以 rebound_ratio = current_omission / max_omission_100 排序優先入池。
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from itertools import combinations
from typing import Any

BALL_MIN, BALL_MAX, DRAW_SIZE = 1, 39, 5
SMALL_MAX = 19
SUM_MIN, SUM_MAX = 75, 125
TICKETS_PER_DRAW = 5
TICKET_COST = 50
STAKE_PER_DRAW = TICKETS_PER_DRAW * TICKET_COST  # NT$250
PRIZE = {2: 50, 3: 300, 4: 20000, 5: 8000000}
MEAN_20, MEAN_50, MEAN_100 = 20 * 5 / 39, 50 * 5 / 39, 100 * 5 / 39
HOT_THRESHOLD, COLD_THRESHOLD = 1.25, 0.75
REBOUND_MIN_OMISSION = 8
POOL_QUOTA = {"hot": 3, "warm": 3, "cold": 2}
# 放寬順序：0=全過濾；1=和值放寬 70..130；2=奇偶/大小允許 4:1；
# 3=冷熱結構允許任一類別缺席以外（至少含 1 冷或 1 熱）；4=全部組合。
RELAXATION_LEVELS = [
    "全過濾（2熱2溫1冷＋奇偶3:2/2:3＋大小3:2/2:3＋和值75~125）",
    "和值放寬為 70~130",
    "奇偶/大小允許 4:1 或 1:4",
    "冷熱結構放寬（不強制 2熱2溫1冷）",
    "全部組合（僅以覆蓋與符合度排序）",
]


def is_sunday(iso_date: str) -> bool:
    """週日今彩539休市。"""
    try:
        return date.fromisoformat(iso_date).weekday() == 6
    except ValueError:
        return False


def classify_ball(freq20: int, freq50: int, freq100: int) -> tuple[str, float]:
    ratio = 0.5 * (freq20 / MEAN_20) + 0.3 * (freq50 / MEAN_50) + 0.2 * (freq100 / MEAN_100)
    if ratio >= HOT_THRESHOLD:
        return "hot", round(ratio, 4)
    if ratio <= COLD_THRESHOLD:
        return "cold", round(ratio, 4)
    return "warm", round(ratio, 4)


def ball_stats(draws: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """每號近20/50/100頻率、冷熱分類、當前遺漏、近100期最大遺漏。draws 須時間序。"""
    windows = {20: draws[-20:], 50: draws[-50:], 100: draws[-100:]}
    freq: dict[int, Counter] = {}
    for w, wd in windows.items():
        c: Counter = Counter()
        for d in wd:
            c.update(d["numbers"])
        freq[w] = c
    last100 = draws[-100:]
    stats: dict[int, dict[str, Any]] = {}
    for ball in range(BALL_MIN, BALL_MAX + 1):
        # 當前遺漏：距最後一次開出的期數（用全部歷史）
        current = len(draws)
        for i in range(len(draws) - 1, -1, -1):
            if ball in draws[i]["numbers"]:
                current = len(draws) - 1 - i
                break
        # 近100期最大遺漏：窗口內相鄰開出間隔的最大值（含窗口尾端未開出段）
        gaps, gap = [], 0
        for d in last100:
            if ball in d["numbers"]:
                gaps.append(gap)
                gap = 0
            else:
                gap += 1
        max_om = max(gaps + [gap]) if last100 else 0
        cls, ratio = classify_ball(freq[20][ball], freq[50][ball], freq[100][ball])
        stats[ball] = {
            "ball": ball,
            "freq_20": freq[20][ball],
            "freq_50": freq[50][ball],
            "freq_100": freq[100][ball],
            "heat_ratio": ratio,
            "class": cls,
            "current_omission": current,
            "max_omission_100": max_om,
            "rebound_ratio": round(current / max_om, 4) if max_om else 0.0,
            "is_rebound_cold": cls == "cold" and current >= REBOUND_MIN_OMISSION,
        }
    return stats


def _class_rank_key(s: dict[str, Any]) -> tuple:
    if s["class"] == "hot":
        return (s["heat_ratio"], s["freq_20"], -s["ball"])
    if s["class"] == "cold":
        # 反彈冷號優先：遺漏越接近/超過歷史最大、遺漏期數越長越優先
        return (1 if s["is_rebound_cold"] else 0, s["rebound_ratio"],
                s["current_omission"], -s["ball"])
    # 溫號：heat_ratio 越接近 1 越「溫」，遺漏適中加分
    return (-abs(s["heat_ratio"] - 1.0), min(s["current_omission"], 10), -s["ball"])


def select_core_pool(stats: dict[int, dict[str, Any]]) -> list[int]:
    """8 碼核心池：3熱3溫2冷配額，貪婪兼顧奇偶/大小 4:4 平衡，deterministic。"""
    by_class: dict[str, list[dict[str, Any]]] = {"hot": [], "warm": [], "cold": []}
    for s in stats.values():
        by_class[s["class"]].append(s)
    for cls in by_class:
        by_class[cls].sort(key=_class_rank_key, reverse=True)
    pool: list[int] = []
    # 逐類別取配額；取捨時若候選會讓奇偶或大小超過 5（8碼中不可能再平衡回4:4附近）
    # 則跳過改取同類下一名（保留至少可達 5:3）。
    for cls, quota in POOL_QUOTA.items():
        taken = 0
        for s in by_class[cls]:
            if taken >= quota:
                break
            cand = pool + [s["ball"]]
            odd = sum(1 for b in cand if b % 2 == 1)
            big = sum(1 for b in cand if b > SMALL_MAX)
            if odd > 5 or len(cand) - odd > 5 or big > 5 or len(cand) - big > 5:
                continue
            pool.append(s["ball"])
            taken += 1
        # 配額未滿（該類別號碼不足或被平衡擋下）：以同類其餘號碼補滿
        if taken < quota:
            for s in by_class[cls]:
                if taken >= quota:
                    break
                if s["ball"] not in pool:
                    pool.append(s["ball"])
                    taken += 1
    # 極端情況某類別總數不足配額：以全體 heat_ratio 排序補到 8 碼
    if len(pool) < 8:
        rest = sorted((s for s in stats.values() if s["ball"] not in pool),
                      key=lambda s: (s["heat_ratio"], -s["ball"]), reverse=True)
        for s in rest:
            if len(pool) >= 8:
                break
            pool.append(s["ball"])
    return sorted(pool[:8])


def ticket_structure(combo: tuple[int, ...], stats: dict[int, dict[str, Any]]) -> dict[str, Any]:
    classes = Counter(stats[b]["class"] for b in combo)
    odd = sum(1 for b in combo if b % 2 == 1)
    big = sum(1 for b in combo if b > SMALL_MAX)
    return {
        "hot": classes.get("hot", 0), "warm": classes.get("warm", 0),
        "cold": classes.get("cold", 0),
        "structure": f"{classes.get('hot',0)}熱{classes.get('warm',0)}溫{classes.get('cold',0)}冷",
        "odd_even": f"{odd}:{DRAW_SIZE-odd}",
        "big_small": f"{DRAW_SIZE-big}:{big}",  # 小:大
        "sum": sum(combo),
    }


def conformity_score(meta: dict[str, Any]) -> float:
    """結構符合度 0..100（不是中獎機率）：結構30＋奇偶20＋大小20＋和值30。"""
    score = 0.0
    # 結構：與 2熱2溫1冷 的距離，每偏離 1 碼扣 10 分（下限 0）
    dist = (abs(meta["hot"] - 2) + abs(meta["warm"] - 2) + abs(meta["cold"] - 1)) / 2
    score += max(0.0, 30.0 - 10.0 * dist)
    odd = int(meta["odd_even"].split(":")[0])
    score += 20.0 if odd in (2, 3) else (10.0 if odd in (1, 4) else 0.0)
    small = int(meta["big_small"].split(":")[0])
    score += 20.0 if small in (2, 3) else (10.0 if small in (1, 4) else 0.0)
    s = meta["sum"]
    if SUM_MIN <= s <= SUM_MAX:
        score += 30.0
    else:
        over = SUM_MIN - s if s < SUM_MIN else s - SUM_MAX
        score += max(0.0, 30.0 - over)  # 每超出 1 扣 1 分
    return round(score, 1)


def _passes_level(meta: dict[str, Any], level: int) -> bool:
    odd = int(meta["odd_even"].split(":")[0])
    small = int(meta["big_small"].split(":")[0])
    if level >= 4:
        return True
    if level < 3 and not (meta["hot"] == 2 and meta["warm"] == 2 and meta["cold"] == 1):
        return False
    if level < 2 and not (odd in (2, 3) and small in (2, 3)):
        return False
    if level < 1 and not (SUM_MIN <= meta["sum"] <= SUM_MAX):
        return False
    if level == 1 and not (70 <= meta["sum"] <= 130):
        return False
    return True


def tickets_from_pool(pool: list[int], stats: dict[int, dict[str, Any]],
                      *, extra_combo_score=None) -> dict[str, Any]:
    """由 8 碼池 + 分類統計產出 5 注（過濾/放寬/貪婪覆蓋，deterministic）。

    extra_combo_score(combo)->float 可加注組層級加分（如 pair co-occurrence）。
    """
    combos = []
    for combo in combinations(pool, DRAW_SIZE):
        meta = ticket_structure(combo, stats)
        conf = conformity_score(meta) + (extra_combo_score(combo) if extra_combo_score else 0.0)
        combos.append((combo, meta, round(conf, 1)))
    level = 0
    candidates = [c for c in combos if _passes_level(c[1], 0)]
    while len(candidates) < TICKETS_PER_DRAW and level < 4:
        level += 1
        candidates = [c for c in combos if _passes_level(c[1], level)]
    # 貪婪覆蓋：每步選「新增2碼對*2 + 新增3碼組 + 符合度/20」最高者，
    # 同分以組合字典序決勝 -> deterministic。
    selected: list[tuple] = []
    covered_pairs: set = set()
    covered_triples: set = set()
    remaining = list(candidates)
    while remaining and len(selected) < TICKETS_PER_DRAW:
        best, best_key = None, None
        for combo, meta, conf in remaining:
            pairs = set(combinations(combo, 2))
            triples = set(combinations(combo, 3))
            gain = 2 * len(pairs - covered_pairs) + len(triples - covered_triples) + conf / 20.0
            key = (gain, conf)
            if best_key is None or key > best_key or (key == best_key and combo < best[0]):
                best, best_key = (combo, meta, conf), key
        selected.append(best)
        remaining.remove(best)
        covered_pairs.update(combinations(best[0], 2))
        covered_triples.update(combinations(best[0], 3))
    tickets = [
        {"ticket_index": i + 1, "numbers": list(combo), **meta,
         "conformity_score": conf, "relaxation_level": level}
        for i, (combo, meta, conf) in enumerate(selected)
    ]
    return {
        "tickets": tickets,
        "relaxation_level": level,
        "relaxation_note": RELAXATION_LEVELS[level],
        "pair_coverage": f"{len(covered_pairs)}/{len(list(combinations(pool,2)))}",
        "triple_coverage": f"{len(covered_triples)}/{len(list(combinations(pool,3)))}",
        "stake_twd": STAKE_PER_DRAW,
        "conformity_note": "結構符合度為結構吻合程度（滿分100），不是中獎機率；539為獨立隨機開獎。",
    }


def generate_v2_tickets(draws: list[dict[str, Any]]) -> dict[str, Any]:
    """由歷史（時間序）產出 8 碼核心池 + 5 注。需至少 100 期才有完整窗口。"""
    stats = ball_stats(draws)
    pool = select_core_pool(stats)
    result = tickets_from_pool(pool, stats)
    result["strategy"] = "v2_core8_2hot2warm1cold"
    result["core_pool"] = pool
    result["core_pool_detail"] = [stats[b] for b in pool]
    result["class_counts"] = dict(Counter(stats[b]["class"] for b in range(1, 40)))
    return result


def settle_tickets(tickets: list[dict[str, Any]], actual: dict[str, Any]) -> dict[str, Any]:
    actual_set = set(actual["numbers"])
    checks, payout = [], 0
    for t in tickets:
        hits = len(set(t["numbers"]) & actual_set)
        prize = PRIZE.get(hits, 0)
        payout += prize
        checks.append({"ticket_index": t.get("ticket_index"), "numbers": t["numbers"],
                       "hit_count": hits, "prize_twd": prize})
    return {"actual_period": actual["period"], "actual_draw_date": actual["draw_date"],
            "actual_numbers": actual["numbers"], "ticket_checks": checks,
            "best_hit_count": max((c["hit_count"] for c in checks), default=0),
            "stake_twd": STAKE_PER_DRAW, "payout_twd": payout,
            "net_twd": payout - STAKE_PER_DRAW}


def _metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """rows: 每期 settle 結果。回傳命中率/損益彙總。"""
    n = len(rows)
    tickets = [c for r in rows for c in r["ticket_checks"]]
    nt = len(tickets)
    stake = sum(r["stake_twd"] for r in rows)
    payout = sum(r["payout_twd"] for r in rows)
    return {
        "evaluated_draws": n,
        "tickets_evaluated": nt,
        "per_ticket_ge_2_rate": round(sum(1 for c in tickets if c["hit_count"] >= 2) / nt, 4) if nt else None,
        "per_ticket_ge_3_rate": round(sum(1 for c in tickets if c["hit_count"] >= 3) / nt, 4) if nt else None,
        "best_of_5_ge_2_rate": round(sum(1 for r in rows if r["best_hit_count"] >= 2) / n, 4) if n else None,
        "best_of_5_ge_3_rate": round(sum(1 for r in rows if r["best_hit_count"] >= 3) / n, 4) if n else None,
        "blank_draw_rate": round(sum(1 for r in rows if r["payout_twd"] == 0) / n, 4) if n else None,
        "total_stake_twd": stake, "total_payout_twd": payout,
        "net_twd": payout - stake,
        "return_rate": round(payout / stake, 4) if stake else None,
    }


def backtest_v2(draws: list[dict[str, Any]], *, min_history: int = 100) -> dict[str, Any]:
    """Walk-forward 無前視回測：每期只用該期之前的歷史建池選號。"""
    rows = []
    for idx in range(min_history, len(draws)):
        gen = generate_v2_tickets(draws[:idx])
        if len(gen["tickets"]) < TICKETS_PER_DRAW:
            continue
        rows.append(settle_tickets(gen["tickets"], draws[idx]))
    result = _metrics(rows)
    result["method"] = "walk_forward_no_lookahead"
    result["min_history"] = min_history
    result["history_draws_total"] = len(draws)
    if rows:
        result["period_range"] = [rows[0]["actual_period"], rows[-1]["actual_period"]]
    return result


def backtest_current(draws: list[dict[str, Any]], *, min_history: int = 100) -> dict[str, Any]:
    """現行策略（10碼池縮水）在相同評估期區間的 walk-forward 對照組。"""
    from .lottery_539 import compute_five_dimensions, generate_filtered_wheeled_picks
    rows = []
    for idx in range(min_history, len(draws)):
        dims = compute_five_dimensions(draws[:idx])
        wheeled = generate_filtered_wheeled_picks(dims, pool_size=10, max_tickets=5)
        tickets = wheeled["tickets"]
        if len(tickets) < TICKETS_PER_DRAW:
            continue
        rows.append(settle_tickets(tickets, draws[idx]))
    result = _metrics(rows)
    result["method"] = "walk_forward_no_lookahead_current_strategy"
    result["min_history"] = min_history
    if rows:
        result["period_range"] = [rows[0]["actual_period"], rows[-1]["actual_period"]]
    return result


def update_v2_ledger(existing: list[dict[str, Any]], draws: list[dict[str, Any]],
                     new_tickets: list[dict[str, Any]], *, run_date: str) -> tuple[list, dict]:
    """實盤損益帳本：記錄每期發出注組，下一期開獎後結算，累計投入/回收/淨損益。

    週日休市不產生新注組也不計投入（run_date 為週日時不新增）。
    """
    history = [dict(e) for e in existing if isinstance(e, dict)]
    period_to_idx = {str(d["period"]): i for i, d in enumerate(draws)}
    for entry in history:
        if entry.get("settled"):
            continue
        base = str(entry.get("base_latest_period") or "")
        nxt = None
        if base in period_to_idx and period_to_idx[base] + 1 < len(draws):
            nxt = draws[period_to_idx[base] + 1]
        elif base:
            newer = [d for d in draws if str(d["period"]) > base]
            nxt = newer[0] if newer else None
        if nxt is not None:
            entry.update(settle_tickets(entry.get("tickets", []), nxt))
            entry["settled"] = True
    if draws and new_tickets and not is_sunday(run_date):
        latest = str(draws[-1]["period"])
        if not any(str(e.get("base_latest_period")) == latest for e in history):
            history.append({"issued_date": run_date, "base_latest_period": latest,
                            "tickets": [{"ticket_index": t["ticket_index"],
                                         "numbers": t["numbers"]} for t in new_tickets],
                            "settled": False})
    history.sort(key=lambda e: str(e.get("base_latest_period", "")))
    history = history[-200:]
    settled = [e for e in history if e.get("settled")]
    stake = sum(e.get("stake_twd", STAKE_PER_DRAW) for e in settled)
    payout = sum(e.get("payout_twd", 0) for e in settled)
    summary = {
        "settled_draws": len(settled),
        "pending_draws": sum(1 for e in history if not e.get("settled")),
        "cumulative_stake_twd": stake,
        "cumulative_payout_twd": payout,
        "cumulative_net_twd": payout - stake,
        "cumulative_return_rate": round(payout / stake, 4) if stake else None,
        "previous_settlement": settled[-1] if settled else None,
        "note": "每期投入 NT$250（5注），週日休市不計；累計僅含已結算期別。",
    }
    return history, summary
