"""Deterministic A-share market sentiment (0-100) and U-shaped intraday volume curve."""

from __future__ import annotations

from datetime import datetime
from typing import Any

# Full A-share U-shaped cumulative volume anchors (minutes since midnight, cumulative fraction).
# Keeps an explicit flat lunch plateau: 11:30 == 0.58 and 13:00 == 0.58.
INTRADAY_VOLUME_CURVE: tuple[tuple[int, float], ...] = (
    (9 * 60 + 30, 0.00),
    (9 * 60 + 45, 0.14),
    (10 * 60 + 0, 0.26),
    (10 * 60 + 30, 0.40),
    (11 * 60 + 0, 0.50),
    (11 * 60 + 30, 0.58),
    (13 * 60 + 0, 0.58),
    (13 * 60 + 30, 0.68),
    (14 * 60 + 0, 0.79),
    (14 * 60 + 30, 0.87),
    (14 * 60 + 45, 0.93),
    (15 * 60 + 0, 1.00),
)

SENTIMENT_APPLICABLE_SLOTS: frozenset[str] = frozenset({"midday", "close_decision", "afterhours"})


def clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(val)))


def _parse_hhmmss_minutes(quote_time_bj: str | datetime | None) -> float | None:
    if quote_time_bj is None:
        return None
    if isinstance(quote_time_bj, datetime):
        return quote_time_bj.hour * 60.0 + quote_time_bj.minute + quote_time_bj.second / 60.0
    s = str(quote_time_bj).strip()
    if not s:
        return None
    time_part = s.split(" ")[-1] if " " in s else s
    if "T" in time_part:
        time_part = time_part.split("T")[-1]
    time_part = time_part.split("+")[0].strip()
    parts = time_part.split(":")
    if len(parts) < 2:
        return None
    try:
        hh = int(parts[0])
        mm = int(parts[1])
        ss = int(parts[2][:2]) if len(parts) >= 3 and parts[2] else 0
    except ValueError:
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        return None
    return hh * 60.0 + mm + ss / 60.0


def intraday_volume_fraction(quote_time_bj: str | datetime | None) -> float | None:
    """Return cumulative full-day volume fraction for Beijing quote timestamp.

    - Earlier than 09:35:00 -> None (do not extrapolate opening/auction noise).
    - 11:30:00..13:00:00 -> flat 0.58 lunch plateau.
    - >= 15:00:00 -> exact 1.00.
    """
    mins = _parse_hhmmss_minutes(quote_time_bj)
    if mins is None:
        return None
    if mins < 9 * 60 + 35:
        return None
    if mins >= 15 * 60:
        return 1.0

    for idx in range(len(INTRADAY_VOLUME_CURVE) - 1):
        t0, v0 = INTRADAY_VOLUME_CURVE[idx]
        t1, v1 = INTRADAY_VOLUME_CURVE[idx + 1]
        if t0 <= mins <= t1:
            if t1 == t0:
                return v1
            ratio = (mins - t0) / (t1 - t0)
            return round(v0 + (v1 - v0) * ratio, 6)
    return 1.0


def estimate_full_day_value(
    current_value: float,
    quote_time_bj: str | datetime | None,
    *,
    is_closed: bool = False,
) -> float:
    """Extrapolate intraday cumulative turnover/turnover-rate to full-day estimate via U-shape curve."""
    if current_value <= 0 or is_closed:
        return float(current_value)
    frac = intraday_volume_fraction(quote_time_bj)
    if frac is None or frac <= 0:
        return float(current_value)
    return round(float(current_value) / frac, 4)


def sentiment_label(score: float) -> str:
    if score >= 80:
        return "情绪过热（防分歧回落）"
    if score >= 65:
        return "赚钱效应强（顺势做强）"
    if score >= 45:
        return "震荡偏暖（精选前排）"
    if score >= 30:
        return "偏冷分歧（少动手多看）"
    return "冰点退潮（空仓观望）"


