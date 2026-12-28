"""Pre-truncation full-ledger versioned performance metrics & strict verification gap-halt logic."""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Mapping, Sequence

APPROX_PRICING_BASES: frozenset[str] = frozenset(
    {"daily_approx", "approx", "missing_minute_approx", "close_approx", "insufficient_evidence"}
)


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("true", "1", "yes")


def _row_date(row: Mapping[str, Any]) -> str:
    return str(row.get("trade_date") or row.get("tradeDate") or row.get("date") or "")[:10]


def _row_version(row: Mapping[str, Any]) -> str:
    return str(row.get("strategy_rule_version") or row.get("strategyRuleVersion") or "").strip()


def _aggregate_closed_rounds(
    trades: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Aggregate SELL execution rows by round_id into closed round records."""
    by_round: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for idx, t in enumerate(trades):
        side = str(t.get("side") or "").upper()
        if side != "SELL":
            continue
        rid = str(t.get("round_id") or t.get("roundId") or "").strip()
        if not rid:
            rid = str(t.get("trade_id") or t.get("tradeId") or f"LEGACY-{idx}")
        td = _row_date(t)
        ver = _row_version(t)
        w = _to_float(t.get("slot_weight") if "slot_weight" in t else t.get("shares"), 1.0)
        if w <= 0:
            w = 1.0
        ret_pct = _to_float(
            t.get("realized_return_pct")
            if "realized_return_pct" in t
            else (t.get("return_pct") if "return_pct" in t else t.get("returnPct")),
            0.0,
        )
        pnl = _to_float(t.get("realized_pnl") if "realized_pnl" in t else t.get("realizedPnl"), 0.0)
        fee = _to_float(t.get("fee_total") if "fee_total" in t else t.get("feeTotal"), 0.0)
        amb = _to_bool(t.get("path_ambiguous") if "path_ambiguous" in t else t.get("pathAmbiguous"))

        if rid not in by_round:
            by_round[rid] = {
                "round_id": rid,
                "close_date": td,
                "code": str(t.get("code") or ""),
                "strategy_rule_version": ver,
                "weight_sum": 0.0,
                "weighted_ret_sum": 0.0,
                "realized_pnl": 0.0,
                "fee_total": 0.0,
                "path_ambiguous": False,
            }
            order.append(rid)
        rec = by_round[rid]
        if td > rec["close_date"]:
            rec["close_date"] = td
        if ver and not rec["strategy_rule_version"]:
            rec["strategy_rule_version"] = ver
        rec["weight_sum"] += w
        rec["weighted_ret_sum"] += w * ret_pct
        rec["realized_pnl"] += pnl
        rec["fee_total"] += fee
        if amb:
            rec["path_ambiguous"] = True

    rounds: list[dict[str, Any]] = []
    for rid in order:
        rec = by_round[rid]
        ret = (rec["weighted_ret_sum"] / rec["weight_sum"]) if rec["weight_sum"] > 0 else 0.0
        rounds.append(
            {
                "round_id": rid,
                "close_date": rec["close_date"],
                "code": rec["code"],
                "strategy_rule_version": rec["strategy_rule_version"],
                "return_pct": round(ret, 4),
                "realized_pnl": round(rec["realized_pnl"], 2),
                "fee_total": round(rec["fee_total"], 2),
                "path_ambiguous": rec["path_ambiguous"],
            }
        )
    rounds.sort(key=lambda r: (r["close_date"], r["round_id"]))
    return rounds


def _find_first_strict_gap_date(
    nav_rows: Sequence[Mapping[str, Any]],
    trades: Sequence[Mapping[str, Any]],
) -> tuple[str, str]:
    """Return earliest date where missing minute bars forced an approximate pricing branch (or '', '')."""
    gap_candidates: list[tuple[str, str]] = []
    for t in trades:
        pb = str(t.get("pricing_basis") or t.get("pricingBasis") or "").strip().lower()
        if pb in APPROX_PRICING_BASES:
            td = _row_date(t)
            if td:
                gap_candidates.append((td, f"成交记录({t.get('code', '')})缺少分钟行情走近似撮合分支({pb})"))
    for r in nav_rows:
        pb = str(r.get("pricing_basis") or r.get("pricingBasis") or "").strip().lower()
        if pb in APPROX_PRICING_BASES or _to_bool(r.get("strict_gap")):
            td = _row_date(r)
            if td:
                gap_candidates.append((td, f"日终净值记录存在分钟行情缺口({pb or 'strict_gap'})"))
    if not gap_candidates:
        return "", ""
    gap_candidates.sort(key=lambda x: x[0])
    return gap_candidates[0]


def compute_full_ledger_metrics(
    nav_rows: Sequence[Mapping[str, Any]],
    trades: Sequence[Mapping[str, Any]],
    *,
    positions: Sequence[Mapping[str, Any]] | None = None,
    current_strategy_rule_version: str = "",
    snapshot_verification: Mapping[str, Any] | None = None,
    initial_capital: float = 0.0,
    min_verified_days: int = 180,
    min_verified_snapshots: int = 120,
    min_verified_rounds: int = 30,
) -> dict[str, Any]:
    """Compute full-history versioned portfolio metrics BEFORE any [-180:]/[-50:] display truncation.

    Also enforces the strict verification gap-halt rule:
      If missing minute bars force an approximate pricing branch on date G, the strict verification ledger
      halts strictly BEFORE G (stopping strict sample accumulation) until data is backfilled and recomputed.
    """
    sorted_nav = sorted(
        (dict(r) for r in nav_rows if _row_date(r)),
        key=lambda r: _row_date(r),
    )
    sorted_trades = sorted(
        (dict(t) for t in trades),
        key=lambda t: (_row_date(t), str(t.get("exec_time_bj") or t.get("trade_id") or "")),
    )
    cur_ver = str(current_strategy_rule_version or "").strip()

    # 1. Core NAV metrics on FULL un-truncated ledger
    nav_vals = [_to_float(r.get("unit_nav") if "unit_nav" in r else r.get("unitNav"), 1.0) for r in sorted_nav]
    nav_dates = [_row_date(r) for r in sorted_nav]
    nav_days_count = len(sorted_nav)

    cumulative_return_pct: float | None = None
    annualized_return_pct: float | None = None
    span_cal_days = 0
    if nav_days_count >= 1:
        end_nav = nav_vals[-1]
        base_nav = 1.0
        cumulative_return_pct = round((end_nav / base_nav - 1.0) * 100.0, 2)
        if nav_days_count >= 2:
            span_cal_days = max(0, (date.fromisoformat(nav_dates[-1]) - date.fromisoformat(nav_dates[0])).days)
            if span_cal_days >= 60 and end_nav > 0:
                ann = ((end_nav / base_nav) ** (365.0 / float(span_cal_days)) - 1.0) * 100.0
                annualized_return_pct = round(ann, 2)

    # Global max drawdown (all-time peak NEVER resets) & cycle max drawdown
    all_peak = 1.0
    global_max_dd_pct = 0.0
    cycle_max_dd_pct = 0.0
    current_cycle_dd_pct = 0.0
    exposures: list[float] = []
    regime_daily_rets: dict[str, list[float]] = {}

    prev_nav = 1.0
    daily_rets: list[float] = []
    for idx, row in enumerate(sorted_nav):
        nv = nav_vals[idx]
        if nv > all_peak:
            all_peak = nv
        gdd = ((all_peak - nv) / all_peak * 100.0) if all_peak > 0 else 0.0
        recorded_gdd = _to_float(row.get("global_drawdown_pct") if "global_drawdown_pct" in row else row.get("globalDrawdownPct"), 0.0)
        eff_gdd = max(gdd, recorded_gdd)
        if eff_gdd > global_max_dd_pct:
            global_max_dd_pct = eff_gdd

        cdd = _to_float(
            row.get("cycle_drawdown_pct")
            if "cycle_drawdown_pct" in row
            else (row.get("drawdown_pct") if "drawdown_pct" in row else row.get("drawdownPct")),
            gdd,
        )
        if cdd > cycle_max_dd_pct:
            cycle_max_dd_pct = cdd
        current_cycle_dd_pct = cdd

        exp_v = _to_float(row.get("exposure_pct") if "exposure_pct" in row else row.get("exposurePct"), 0.0)
        exposures.append(exp_v)

        if idx > 0 and prev_nav > 0:
            r_day = (nv / prev_nav) - 1.0
            daily_rets.append(r_day)
            reg = str(row.get("market_regime") or row.get("marketRegime") or "unknown").strip().lower() or "unknown"
            regime_daily_rets.setdefault(reg, []).append(r_day)
        prev_nav = nv

    global_max_dd_pct = round(global_max_dd_pct, 2)
    cycle_max_dd_pct = round(cycle_max_dd_pct, 2)
    current_cycle_dd_pct = round(current_cycle_dd_pct, 2)

    # Sharpe (daily simple returns, rf=0, annualized sqrt(252); zero-variance -> None)
    sharpe_ratio: float | None = None
    if len(daily_rets) >= 2:
        mean_r = sum(daily_rets) / len(daily_rets)
        var_r = sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1)
        std_r = math.sqrt(var_r) if var_r > 0 else 0.0
        if std_r > 1e-12:
            sharpe_ratio = round((mean_r / std_r) * math.sqrt(252.0), 3)

    # Calmar (zero drawdown or <60d annualized None -> None)
    calmar_ratio: float | None = None
    if annualized_return_pct is not None and global_max_dd_pct > 1e-9:
        calmar_ratio = round(annualized_return_pct / global_max_dd_pct, 3)

    avg_exposure_pct = round(sum(exposures) / len(exposures), 2) if exposures else 0.0

    # Market regime split returns
    regime_split_returns: dict[str, dict[str, Any]] = {}
    for reg, rlist in sorted(regime_daily_rets.items()):
        comp = 1.0
        for r in rlist:
            comp *= 1.0 + r
        regime_split_returns[reg] = {
            "days": len(rlist),
            "compounded_return_pct": round((comp - 1.0) * 100.0, 2),
        }

    # 2. Closed rounds aggregated by round_id + execution quality / fee drag
    closed_rounds = _aggregate_closed_rounds(sorted_trades)
    closed_count = len(closed_rounds)
    wins = [r["return_pct"] for r in closed_rounds if r["return_pct"] > 0]
    losses = [r["return_pct"] for r in closed_rounds if r["return_pct"] <= 0]
    win_rate_pct = round(len(wins) / closed_count * 100.0, 2) if closed_count > 0 else None
    avg_win = (sum(wins) / len(wins)) if wins else None
    avg_loss = (sum(losses) / len(losses)) if losses else None
    profit_loss_ratio = (
        round(avg_win / abs(avg_loss), 3) if (avg_win is not None and avg_loss is not None and abs(avg_loss) > 1e-12) else None
    )
    expectancy_pct = round(sum(r["return_pct"] for r in closed_rounds) / closed_count, 3) if closed_count > 0 else None

    max_consec_losses = 0
    cur_consec = 0
    for r in closed_rounds:
        if r["return_pct"] <= 0:
            cur_consec += 1
            if cur_consec > max_consec_losses:
                max_consec_losses = cur_consec
        else:
            cur_consec = 0

    exec_trades = [t for t in sorted_trades if str(t.get("side") or "").upper() in ("BUY", "SELL")]
    path_amb_count = sum(
        1 for t in exec_trades if _to_bool(t.get("path_ambiguous") if "path_ambiguous" in t else t.get("pathAmbiguous"))
    )
    path_amb_share_pct = round(path_amb_count / len(exec_trades) * 100.0, 2) if exec_trades else 0.0

    total_fee_yuan = round(
        sum(_to_float(t.get("fee_total") if "fee_total" in t else t.get("feeTotal"), 0.0) for t in exec_trades), 2
    )
    total_fee_rate_pct = round(
        sum(_to_float(t.get("fee_rate_pct") if "fee_rate_pct" in t else t.get("feeRatePct"), 0.0) for t in exec_trades), 4
    )
    if initial_capital > 0:
        fee_drag_pct = round(total_fee_yuan / float(initial_capital) * 100.0, 3)
    else:
        fee_drag_pct = round(total_fee_rate_pct, 3)

    # 3. Strict ledger gap halt rule (missing minute -> approx halts strict sample accumulation BEFORE gap!)
    gap_date, gap_reason = _find_first_strict_gap_date(sorted_nav, sorted_trades)
    strict_halted = bool(gap_date)
    if strict_halted:
        strict_nav = [r for r in sorted_nav if _row_date(r) < gap_date]
        strict_trades = [t for t in sorted_trades if _row_date(t) < gap_date]
    else:
        strict_nav = sorted_nav
        strict_trades = sorted_trades
    strict_rounds = _aggregate_closed_rounds(strict_trades)

    # 4. All-account progress vs Current strategy_rule_version progress + Cross-version open positions
    sv = snapshot_verification or {}
    strict_all_span = (
        max(0, (date.fromisoformat(_row_date(strict_nav[-1])) - date.fromisoformat(_row_date(strict_nav[0]))).days)
        if len(strict_nav) >= 2
        else 0
    )
    all_span_days = strict_all_span if strict_halted else int(sv.get("span_days", span_cal_days))
    all_snap_days = len(strict_nav) if strict_halted else int(sv.get("snapshot_days", len(strict_nav)))
    all_rounds_strict = len(strict_rounds)

    if cur_ver:
        cur_strict_nav = [r for r in strict_nav if _row_version(r) == cur_ver]
        cur_strict_rounds = [r for r in strict_rounds if r["strategy_rule_version"] == cur_ver]
    else:
        cur_strict_nav = strict_nav
        cur_strict_rounds = strict_rounds

    cur_nav_span = 0
    if len(cur_strict_nav) >= 2:
        cur_nav_span = max(0, (date.fromisoformat(_row_date(cur_strict_nav[-1])) - date.fromisoformat(_row_date(cur_strict_nav[0]))).days)
    cur_span_days = cur_nav_span if strict_halted else int(sv.get("current_version_span_days", cur_nav_span))
    cur_snap_days = len(cur_strict_nav) if strict_halted else int(sv.get("current_version_snapshot_days", len(cur_strict_nav)))
    cur_rounds_count = len(cur_strict_rounds)

    all_reached = (
        not strict_halted
        and all_span_days >= min_verified_days
        and all_snap_days >= min_verified_snapshots
        and all_rounds_strict >= min_verified_rounds
    )
    cur_reached = (
        not strict_halted
        and cur_span_days >= min_verified_days
        and cur_snap_days >= min_verified_snapshots
        and cur_rounds_count >= min_verified_rounds
    )

    cross_version_open_positions: list[dict[str, Any]] = []
    for p in positions or []:
        p_ver = _row_version(p)
        if cur_ver and p_ver and p_ver != cur_ver:
            cross_version_open_positions.append(
                {
                    "code": str(p.get("code") or ""),
                    "name": str(p.get("name") or ""),
                    "buy_date": str(p.get("buy_date") or p.get("buyDate") or ""),
                    "strategy_rule_version": p_ver,
                }
            )

    return {
        "nav_days_count": nav_days_count,
        "span_cal_days": span_cal_days,
        "cumulative_return_pct": cumulative_return_pct,
        "annualized_return_pct": annualized_return_pct,
        "global_max_drawdown_pct": global_max_dd_pct,
        "cycle_max_drawdown_pct": cycle_max_dd_pct,
        "current_cycle_drawdown_pct": current_cycle_dd_pct,
        "sharpe_ratio": sharpe_ratio,
        "calmar_ratio": calmar_ratio,
        "closed_rounds_count": closed_count,
        "win_rate_pct": win_rate_pct,
        "profit_loss_ratio": profit_loss_ratio,
        "expectancy_pct": expectancy_pct,
        "max_consecutive_losses": max_consec_losses,
        "avg_exposure_pct": avg_exposure_pct,
        "total_fee_yuan": total_fee_yuan,
        "fee_drag_pct": fee_drag_pct,
        "regime_split_returns": regime_split_returns,
        "exec_trades_count": len(exec_trades),
        "path_ambiguous_count": path_amb_count,
        "path_ambiguous_share_pct": path_amb_share_pct,
        "strict_ledger": {
            "halted": strict_halted,
            "halt_date": gap_date,
            "halt_reason": (
                f"缺分钟行情走近似撮合分支({gap_reason})，严格模拟验证账停在 {gap_date} 之前停止累计严格样本，待补齐数据并从缺口前重算后恢复"
                if strict_halted
                else ""
            ),
            "strict_sample_days": len(strict_nav),
            "strict_closed_rounds": all_rounds_strict,
        },
        "all_account_progress": {
            "span_days": all_span_days,
            "min_days": min_verified_days,
            "snapshot_days": all_snap_days,
            "min_snapshots": min_verified_snapshots,
            "closed_rounds": all_rounds_strict,
            "min_rounds": min_verified_rounds,
            "reached_min_sample_threshold": all_reached,
            "threshold_label": "达到最低统计样本门槛" if all_reached else "未达到最低统计样本门槛",
        },
        "current_version_progress": {
            "strategy_rule_version": cur_ver,
            "span_days": cur_span_days,
            "min_days": min_verified_days,
            "snapshot_days": cur_snap_days,
            "min_snapshots": min_verified_snapshots,
            "closed_rounds": cur_rounds_count,
            "min_rounds": min_verified_rounds,
            "reached_min_sample_threshold": cur_reached,
            "threshold_label": "达到最低统计样本门槛" if cur_reached else "未达到最低统计样本门槛",
        },
        "cross_version_open_positions": cross_version_open_positions,
    }
