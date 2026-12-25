"""Eastmoney BKxxxx board strength (0-100), 4-stage state machine, and hot_history.csv persistence."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

from ashare.calendar import TradingCalendar
from ashare.engine.sentiment import clamp, estimate_full_day_value
from ashare.sources.hot_boards import board_names_match

HOT_HISTORY_COLUMNS: tuple[str, ...] = (
    "trade_date",
    "board_type",
    "board_code",
    "board_name",
    "rank",
    "pct_chg",
    "excess_pct",
    "limit_up_count",
    "turnover_ratio_5d",
    "ths_hot_hit",
    "stage",
    "consecutive_days",
)

STAGE_RETREAT = "退潮"
STAGE_OVERHEAT = "过热"
STAGE_STRENGTHENING = "走强"
STAGE_STARTING = "刚启动"
STAGE_WATCH = "震荡/观察"
STAGE_UNDRILLED = "未下钻"
ATTACK_STAGES: frozenset[str] = frozenset({STAGE_STARTING, STAGE_STRENGTHENING})


def load_hot_history(path: Path) -> list[dict[str, str]]:
    """Read hot_history.csv rows safely (returns empty list if file does not exist)."""
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def upsert_hot_history(path: Path, new_rows: Iterable[Mapping[str, Any]]) -> int:
    """Idempotently upsert rows keyed by (trade_date, board_type, board_code)."""
    existing = load_hot_history(path)
    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in existing:
        k = (str(row.get("trade_date", "")), str(row.get("board_type", "")), str(row.get("board_code", "")))
        if all(k):
            by_key[k] = dict(row)

    for row in new_rows:
        k = (str(row.get("trade_date", "")), str(row.get("board_type", "")), str(row.get("board_code", "")))
        if all(k):
            by_key[k] = {col: row.get(col, "") for col in HOT_HISTORY_COLUMNS}

    ordered = sorted(
        by_key.values(),
        key=lambda r: (
            str(r.get("trade_date", "")),
            str(r.get("board_type", "")),
            int(float(r["rank"])) if str(r.get("rank", "")).strip() else 999,
            str(r.get("board_code", "")),
        ),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(HOT_HISTORY_COLUMNS))
        writer.writeheader()
        for r in ordered:
            writer.writerow({col: r.get(col, "") for col in HOT_HISTORY_COLUMNS})
    return len(ordered)


def compute_board_history_stats(
    history_rows: Iterable[Mapping[str, Any]],
    *,
    board_type: str,
    board_code: str,
    target_trade_date: str,
    today_rank: int | None,
    today_excess_pct: float,
    cal: TradingCalendar | None = None,
) -> dict[str, Any]:
    """Compute consecutive days, prev rank drop, and 5d cumulative excess strictly from trade_date < target_trade_date."""
    # Strict self-read protection: ignore any row on or after target_trade_date.
    prior_rows = [r for r in history_rows if str(r.get("trade_date", "")) < target_trade_date]
    if not prior_rows:
        return {
            "is_cold_start": True,
            "consecutive_days": 1 if today_rank is not None else 0,
            "prev_rank": None,
            "rank_drop": None,
            "excess_5d_sum": round(today_excess_pct, 2),
        }

    distinct_dates = sorted({str(r["trade_date"]) for r in prior_rows if r.get("trade_date")})
    if cal is not None:
        try:
            expected_prev = cal.prev_trading_day(target_trade_date)
        except Exception:  # noqa: BLE001
            expected_prev = distinct_dates[-1]
    else:
        expected_prev = distinct_dates[-1]

    by_date: dict[str, dict[str, Any]] = {}
    for r in prior_rows:
        if str(r.get("board_type", "")) == board_type and str(r.get("board_code", "")) == board_code:
            by_date[str(r["trade_date"])] = dict(r)

    prev_row = by_date.get(expected_prev)
    prev_rank = int(float(prev_row["rank"])) if prev_row and str(prev_row.get("rank", "")).strip() else None

    if prev_rank is None:
        rank_drop = None
    elif today_rank is None:
        # Was in Top 20 yesterday, fell out of Top 20 today -> treat as sharp drop >= 8 ranks.
        rank_drop = max(21 - prev_rank, 8)
    else:
        rank_drop = today_rank - prev_rank

    # Count consecutive trading days walking backward from expected_prev
    consec_prior = 0
    prior_excesses: list[float] = []
    cur_date = expected_prev
    for _ in range(20):
        rec = by_date.get(cur_date)
        if rec is None:
            break
        consec_prior += 1
        try:
            prior_excesses.append(float(rec.get("excess_pct") or 0.0))
        except ValueError:
            prior_excesses.append(0.0)
        if cal is not None:
            try:
                cur_date = cal.prev_trading_day(cur_date)
            except Exception:  # noqa: BLE001
                break
        else:
            idx = distinct_dates.index(cur_date) if cur_date in distinct_dates else -1
            if idx <= 0:
                break
            cur_date = distinct_dates[idx - 1]

    consecutive_days = (consec_prior + 1) if today_rank is not None else 0
    excess_5d_sum = round(today_excess_pct + sum(prior_excesses[:4]), 2)
    return {
        "is_cold_start": False,
        "consecutive_days": consecutive_days,
        "prev_rank": prev_rank,
        "rank_drop": rank_drop,
        "excess_5d_sum": excess_5d_sum,
    }


def classify_board_stage(
    *,
    pct_chg: float,
    excess_pct: float,
    consecutive_days: int,
    excess_5d_sum: float,
    zt_count: int,
    dt_count: int,
    zb_count: int,
    est_vol_ratio_5d: float,
    em_rank: int | None,
    rank_drop: int | None,
    is_cold_start: bool = False,
) -> str:
    """Mutually exclusive 4-stage priority tree: 退潮 > 过热 > 走强 > 刚启动 > 震荡/观察."""
    # 1. 退潮 (Retreat)
    if (
        excess_pct < -0.5
        or (rank_drop is not None and rank_drop >= 8 and pct_chg < 0.0)
        or dt_count >= 2
    ):
        return STAGE_RETREAT

    # 2. 过热 (Overheated)
    total_touch = zt_count + zb_count
    zb_rate = (zb_count / total_touch) if total_touch > 0 else 0.0
    if (
        (consecutive_days >= 5 and excess_5d_sum >= 12.0)
        or (est_vol_ratio_5d >= 2.2 and pct_chg < 0.5)
        or (total_touch >= 4 and zb_rate >= 0.45)
    ):
        return STAGE_OVERHEAT

    # 3. 走强 (Strengthening)
    if (
        2 <= consecutive_days <= 4
        and excess_pct >= 1.0
        and zt_count >= 2
        and est_vol_ratio_5d >= 1.15
    ):
        return STAGE_STRENGTHENING

    # 4. 刚启动 (Starting)
    if (
        (consecutive_days == 1 or (is_cold_start and em_rank is not None and em_rank <= 10))
        and excess_pct >= 1.0
        and est_vol_ratio_5d >= 1.20
        and zt_count >= 1
    ):
        return STAGE_STARTING

    # 5. 震荡/观察 (Fallback, intentionally filters >=5d high-level boards from offense)
    return STAGE_WATCH


def score_board(
    *,
    em_rank: int | None,
    excess_pct: float,
    zt_count: int,
    est_vol_ratio_5d: float,
    ths_hot_hit: bool,
    consecutive_days: int,
) -> float:
    """Compute Eastmoney BKxxxx board strength score (0-100)."""
    rank_val = em_rank if em_rank is not None else 21
    rank_score = 25.0 * clamp((21.0 - rank_val) / 20.0, 0.0, 1.0)
    excess_score = 25.0 * clamp((excess_pct + 0.5) / 4.5, 0.0, 1.0)
    zt_score = 20.0 * clamp(zt_count / 6.0, 0.0, 1.0)
    vol_score = 20.0 * clamp((est_vol_ratio_5d - 0.8) / 1.4, 0.0, 1.0)
    hot_bonus = (5.0 if ths_hot_hit else 0.0) + float(min(max(consecutive_days, 0), 5))
    return round(clamp(rank_score + excess_score + zt_score + vol_score + hot_bonus, 0.0, 100.0), 1)


def select_drilldown_boards(
    rankings: Mapping[str, list[dict[str, Any]]],
    *,
    held_board_codes: Iterable[str] = (),
    concept_top_n: int = 5,
    industry_top_n: int = 3,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Select Top 5 concept + Top 3 industry boards to drill down, plus any missing held board codes."""
    selected: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for btype, limit_n in (("concept", concept_top_n), ("industry", industry_top_n)):
        for b in (rankings.get(btype) or [])[:limit_n]:
            code = str(b.get("board_code", "")).strip()
            if code and code not in seen_codes:
                seen_codes.add(code)
                selected.append(dict(b))

    all_ranked_by_code: dict[str, dict[str, Any]] = {}
    for btype in ("concept", "industry"):
        for b in rankings.get(btype) or []:
            code = str(b.get("board_code", "")).strip()
            if code and code not in all_ranked_by_code:
                all_ranked_by_code[code] = dict(b)

    missing_held_codes: list[str] = []
    for raw_code in held_board_codes:
        bk = str(raw_code or "").strip()
        if not bk or bk in seen_codes:
            continue
        if bk in all_ranked_by_code:
            seen_codes.add(bk)
            selected.append(all_ranked_by_code[bk])
        else:
            seen_codes.add(bk)
            missing_held_codes.append(bk)

    return selected, missing_held_codes


