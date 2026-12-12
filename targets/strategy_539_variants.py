"""539 學術估算變體 + 隨機性稽核（Kai 2026-12-12 補充）。

四種變體與策略 v2 同一 walk-forward 回測（同歷史、同 5 注 x NT$50、無前視），
共用 v2 的 8 碼池配額（3熱3溫2冷）與過濾/旋轉覆蓋選號，只換「號碼評分/分類」：
1. Bayesian Dirichlet 平滑頻率：近100期次數 + 每號先驗 alpha=2（共 78 個虛擬球位，
   約當 15.6 期先驗），後驗均值相對均勻分布分類。
2. EWMA 指數衰減頻率：半衰期 20 期，越近權重越高，正規化後相對期望分類。
3. Binomial z-score：近100期次數對二項分布（n=100, p=5/39）算 z，z>=1 熱、z<=-1 冷。
4. Pair co-occurrence：號碼以歷史共現對總數入池，注組以 log(1+共現次數) 總和加分。

多重比較警告：同時試多種變體、挑回測最好的，本身就是過擬合；
~200 期樣本下最佳變體「看起來贏」是隨機預期內的現象，不構成證據。
"""

from __future__ import annotations

import math
from collections import Counter
from itertools import combinations
from typing import Any

from .strategy_539_v2 import (
    BALL_MAX, BALL_MIN, TICKETS_PER_DRAW, _metrics, ball_stats,
    select_core_pool, settle_tickets, tickets_from_pool,
)

BAYES_ALPHA = 2.0
EWMA_HALF_LIFE = 20.0
Z_HOT, Z_COLD = 1.0, -1.0


def _reclassify(stats: dict[int, dict[str, Any]], scores: dict[int, float],
                hot: float, cold: float) -> dict[int, dict[str, Any]]:
    out = {}
    for b, s in stats.items():
        r = scores[b]
        cls = "hot" if r >= hot else ("cold" if r <= cold else "warm")
        out[b] = {**s, "class": cls, "heat_ratio": round(r, 4),
                  "is_rebound_cold": cls == "cold" and s["current_omission"] >= 8}
    return out


def _gen_with_stats(stats: dict[int, dict[str, Any]], name: str, extra=None) -> dict[str, Any]:
    pool = select_core_pool(stats)
    result = tickets_from_pool(pool, stats, extra_combo_score=extra)
    result["strategy"] = name
    result["core_pool"] = pool
    return result


def gen_bayesian(draws):
    stats = ball_stats(draws)
    # 後驗比例相對均勻 (1/39)：(count100+alpha)/(500+39*alpha) / (1/39)
    denom = 500 + 39 * BAYES_ALPHA
    scores = {b: ((stats[b]["freq_100"] + BAYES_ALPHA) / denom) * 39 for b in stats}
    return _gen_with_stats(_reclassify(stats, scores, 1.25, 0.75), "bayesian_dirichlet_alpha2")


def gen_ewma(draws, half_life: float = EWMA_HALF_LIFE):
    stats = ball_stats(draws)
    weighted: Counter = Counter()
    total_w = 0.0
    n = len(draws)
    for i, d in enumerate(draws):
        age = n - 1 - i
        w = 0.5 ** (age / half_life)
        total_w += w
        for b in d["numbers"]:
            weighted[b] += w
    expected = total_w * 5 / 39
    scores = {b: weighted[b] / expected if expected else 0.0 for b in stats}
    return _gen_with_stats(_reclassify(stats, scores, 1.25, 0.75),
                           f"ewma_half_life_{int(half_life)}")


def gen_zscore(draws):
    stats = ball_stats(draws)
    n, p = 100, 5 / 39
    mean, sd = n * p, math.sqrt(n * p * (1 - p))
    out = {}
    for b, s in stats.items():
        z = (s["freq_100"] - mean) / sd
        cls = "hot" if z >= Z_HOT else ("cold" if z <= Z_COLD else "warm")
        out[b] = {**s, "class": cls, "heat_ratio": round(1 + z * sd / mean, 4),
                  "z_score": round(z, 3),
                  "is_rebound_cold": cls == "cold" and s["current_omission"] >= 8}
    return _gen_with_stats(out, "binomial_zscore_100")