def compute_market_sentiment(
    *,
    slot: str,
    up_count: int,
    down_count: int,
    flat_count: int,
    zt_count: int,
    dt_count: int,
    zb_count: int | None,
    zb_available: bool = True,
    max_lbc: int = 0,
    lb2_plus_count: int = 0,
    prev_zt_cnt: int | None = None,
    prev_zt_avg_pct: float | None = None,
    sh_sz_turnover_yuan: float = 0.0,
    avg_20d_turnover_yuan: float = 0.0,
    rz_5d_pct: float | None = None,
    quote_time_bj: str | datetime | None = None,
) -> dict[str, Any]:
    """Compute 0-100 market sentiment strictly for intraday/afterhours slots (SH+SZ unified scope)."""
    if slot not in SENTIMENT_APPLICABLE_SLOTS:
        return {
            "applicable": False,
            "score": None,
            "label": "非盘中/收盘时段不计全天情绪分",
            "components": {},
            "metrics": {},
            "notes": [f"{slot} 时段不强算全天情绪分"],
        }

    notes: list[str] = []
    total_stocks = max(int(up_count) + int(down_count) + int(flat_count), 1)
    up_ratio = int(up_count) / total_stocks
    breadth_score = 25.0 * clamp((up_ratio - 0.15) / 0.70, 0.0, 1.0)

    # 2. Limit-up / limit-down / broken-limit / yesterday-ZT ecosystem (30 pts)
    zt_net = int(zt_count) - int(dt_count) * 2
    zt_net_score = 12.0 * clamp((zt_net + 20.0) / 100.0, 0.0, 1.0)

    zb_rate: float | None = None
    if not zb_available or zb_count is None or (int(zt_count) + int(zb_count)) == 0:
        zb_score = 5.0
        if not zb_available or zb_count is None:
            notes.append("炸板池暂缺，给中性5分")
    else:
        zb_rate = int(zb_count) / (int(zt_count) + int(zb_count))
        zb_score = 10.0 * clamp((0.55 - zb_rate) / 0.45, 0.0, 1.0)

    if prev_zt_avg_pct is None or not prev_zt_cnt or prev_zt_cnt <= 0:
        prev_zt_score = 4.0
        notes.append("昨日涨停溢价暂缺或冷启动，给中性4分")
    else:
        prev_zt_score = 8.0 * clamp((float(prev_zt_avg_pct) + 2.0) / 6.0, 0.0, 1.0)

    # 3. Consecutive limit-up height & promotion relay (15 pts)
    eff_max_lbc = int(max_lbc) if int(zt_count) > 0 else 0
    lbc_score = 8.0 * clamp((eff_max_lbc - 1.0) / 6.0, 0.0, 1.0)

    promo_rate: float | None = None
    if prev_zt_cnt is None or prev_zt_cnt <= 0:
        promo_score = 3.5
        notes.append("昨日涨停基数暂缺，晋级率给中性3.5分")
    else:
        promo_rate = int(lb2_plus_count) / max(int(prev_zt_cnt), 1)
        promo_score = 7.0 * clamp(promo_rate / 0.35, 0.0, 1.0)

    # 4. SH+SZ volume ratio vs 20-day average (20 pts)
    is_closed = slot == "afterhours"
    est_turnover = estimate_full_day_value(sh_sz_turnover_yuan, quote_time_bj, is_closed=is_closed)
    vol_ratio: float | None = None
    if avg_20d_turnover_yuan > 0 and est_turnover > 0:
        vol_ratio = est_turnover / avg_20d_turnover_yuan
        volume_score = 20.0 * clamp((vol_ratio - 0.65) / 0.70, 0.0, 1.0)
    else:
        volume_score = 10.0
        notes.append("20日均额暂缺，量能给中性10分")

    # 5. Margin financing 5-day change (10 pts)
    if rz_5d_pct is None:
        margin_score = 5.0
        notes.append("两融余额暂缺，给中性5分")
    else:
        margin_score = 10.0 * clamp((float(rz_5d_pct) + 0.015) / 0.030, 0.0, 1.0)

    raw_total = (
        breadth_score
        + zt_net_score
        + zb_score
        + prev_zt_score
        + lbc_score
        + promo_score
        + volume_score
        + margin_score
    )
    total_score = round(clamp(raw_total, 0.0, 100.0), 1)

    return {
        "applicable": True,
        "score": total_score,
        "label": sentiment_label(total_score),
        "components": {
            "breadth_25": round(breadth_score, 2),
            "zt_net_12": round(zt_net_score, 2),
            "zb_rate_10": round(zb_score, 2),
            "prev_zt_8": round(prev_zt_score, 2),
            "max_lbc_8": round(lbc_score, 2),
            "promo_7": round(promo_score, 2),
            "volume_20": round(volume_score, 2),
            "margin_10": round(margin_score, 2),
        },
        "metrics": {
            "up_count": int(up_count),
            "down_count": int(down_count),
            "flat_count": int(flat_count),
            "up_ratio_pct": round(up_ratio * 100.0, 1),
            "zt_count": int(zt_count),
            "dt_count": int(dt_count),
            "zb_count": int(zb_count) if zb_count is not None else None,
            "zb_rate_pct": round(zb_rate * 100.0, 1) if zb_rate is not None else None,
            "max_lbc": eff_max_lbc,
            "lb2_plus_count": int(lb2_plus_count),
            "promo_rate_pct": round(promo_rate * 100.0, 1) if promo_rate is not None else None,
            "prev_zt_cnt": prev_zt_cnt,
            "prev_zt_avg_pct": round(prev_zt_avg_pct, 2) if prev_zt_avg_pct is not None else None,
            "sh_sz_turnover_yi": round(sh_sz_turnover_yuan / 1e8, 1),
            "est_full_day_turnover_yi": round(est_turnover / 1e8, 1),
            "avg_20d_turnover_yi": round(avg_20d_turnover_yuan / 1e8, 1),
            "vol_ratio_20d": round(vol_ratio, 2) if vol_ratio is not None else None,
            "rz_5d_pct": round(rz_5d_pct * 100.0, 2) if rz_5d_pct is not None else None,
        },
        "notes": notes,
    }