def compute_board_vol_ratio_5d(
    kline_bars: list[dict[str, Any]],
    *,
    today_turnover_yuan: float,
    target_trade_date: str,
    quote_time_bj: str | datetime | None = None,
    is_closed: bool = False,
    fallback_vol_ratio: float | None = None,
) -> float:
    """Compute U-shape extrapolated board turnover ratio vs prior 5 trading days average."""
    prior_bars = [b for b in kline_bars if str(b.get("date", "")) < target_trade_date and float(b.get("amount_yuan", 0)) > 0]
    recent_5 = prior_bars[-5:]
    if not recent_5:
        if fallback_vol_ratio is not None and fallback_vol_ratio > 0:
            return round(float(fallback_vol_ratio), 2)
        return 1.0
    avg_5d = sum(float(b["amount_yuan"]) for b in recent_5) / len(recent_5)
    if avg_5d <= 0:
        if fallback_vol_ratio is not None and fallback_vol_ratio > 0:
            return round(float(fallback_vol_ratio), 2)
        return 1.0
    est_today = estimate_full_day_value(today_turnover_yuan, quote_time_bj, is_closed=is_closed)
    return round(est_today / avg_5d, 2)


def evaluate_boards(
    *,
    rankings: Mapping[str, list[dict[str, Any]]],
    drilled_constituents: Mapping[str, list[dict[str, Any]]],
    drilled_klines: Mapping[str, list[dict[str, Any]]],
    extra_held_quotes: Mapping[str, dict[str, Any]] | None = None,
    ths_hot_boards: Iterable[Mapping[str, Any]] = (),
    zt_codes: Iterable[str] = (),
    dt_codes: Iterable[str] = (),
    zb_codes: Iterable[str] = (),
    benchmark_pct_chg: float = 0.0,
    history_rows: Iterable[Mapping[str, Any]] = (),
    target_trade_date: str,
    quote_time_bj: str | datetime | None = None,
    is_closed: bool = False,
    cal: TradingCalendar | None = None,
    max_attack_boards: int = 3,
) -> dict[str, Any]:
    """Evaluate all Top 20 concept/industry boards + drilled-down boards (including out-of-Top20 held boards)."""
    ths_names = [str(it.get("name", "")) for it in ths_hot_boards if it.get("name")]
    zt_set = {str(c).strip() for c in zt_codes if c}
    dt_set = {str(c).strip() for c in dt_codes if c}
    zb_set = {str(c).strip() for c in zb_codes if c}
    hist_list = list(history_rows)

    history_out: list[dict[str, Any]] = []
    drilled_out: list[dict[str, Any]] = []
    board_lookup: dict[str, dict[str, Any]] = {}

    for btype in ("concept", "industry"):
        for b in rankings.get(btype) or []:
            bk = str(b["board_code"])
            bname = str(b["board_name"])
            rank = int(b["rank"])
            pct_chg = round(float(b.get("pct_chg", 0.0)), 2)
            excess_pct = round(pct_chg - float(benchmark_pct_chg), 2)
            ths_hit = any(board_names_match(bname, tn) for tn in ths_names)

            hstats = compute_board_history_stats(
                hist_list,
                board_type=btype,
                board_code=bk,
                target_trade_date=target_trade_date,
                today_rank=rank,
                today_excess_pct=excess_pct,
                cal=cal,
            )

            if bk in drilled_constituents:
                members = drilled_constituents[bk]
                member_codes = {str(m.get("code", "")).strip() for m in members}
                zt_cnt = len(member_codes & zt_set)
                dt_cnt = len(member_codes & dt_set)
                zb_cnt = len(member_codes & zb_set)
                vol_ratio = compute_board_vol_ratio_5d(
                    drilled_klines.get(bk, []),
                    today_turnover_yuan=float(b.get("turnover_yuan", 0.0)),
                    target_trade_date=target_trade_date,
                    quote_time_bj=quote_time_bj,
                    is_closed=is_closed,
                    fallback_vol_ratio=float(b["volume_ratio"]) if b.get("volume_ratio") is not None else None,
                )
                stage = classify_board_stage(
                    pct_chg=pct_chg,
                    excess_pct=excess_pct,
                    consecutive_days=hstats["consecutive_days"],
                    excess_5d_sum=hstats["excess_5d_sum"],
                    zt_count=zt_cnt,
                    dt_count=dt_cnt,
                    zb_count=zb_cnt,
                    est_vol_ratio_5d=vol_ratio,
                    em_rank=rank,
                    rank_drop=hstats["rank_drop"],
                    is_cold_start=hstats["is_cold_start"],
                )
                strength = score_board(
                    em_rank=rank,
                    excess_pct=excess_pct,
                    zt_count=zt_cnt,
                    est_vol_ratio_5d=vol_ratio,
                    ths_hot_hit=ths_hit,
                    consecutive_days=hstats["consecutive_days"],
                )
                detail = {
                    "board_type": btype,
                    "board_code": bk,
                    "board_name": bname,
                    "rank": rank,
                    "in_top20": True,
                    "pct_chg": pct_chg,
                    "excess_pct": excess_pct,
                    "limit_up_count": zt_cnt,
                    "limit_down_count": dt_cnt,
                    "broken_limit_count": zb_cnt,
                    "turnover_ratio_5d": vol_ratio,
                    "ths_hot_hit": ths_hit,
                    "consecutive_days": hstats["consecutive_days"],
                    "excess_5d_sum": hstats["excess_5d_sum"],
                    "rank_drop": hstats["rank_drop"],
                    "stage": stage,
                    "strength_score": strength,
                }
                drilled_out.append(detail)
                board_lookup[bk] = detail
                history_out.append(
                    {
                        "trade_date": target_trade_date,
                        "board_type": btype,
                        "board_code": bk,
                        "board_name": bname,
                        "rank": rank,
                        "pct_chg": pct_chg,
                        "excess_pct": excess_pct,
                        "limit_up_count": zt_cnt,
                        "turnover_ratio_5d": vol_ratio,
                        "ths_hot_hit": int(ths_hit),
                        "stage": stage,
                        "consecutive_days": hstats["consecutive_days"],
                    }
                )
            else:
                history_out.append(
                    {
                        "trade_date": target_trade_date,
                        "board_type": btype,
                        "board_code": bk,
                        "board_name": bname,
                        "rank": rank,
                        "pct_chg": pct_chg,
                        "excess_pct": excess_pct,
                        "limit_up_count": "",
                        "turnover_ratio_5d": "",
                        "ths_hot_hit": int(ths_hit),
                        "stage": STAGE_UNDRILLED,
                        "consecutive_days": hstats["consecutive_days"],
                    }
                )

    # Evaluate held-position boards that fell out of Top 20 (fetched via fetch_em_single_board_quote)
    for bk, q in (extra_held_quotes or {}).items():
        if bk in board_lookup:
            continue
        pct_chg = round(float(q.get("pct_chg", 0.0)), 2)
        excess_pct = round(pct_chg - float(benchmark_pct_chg), 2)
        members = drilled_constituents.get(bk, [])
        member_codes = {str(m.get("code", "")).strip() for m in members}
        zt_cnt = len(member_codes & zt_set)
        dt_cnt = len(member_codes & dt_set)
        zb_cnt = len(member_codes & zb_set)
        vol_ratio = compute_board_vol_ratio_5d(
            drilled_klines.get(bk, []),
            today_turnover_yuan=float(q.get("turnover_yuan", 0.0)),
            target_trade_date=target_trade_date,
            quote_time_bj=quote_time_bj,
            is_closed=is_closed,
        )
        # Check history under either concept or industry
        h_c = compute_board_history_stats(
            hist_list,
            board_type="concept",
            board_code=bk,
            target_trade_date=target_trade_date,
            today_rank=None,
            today_excess_pct=excess_pct,
            cal=cal,
        )
        h_i = compute_board_history_stats(
            hist_list,
            board_type="industry",
            board_code=bk,
            target_trade_date=target_trade_date,
            today_rank=None,
            today_excess_pct=excess_pct,
            cal=cal,
        )
        hstats = h_c if h_c["prev_rank"] is not None else h_i
        stage = classify_board_stage(
            pct_chg=pct_chg,
            excess_pct=excess_pct,
            consecutive_days=0,
            excess_5d_sum=hstats["excess_5d_sum"],
            zt_count=zt_cnt,
            dt_count=dt_cnt,
            zb_count=zb_cnt,
            est_vol_ratio_5d=vol_ratio,
            em_rank=None,
            rank_drop=hstats["rank_drop"],
            is_cold_start=hstats["is_cold_start"],
        )
        board_lookup[bk] = {
            "board_type": "held_extra",
            "board_code": bk,
            "board_name": str(q.get("board_name") or bk),
            "rank": None,
            "in_top20": False,
            "pct_chg": pct_chg,
            "excess_pct": excess_pct,
            "limit_up_count": zt_cnt,
            "limit_down_count": dt_cnt,
            "broken_limit_count": zb_cnt,
            "turnover_ratio_5d": vol_ratio,
            "ths_hot_hit": False,
            "consecutive_days": 0,
            "excess_5d_sum": hstats["excess_5d_sum"],
            "rank_drop": hstats["rank_drop"],
            "stage": stage,
            "strength_score": score_board(
                em_rank=None,
                excess_pct=excess_pct,
                zt_count=zt_cnt,
                est_vol_ratio_5d=vol_ratio,
                ths_hot_hit=False,
                consecutive_days=0,
            ),
        }

    drilled_sorted = sorted(drilled_out, key=lambda x: (-x["strength_score"], -x["pct_chg"]))
    attack_boards = [b for b in drilled_sorted if b["stage"] in ATTACK_STAGES][:max_attack_boards]
    retreat_boards = [b for b in drilled_sorted if b["stage"] == STAGE_RETREAT]

    return {
        "history_rows": history_out,
        "drilled_boards": drilled_sorted,
        "attack_boards": attack_boards,
        "retreat_boards": retreat_boards,
        "board_lookup": board_lookup,
    }