def gen_pair(draws):
    stats = ball_stats(draws)
    pair_counts: Counter = Counter()
    for d in draws[-100:]:
        for pair in combinations(sorted(d["numbers"]), 2):
            pair_counts[pair] += 1
    ball_pair_total = {b: sum(pair_counts[tuple(sorted((b, o)))]
                               for o in range(1, 40) if o != b) for b in stats}
    # 入池評分：共現總數相對平均；分類門檻同 v2
    avg = sum(ball_pair_total.values()) / 39
    scores = {b: ball_pair_total[b] / avg if avg else 0.0 for b in stats}
    reclassified = _reclassify(stats, scores, 1.15, 0.85)

    def extra(combo):
        return sum(math.log1p(pair_counts[pair]) for pair in combinations(combo, 2))

    return _gen_with_stats(reclassified, "pair_cooccurrence_100", extra=extra)


VARIANTS = {
    "bayesian": gen_bayesian,
    "ewma": gen_ewma,
    "zscore": gen_zscore,
    "pair_cooccurrence": gen_pair,
}


def wilson_ci(successes: int, n: int, z: float = 1.96) -> list[float] | None:
    if n == 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def backtest_variant(draws, gen_fn, *, min_history: int = 100) -> dict[str, Any]:
    rows = []
    for idx in range(min_history, len(draws)):
        gen = gen_fn(draws[:idx])
        if len(gen["tickets"]) < TICKETS_PER_DRAW:
            continue
        rows.append(settle_tickets(gen["tickets"], draws[idx]))
    result = _metrics(rows)
    best_ge2 = sum(1 for r in rows if r["best_hit_count"] >= 2)
    result["best_of_5_ge_2_wilson95"] = wilson_ci(best_ge2, len(rows))
    result["method"] = "walk_forward_no_lookahead"
    if rows:
        result["period_range"] = [rows[0]["actual_period"], rows[-1]["actual_period"]]
    return result


def _gammaincc(a: float, x: float) -> float:
    """Regularized upper incomplete gamma Q(a,x)（stdlib 實作，Numerical Recipes）。"""
    if x < 0 or a <= 0:
        return float("nan")
    if x == 0:
        return 1.0
    gln = math.lgamma(a)
    if x < a + 1.0:  # series for P, return 1-P
        ap, total, delta = a, 1.0 / a, 1.0 / a
        for _ in range(1000):
            ap += 1
            delta *= x / ap
            total += delta
            if abs(delta) < abs(total) * 1e-14:
                break
        return 1.0 - total * math.exp(-x + a * math.log(x) - gln)
    # continued fraction for Q
    tiny = 1e-300
    b, c, d = x + 1 - a, 1 / tiny, 1.0 / (x + 1 - a)
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return math.exp(-x + a * math.log(x) - gln) * h


def randomness_audit(draws: list[dict[str, Any]]) -> dict[str, Any]:
    """全歷史隨機性稽核：卡方均勻性、連期重疊、Shannon 熵。"""
    n = len(draws)
    counts: Counter = Counter()
    for d in draws:
        counts.update(d["numbers"])
    expected = n * 5 / 39
    chi2 = sum((counts[b] - expected) ** 2 / expected for b in range(1, 40))
    p_value = _gammaincc(38 / 2, chi2 / 2)
    overlaps = [len(set(draws[i]["numbers"]) & set(draws[i + 1]["numbers"]))
                for i in range(n - 1)]
    overlap_mean = sum(overlaps) / len(overlaps) if overlaps else 0.0
    overlap_expected = 25 / 39
    # 超幾何變異數：抽5、母體39、成功5
    var = 5 * (5 / 39) * (34 / 39) * ((39 - 5) / (39 - 1))
    overlap_se = math.sqrt(var / len(overlaps)) if overlaps else 0.0
    total = n * 5
    entropy = -sum((counts[b] / total) * math.log2(counts[b] / total)
                   for b in range(1, 40) if counts[b])
    return {
        "draws": n,
        "chi_square": round(chi2, 3), "df": 38,
        "chi_square_p_value": round(p_value, 4),
        "serial_overlap_mean": round(overlap_mean, 4),
        "serial_overlap_expected": round(overlap_expected, 4),
        "serial_overlap_z": round((overlap_mean - overlap_expected) / overlap_se, 3) if overlap_se else None,
        "shannon_entropy_bits": round(entropy, 4),
        "max_entropy_bits": round(math.log2(39), 4),
        "interpretation": (
            "p 值不顯著（>0.05）表示號碼頻率與均勻隨機無統計差異；"
            "連期重疊 z 在 ±2 內表示無序列相關證據；熵接近最大值表示分布接近均勻。"
            "稽核通過只代表資料像隨機，不代表任何選號策略能贏過隨機。"
        ),
    }
