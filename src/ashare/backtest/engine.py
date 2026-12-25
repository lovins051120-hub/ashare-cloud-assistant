"""Local offline no-lookahead historical backtest & risk-mechanics stress tester (SH+SZ via baostock).

Design invariants:
- Strictly local offline (never run in GitHub Actions; caches under gitignored data/backtest_cache/).
- Covers SH+SZ A-shares (sh.*/sz.*, including delisted stocks via monthly bs.query_all_stock union;
  baostock does not include BSE/北交所).
- Dual-price alignment: unadjusted raw bars (adjustflag="3") for fills, lot thresholds & limit checks
  (using exchange ex-dividend preclose); standard backward-adjusted bars (adjustflag="1", strictly
  causal) ONLY for SH+SZ Main Board indicators, converted to Day-T unadjusted coordinate via
  raw_ma_equiv = raw_close * (hfq_ma / hfq_close).
- Corporate actions (cash dividends & bonus/transfer shares) applied BEFORE stop-loss/take-profit.
- Never auto-overwrites config/settings.json live composite thresholds.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping

from ashare.account.paper import apply_corporate_actions
from ashare.calendar import TradingCalendar
from ashare.config import DATA_DIR, load_account_config, load_settings
from ashare.engine.screener import (
    calc_buy_fee,
    calc_min_economic_amount,
    calc_sell_fee,
    calc_single_order_size,
    calc_trade_levels,
    roundtrip_fee_pct,
    score_stock_5dim,
)
from ashare.engine.sentiment import clamp
from ashare.sources.market import calc_limit_prices, is_main_board_stock, round_half_up

DEFAULT_CACHE_DIR = DATA_DIR / "backtest_cache"

BENCHMARK_TO_BS_CODE: dict[str, str] = {
    "000001": "sh.000001",
    "000300": "sh.000300",
    "399001": "sz.399001",
    "399006": "sz.399006",
    "000688": "sh.000688",
}


def to_bs_code(code: str) -> str:
    c = str(code).strip()
    if "." in c:
        return c.lower()
    return f"sh.{c}" if c.startswith(("6", "5")) else f"sz.{c}"


def from_bs_code(bs_code: str) -> str:
    return str(bs_code).split(".")[-1].strip()


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or val == "-":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or val == "-":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def compute_proxy_sentiment(
    *,
    up_count: int,
    down_count: int,
    flat_count: int,
    zt_count: int,
    dt_count: int,
    max_lb: int,
    sh_sz_turnover_yuan: float,
    avg_20d_turnover_yuan: float,
) -> float:
    """Daily proxy market sentiment (0-100) per v4 plan:
    breadth(35) + zt/dt net(30) + max_lb(15) + 20d volume ratio(20).
    """
    total = max(up_count + down_count + flat_count, 1)
    up_ratio = up_count / total
    s_breadth = 35.0 * clamp((up_ratio - 0.15) / 0.70, 0.0, 1.0)
    s_zt = 30.0 * clamp((zt_count - dt_count * 2 + 20.0) / 100.0, 0.0, 1.0)
    eff_lb = max_lb if zt_count > 0 else 0
    s_lb = 15.0 * clamp((eff_lb - 1.0) / 6.0, 0.0, 1.0)
    if avg_20d_turnover_yuan > 0 and sh_sz_turnover_yuan > 0:
        vol_ratio = sh_sz_turnover_yuan / avg_20d_turnover_yuan
        s_vol = 20.0 * clamp((vol_ratio - 0.65) / 0.70, 0.0, 1.0)
    else:
        s_vol = 10.0
    return round(clamp(s_breadth + s_zt + s_lb + s_vol, 0.0, 100.0), 1)


def compute_proxy_stock_score(
    *,
    hfq_close: float,
    hfq_ma5: float,
    hfq_ma10: float,
    hfq_ma20: float,
    hfq_high10_close: float,
    vol_ratio_5d: float,
    turnover_rate_pct: float,
    excess_5d_pct: float,
) -> float:
    """Daily proxy stock score (0-100) per v4 plan:
    45*(live_trend_vol_30/30) + 30*(live_turnover_20/20) + 25*clamp((excess_5d_pct+2)/12, 0, 1).
    """
    s5 = score_stock_5dim(
        close=hfq_close,
        ma5=hfq_ma5,
        ma10=hfq_ma10,
        ma20=hfq_ma20,
        high10_close=hfq_high10_close,
        vol_ratio_5d=vol_ratio_5d,
        est_turnover_rate_pct=turnover_rate_pct,
        amount_yuan=1.0,
        main_net_inflow_yuan=None,
        board_main_rank=1,
        lhb_net_buy_yi=None,
    )
    trend_45 = 45.0 * (s5["components"]["trend_vol_30"] / 30.0)
    turn_30 = 30.0 * (s5["components"]["turnover_20"] / 20.0)
    excess_25 = 25.0 * clamp((excess_5d_pct + 2.0) / 12.0, 0.0, 1.0)
    return round(clamp(trend_45 + turn_30 + excess_25, 0.0, 100.0), 1)


def convert_hfq_ma_to_raw(raw_close: float, hfq_close: float, hfq_ma: float) -> float:
    """Convert backward-adjusted MA into Day-T unadjusted coordinate: raw_close * (hfq_ma / hfq_close)."""
    if raw_close <= 0 or hfq_close <= 0 or hfq_ma <= 0:
        return 0.0
    return round_half_up(raw_close * (hfq_ma / hfq_close), 4)


@dataclass
class BacktestDataset:
    """In-memory historical SH+SZ dataset consumed by the pure no-lookahead simulation kernel."""

    trading_days: list[str]
    raw_bars: dict[str, dict[str, dict[str, Any]]]  # code -> {date -> bar}
    hfq_bars: dict[str, dict[str, dict[str, Any]]]  # main_board code -> {date -> bar}
    ipo_dates: dict[str, str]  # code -> YYYY-MM-DD
    dividends: dict[str, list[dict[str, Any]]]  # code -> list of ex-div events
    benchmarks: dict[str, dict[str, dict[str, Any]]]  # bench_code -> {date -> {close, amount}}


def _build_sorted_dates_per_code(bars_by_code: Mapping[str, Mapping[str, dict[str, Any]]]) -> dict[str, list[str]]:
    return {code: sorted(dmap.keys()) for code, dmap in bars_by_code.items()}


def _listed_days_for_backtest(
    code: str,
    trade_date: str,
    ipo_dates: Mapping[str, str],
    cal: TradingCalendar | None,
    code_dates_upto_t: list[str],
) -> int:
    ipo = ipo_dates.get(code, "")
    if ipo and cal is not None:
        try:
            d = cal.listed_trading_days(ipo, trade_date)
            if d is not None:
                return d
        except Exception:  # noqa: BLE001
            pass
    if ipo:
        if trade_date < ipo:
            return 0
        # Approximate trading days from calendar days when outside TradingCalendar start
        diff_cal = (date.fromisoformat(trade_date) - date.fromisoformat(ipo)).days
        return max(len(code_dates_upto_t), int(diff_cal * 0.68))
    return len(code_dates_upto_t)


def run_backtest_simulation(
    dataset: BacktestDataset,
    *,
    start_date: str,
    end_date: str,
    initial_capital: float,
    benchmark_code: str = "000001",
    entry_mode: str = "close_t",
    account_cfg: Mapping[str, Any] | None = None,
    settings_cfg: Mapping[str, Any] | None = None,
    cal: TradingCalendar | None = None,
    max_hold_trading_days: int = 10,
) -> dict[str, Any]:
    """Run strictly causal historical simulation on BacktestDataset.

    entry_mode:
      - 'close_t': approximate 14:35 entry using Day-T unadjusted close (excluding sealed limit-up)
      - 'open_t1': sensitivity check entering Day-(T+1) unadjusted open (excluding one-word limit-up)
    """
    if entry_mode not in ("close_t", "open_t1"):
        raise ValueError(f"Unsupported entry_mode: {entry_mode}")
    if initial_capital <= 0:
        raise ValueError("initial_capital 必须大于 0")

    cfg = account_cfg if account_cfg is not None else load_account_config()
    settings = settings_cfg if settings_cfg is not None else load_settings()
    fees_cfg = cfg["fees"]
    rules_cfg = cfg.get("rules") or {}
    risk_cfg = cfg.get("risk") or {}
    filters_cfg = settings.get("filters") or {}
    strategy_cfg = settings.get("strategy") or {}

    slip = float(fees_cfg.get("slippage_one_way_pct", 0.0010))
    f_max = float(fees_cfg["max_roundtrip_fee_pct"])
    lot_size = int(cfg.get("lot_size", 100))
    max_positions = int(cfg.get("max_positions", 2))
    max_dd_pct = float(risk_cfg.get("max_drawdown_pause_pct", 0.15))
    st_change_date = str(rules_cfg.get("st_limit_change_date") or "2026-07-06")
    a_min = calc_min_economic_amount(fees_cfg)

    min_listed_days = int(filters_cfg.get("min_listed_trading_days", 60))
    min_turnover_5d = float(filters_cfg.get("min_avg_turnover_5d_yuan", 1e8))
    min_tr_pct = float(filters_cfg.get("min_turnover_rate_pct", 1.5))
    sent_min = float(strategy_cfg.get("sentiment_buy_min", 45))
    sent_max = float(strategy_cfg.get("sentiment_buy_max", 82))
    min_stock_score = float(strategy_cfg.get("min_stock_score", 72))

    all_days = sorted(d for d in dataset.trading_days if d <= end_date)
    sim_days = [d for d in all_days if start_date <= d <= end_date]
    if not sim_days:
        raise ValueError(f"回测区间 [{start_date}, {end_date}] 内无交易日")

    # Pre-index strictly causal rolling structures
    bench_map = dataset.benchmarks.get(benchmark_code) or {}
    sh_bench = dataset.benchmarks.get("000001") or {}
    sz_bench = dataset.benchmarks.get("399001") or {}
    raw_dates_by_code = _build_sorted_dates_per_code(dataset.raw_bars)
    hfq_dates_by_code = _build_sorted_dates_per_code(dataset.hfq_bars)

    # Track consecutive limit-up counts across all_days (strictly causal: Day T depends ONLY on <= T)
    prev_lbc: dict[str, int] = {}
    daily_turnover_hist: list[float] = []

    state: dict[str, Any] = {
        "cash": round_half_up(initial_capital, 2),
        "total_shares_units": round_half_up(initial_capital, 2),
        "unit_nav": 1.0,
        "peak_unit_nav": 1.0,
        "current_drawdown_pct": 0.0,
        "buy_paused": False,
        "positions": [],
    }
    pending_t1_buys: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    nav_curve: list[dict[str, Any]] = []
    daily_signals: dict[str, list[str]] = {}
    total_fees_paid = 0.0

    # Benchmark anchor (first sim_day's prev close or close)
    bench_base = 0.0
    bench_dates_seen: list[str] = []

    for td in all_days:
        # Compute daily SH+SZ market turnover strictly on Day td
        sh_amt = float((sh_bench.get(td) or {}).get("amount", 0.0))
        sz_amt = float((sz_bench.get(td) or {}).get("amount", 0.0))
        market_turnover = sh_amt + sz_amt
        if market_turnover <= 0:
            market_turnover = sum(
                float((dmap.get(td) or {}).get("amount", 0.0))
                for dmap in dataset.raw_bars.values()
                if td in dmap
            )

        # Compute SH+SZ breadth, ZT/DT (non-ST & listed >5d), and consecutive limit-up height
        up_cnt = down_cnt = flat_cnt = zt_cnt = dt_cnt = 0
        cur_lbc: dict[str, int] = {}
        zt_today: set[str] = set()

        for code, dmap in dataset.raw_bars.items():
            bar = dmap.get(td)
            if bar is None or _safe_int(bar.get("tradestatus"), 1) != 1 or _safe_float(bar.get("volume")) <= 0:
                continue
            cl = _safe_float(bar.get("close"))
            pc = _safe_float(bar.get("preclose"))
            if cl <= 0 or pc <= 0:
                continue
            if cl > pc + 1e-6:
                up_cnt += 1
            elif cl < pc - 1e-6:
                down_cnt += 1
            else:
                flat_cnt += 1

            is_st = bool(_safe_int(bar.get("isST"), 0))
            if is_st:
                continue
            dates_upto = [x for x in raw_dates_by_code[code] if x <= td]
            listed_d = _listed_days_for_backtest(code, td, dataset.ipo_dates, cal, dates_upto)
            if listed_d <= 5:
                continue

            ld, lu = calc_limit_prices(pc, code, is_st=False, trade_date=td, st_change_date=st_change_date)
            if lu > 0 and cl >= lu - 1e-6:
                zt_cnt += 1
                zt_today.add(code)
                cur_lbc[code] = prev_lbc.get(code, 0) + 1
            elif ld > 0 and cl <= ld + 1e-6:
                dt_cnt += 1

        max_lb = max(cur_lbc.values(), default=0)
        avg_20d = (sum(daily_turnover_hist[-20:]) / len(daily_turnover_hist[-20:])) if daily_turnover_hist else 0.0
        sentiment_score = compute_proxy_sentiment(
            up_count=up_cnt,
            down_count=down_cnt,
            flat_count=flat_cnt,
            zt_count=zt_cnt,
            dt_count=dt_cnt,
            max_lb=max_lb,
            sh_sz_turnover_yuan=market_turnover,
            avg_20d_turnover_yuan=avg_20d,
        )

        prev_lbc = cur_lbc
        if market_turnover > 0:
            daily_turnover_hist.append(market_turnover)
        if td in bench_map and _safe_float(bench_map[td].get("close")) > 0:
            bench_dates_seen.append(td)

        if td < start_date:
            continue

        # Anchor benchmark on first sim day
        b_bar = bench_map.get(td) or {}
        b_close = _safe_float(b_bar.get("close"))
        if bench_base <= 0 and b_close > 0:
            bench_base = _safe_float(b_bar.get("preclose")) or b_close

        # 0. Loading invariants: T+1 unlock & corporate actions BEFORE matching
        for pos in state["positions"]:
            if pos["buy_date"] < td:
                pos["sellable_shares"] = int(pos["shares"])
                pos["hold_days"] = int(pos.get("hold_days", 0)) + 1

        pos_prev_closes = {
            pos["code"]: _safe_float((dataset.raw_bars.get(pos["code"], {}).get(td) or {}).get("preclose"))
            for pos in state["positions"]
        }
        div_rows = apply_corporate_actions(
            state,
            target_trade_date=td,
            position_prev_closes=pos_prev_closes,
            dividend_events_by_code=dataset.dividends,
            existing_trades=trades,
        )
        trades.extend(div_rows)

        # 1. Execute T+1 open_t1 pending buys (queued at end of T-1) BEFORE intraday exits?
        # No: settle existing SELLs first, then execute open_t1 BUYs (T+1 bought today cannot sell today).
        remaining_positions: list[dict[str, Any]] = []
        for pos in list(state["positions"]):
            code = pos["code"]
            bar = (dataset.raw_bars.get(code) or {}).get(td)
            if bar is None or _safe_int(bar.get("tradestatus"), 1) != 1 or _safe_float(bar.get("volume")) <= 0:
                remaining_positions.append(pos)
                continue

            open_p = _safe_float(bar["open"])
            high_p = _safe_float(bar["high"])
            low_p = _safe_float(bar["low"])
            close_p = _safe_float(bar["close"])
            pc = _safe_float(bar.get("preclose") or pos["last_close"])
            is_st_pos = bool(_safe_int(bar.get("isST"), 0))
            ld, lu = calc_limit_prices(pc, code, is_st=is_st_pos, trade_date=td, st_change_date=st_change_date)
            one_word_ld = ld > 0 and high_p <= ld + 1e-6
            closed_ld = ld > 0 and close_p <= ld + 1e-6

            # Compute Day-T raw_ma10_equiv strictly causally from hfq_bars <= td
            raw_ma10_equiv = 0.0
            hfq_dmap = dataset.hfq_bars.get(code) or {}
            hfq_dts = [x for x in hfq_dates_by_code.get(code, []) if x <= td]
            if len(hfq_dts) >= 10 and td in hfq_dmap:
                hfq_closes_10 = [_safe_float(hfq_dmap[x]["close"]) for x in hfq_dts[-10:]]
                hfq_c = hfq_closes_10[-1]
                hfq_ma10 = sum(hfq_closes_10) / 10.0
                raw_ma10_equiv = convert_hfq_ma_to_raw(close_p, hfq_c, hfq_ma10)

            sellable = int(pos["sellable_shares"])
            raw_sell_px: float | None = None
            sell_reason = ""
            trigger_src = ""

            if sellable > 0:
                if one_word_ld:
                    if pos.get("pending_sell_rollover") or open_p <= pos["stop_loss"]:
                        pos["pending_sell_rollover"] = True
                        pos["rollover_reason"] = pos.get("rollover_reason") or "一字跌停卖不出顺延"
                elif pos.get("pending_sell_rollover"):
                    raw_sell_px = open_p
                    trigger_src = "rollover_sell"
                    sell_reason = pos.get("rollover_reason") or "跌停顺延开盘卖出"
                elif open_p <= pos["stop_loss"]:
                    raw_sell_px = open_p
                    trigger_src = "stop_loss"
                    sell_reason = "跳空低开止损"
                elif open_p >= pos["take_profit"]:
                    raw_sell_px = open_p
                    trigger_src = "take_profit"
                    sell_reason = "高开止盈"
                elif low_p <= pos["stop_loss"]:
                    raw_sell_px = pos["stop_loss"]
                    trigger_src = "stop_loss"
                    sell_reason = "盘中触及止损"
                elif high_p >= pos["take_profit"]:
                    raw_sell_px = pos["take_profit"]
                    trigger_src = "take_profit"
                    sell_reason = "盘中达到止盈"
                elif (raw_ma10_equiv > 0 and close_p < raw_ma10_equiv) or int(pos.get("hold_days", 0)) >= max_hold_trading_days:
                    why = "收盘跌破10日线" if (raw_ma10_equiv > 0 and close_p < raw_ma10_equiv) else f"持仓满{max_hold_trading_days}交易日"
                    if closed_ld:
                        pos["pending_sell_rollover"] = True
                        pos["rollover_reason"] = f"{why}(收盘封跌停顺延)"
                    else:
                        raw_sell_px = close_p
                        trigger_src = "close_exit"
                        sell_reason = why

            if raw_sell_px is not None:
                exec_px = max(round_half_up(raw_sell_px * (1.0 - slip), 2), ld) if ld > 0 else round_half_up(raw_sell_px * (1.0 - slip), 2)
                if lu > 0:
                    exec_px = min(exec_px, lu)
                gross = round_half_up(sellable * exec_px, 2)
                f = calc_sell_fee(gross, fees_cfg)
                net_amt = round_half_up(gross - f["total"], 2)
                pnl = round_half_up(net_amt - pos["avg_cost"] * sellable, 2)
                state["cash"] = round_half_up(state["cash"] + net_amt, 2)
                total_fees_paid = round_half_up(total_fees_paid + f["total"], 2)
                trades.append(
                    {
                        "trade_id": f"{td}:SELL:{code}",
                        "trade_date": td,
                        "side": "SELL",
                        "code": code,
                        "shares": sellable,
                        "exec_price": exec_px,
                        "gross_amount": gross,
                        "fee_total": f["total"],
                        "net_amount": net_amt,
                        "realized_pnl": pnl,
                        "trigger_source": trigger_src,
                        "reason": sell_reason,
                    }
                )
            else:
                pos["last_close"] = round_half_up(close_p, 2)
                remaining_positions.append(pos)

        state["positions"] = remaining_positions

        # 2. If entry_mode == 'open_t1', execute signals queued from T-1 at today's open
        if entry_mode == "open_t1" and pending_t1_buys and not state["buy_paused"]:
            cur_mv = sum(p["shares"] * p["last_close"] for p in state["positions"])
            cur_eq = round_half_up(state["cash"] + cur_mv, 2)
            for order in pending_t1_buys:
                if len(state["positions"]) >= max_positions:
                    break
                code = order["code"]
                if any(p["code"] == code for p in state["positions"]):
                    continue
                bar = (dataset.raw_bars.get(code) or {}).get(td)
                if bar is None or _safe_int(bar.get("tradestatus"), 1) != 1 or _safe_float(bar.get("volume")) <= 0:
                    continue
                open_p = _safe_float(bar["open"])
                low_p = _safe_float(bar["low"])
                close_p = _safe_float(bar["close"])
                pc = _safe_float(bar.get("preclose") or open_p)
                ld, lu = calc_limit_prices(pc, code, is_st=False, trade_date=td, st_change_date=st_change_date)
                # Cannot buy one-word limit-up or above chase cap
                if lu > 0 and low_p >= lu - 1e-6:
                    continue
                if order["max_buy_price"] > 0 and open_p > order["max_buy_price"] + 1e-6:
                    continue
                slots_left = max_positions - len(state["positions"])
                sizing = calc_single_order_size(
                    open_p,
                    remaining_cash=state["cash"],
                    remaining_slots=slots_left,
                    total_equity=cur_eq,
                    account_cfg=cfg,
                )
                if not sizing["eligible"]:
                    continue
                exec_px = min(round_half_up(open_p * (1.0 + slip), 2), lu) if lu > 0 else round_half_up(open_p * (1.0 + slip), 2)
                shares = sizing["shares"]
                gross = round_half_up(shares * exec_px, 2)
                f = calc_buy_fee(gross, fees_cfg)
                net_amt = round_half_up(gross + f["total"], 2)
                if net_amt > state["cash"] + 1e-9:
                    continue
                state["cash"] = round_half_up(state["cash"] - net_amt, 2)
                total_fees_paid = round_half_up(total_fees_paid + f["total"], 2)
                lv = calc_trade_levels(
                    ref_price=exec_px,
                    prev_close=pc,
                    code=code,
                    ma5=order["raw_ma5_equiv"],
                    strategy_cfg=strategy_cfg,
                    trade_date=td,
                )
                state["positions"].append(
                    {
                        "code": code,
                        "shares": shares,
                        "sellable_shares": 0,
                        "avg_cost": round_half_up(net_amt / shares, 4),
                        "buy_date": td,
                        "hold_days": 0,
                        "last_close": round_half_up(close_p, 2),
                        "stop_loss": lv["stop_loss"],
                        "take_profit": lv["take_profit"],
                        "pending_sell_rollover": False,
                        "rollover_reason": "",
                    }
                )
                trades.append(
                    {
                        "trade_id": f"{td}:BUY:{code}",
                        "trade_date": td,
                        "side": "BUY",
                        "code": code,
                        "shares": shares,
                        "exec_price": exec_px,
                        "gross_amount": gross,
                        "fee_total": f["total"],
                        "net_amount": net_amt,
                        "realized_pnl": 0.0,
                        "trigger_source": "open_t1",
                        "reason": f"代理分{order['score']:.1f}(次日开盘对照)",
                    }
                )
                if sizing["consolidated"] or (cur_eq >= a_min and state["cash"] < a_min):
                    break
            pending_t1_buys = []

        # 3. Day-T signal generation (strictly using data <= td)
        # Benchmark 5-day return strictly <= td
        bench_5d_pct = 0.0
        if len(bench_dates_seen) >= 6:
            c_now = _safe_float(bench_map[bench_dates_seen[-1]].get("close"))
            c_5 = _safe_float(bench_map[bench_dates_seen[-6]].get("close"))
            if c_5 > 0:
                bench_5d_pct = (c_now - c_5) / c_5 * 100.0

        cur_mv = sum(p["shares"] * p["last_close"] for p in state["positions"])
        cur_eq = round_half_up(state["cash"] + cur_mv, 2)
        slots_left = max(max_positions - len(state["positions"]), 0)
        held_codes = {p["code"] for p in state["positions"]}

        day_candidates: list[dict[str, Any]] = []
        if not state["buy_paused"] and slots_left > 0 and (sent_min <= sentiment_score <= sent_max):
            for code, hfq_dmap in dataset.hfq_bars.items():
                if not is_main_board_stock(code) or code in held_codes:
                    continue
                raw_bar = (dataset.raw_bars.get(code) or {}).get(td)
                hfq_bar = hfq_dmap.get(td)
                if raw_bar is None or hfq_bar is None:
                    continue
                if _safe_int(raw_bar.get("tradestatus"), 1) != 1 or _safe_int(raw_bar.get("isST"), 0) != 0:
                    continue
                raw_close = _safe_float(raw_bar["close"])
                raw_pc = _safe_float(raw_bar.get("preclose") or raw_close)
                amt = _safe_float(raw_bar.get("amount"))
                tr = _safe_float(raw_bar.get("turn"))
                if raw_close <= 0 or raw_pc <= 0 or amt < min_turnover_5d or tr < min_tr_pct:
                    continue

                dates_upto = [x for x in hfq_dates_by_code.get(code, []) if x <= td]
                listed_d = _listed_days_for_backtest(code, td, dataset.ipo_dates, cal, dates_upto)
                if listed_d < min_listed_days or len(dates_upto) < 21:
                    continue

                # Prior 5-day average turnover strictly < td
                prior_5_dates = dates_upto[-6:-1]
                prior_5_amts = [_safe_float((dataset.raw_bars.get(code) or {}).get(d, {}).get("amount")) for d in prior_5_dates]
                avg_5d_amt = sum(prior_5_amts) / len(prior_5_amts) if prior_5_amts else 0.0
                if avg_5d_amt < min_turnover_5d:
                    continue

                # Indicators strictly from hfq_bars <= td
                hfq_closes_20 = [_safe_float(hfq_dmap[d]["close"]) for d in dates_upto[-20:]]
                hfq_c = hfq_closes_20[-1]
                hfq_ma5 = sum(hfq_closes_20[-5:]) / 5.0
                hfq_ma10 = sum(hfq_closes_20[-10:]) / 10.0
                hfq_ma20 = sum(hfq_closes_20) / 20.0
                hfq_high10 = max(_safe_float(hfq_dmap[d]["close"]) for d in dates_upto[-11:-1])
                hfq_c5_ago = _safe_float(hfq_dmap[dates_upto[-6]]["close"])
                stock_5d_pct = ((hfq_c - hfq_c5_ago) / hfq_c5_ago * 100.0) if hfq_c5_ago > 0 else 0.0
                vol_ratio_5d = amt / avg_5d_amt if avg_5d_amt > 0 else 0.0

                score = compute_proxy_stock_score(
                    hfq_close=hfq_c,
                    hfq_ma5=hfq_ma5,
                    hfq_ma10=hfq_ma10,
                    hfq_ma20=hfq_ma20,
                    hfq_high10_close=hfq_high10,
                    vol_ratio_5d=vol_ratio_5d,
                    turnover_rate_pct=tr,
                    excess_5d_pct=stock_5d_pct - bench_5d_pct,
                )
                if score < min_stock_score:
                    continue

                # Limit-up headroom check on Day T unadjusted price
                _, lu = calc_limit_prices(raw_pc, code, is_st=False, trade_date=td, st_change_date=st_change_date)
                if lu > 0 and raw_close >= lu - 1e-6:
                    continue  # Sealed at limit-up: cannot buy
                headroom = (lu - raw_close) / raw_pc if raw_pc > 0 else 0.0
                if headroom < 0.02 - 1e-9:
                    continue

                raw_ma5_equiv = convert_hfq_ma_to_raw(raw_close, hfq_c, hfq_ma5)
                lv = calc_trade_levels(
                    ref_price=raw_close,
                    prev_close=raw_pc,
                    code=code,
                    ma5=raw_ma5_equiv,
                    strategy_cfg=strategy_cfg,
                    trade_date=td,
                )
                day_candidates.append(
                    {
                        "code": code,
                        "score": score,
                        "raw_close": raw_close,
                        "raw_pc": raw_pc,
                        "limit_up": lu,
                        "amount": amt,
                        "raw_ma5_equiv": raw_ma5_equiv,
                        "max_buy_price": lv["max_buy_price"],
                        "stop_loss": lv["stop_loss"],
                        "take_profit": lv["take_profit"],
                    }
                )

        day_candidates.sort(key=lambda x: (-x["score"], -x["amount"], x["code"]))
        daily_signals[td] = [c["code"] for c in day_candidates[:5]]

        if entry_mode == "close_t":
            rem_cash = state["cash"]
            rem_slots = slots_left
            for cand in day_candidates:
                if rem_slots <= 0:
                    break
                sizing = calc_single_order_size(
                    cand["raw_close"],
                    remaining_cash=rem_cash,
                    remaining_slots=rem_slots,
                    total_equity=cur_eq,
                    account_cfg=cfg,
                )
                if not sizing["eligible"]:
                    continue
                exec_px = (
                    min(round_half_up(cand["raw_close"] * (1.0 + slip), 2), cand["limit_up"])
                    if cand["limit_up"] > 0
                    else round_half_up(cand["raw_close"] * (1.0 + slip), 2)
                )
                shares = sizing["shares"]
                gross = round_half_up(shares * exec_px, 2)
                f = calc_buy_fee(gross, fees_cfg)
                net_amt = round_half_up(gross + f["total"], 2)
                if net_amt > state["cash"] + 1e-9:
                    continue
                if roundtrip_fee_pct(gross, fees_cfg) > f_max + 1e-12 and cur_eq >= a_min:
                    continue

                state["cash"] = round_half_up(state["cash"] - net_amt, 2)
                rem_cash = state["cash"]
                rem_slots -= 1
                total_fees_paid = round_half_up(total_fees_paid + f["total"], 2)
                state["positions"].append(
                    {
                        "code": cand["code"],
                        "shares": shares,
                        "sellable_shares": 0,
                        "avg_cost": round_half_up(net_amt / shares, 4),
                        "buy_date": td,
                        "hold_days": 0,
                        "last_close": round_half_up(cand["raw_close"], 2),
                        "stop_loss": cand["stop_loss"],
                        "take_profit": cand["take_profit"],
                        "pending_sell_rollover": False,
                        "rollover_reason": "",
                    }
                )
                trades.append(
                    {
                        "trade_id": f"{td}:BUY:{cand['code']}",
                        "trade_date": td,
                        "side": "BUY",
                        "code": cand["code"],
                        "shares": shares,
                        "exec_price": exec_px,
                        "gross_amount": gross,
                        "fee_total": f["total"],
                        "net_amount": net_amt,
                        "realized_pnl": 0.0,
                        "trigger_source": "close_t",
                        "reason": f"代理分{cand['score']:.1f}(情绪{sentiment_score:.0f})",
                    }
                )
                if sizing["consolidated"] or (cur_eq >= a_min and rem_cash < a_min):
                    break
        else:
            pending_t1_buys = day_candidates[:slots_left]

        # 4. EOD mark-to-market, drawdown pause & benchmark NAV
        eod_mv = round_half_up(sum(p["shares"] * p["last_close"] for p in state["positions"]), 2)
        eod_eq = round_half_up(state["cash"] + eod_mv, 2)
        unit_nav = round(eod_eq / state["total_shares_units"], 6)
        peak_nav = max(state["peak_unit_nav"], unit_nav)
        dd_pct = round(max(0.0, (peak_nav - unit_nav) / peak_nav), 6) if peak_nav > 0 else 0.0
        state["unit_nav"] = unit_nav
        state["peak_unit_nav"] = peak_nav
        state["current_drawdown_pct"] = dd_pct
        if dd_pct > max_dd_pct:
            state["buy_paused"] = True

        bench_nav = round(b_close / bench_base, 6) if (b_close > 0 and bench_base > 0) else 1.0
        nav_curve.append(
            {
                "trade_date": td,
                "equity": eod_eq,
                "unit_nav": unit_nav,
                "drawdown_pct": dd_pct,
                "benchmark_nav": bench_nav,
                "excess_return_pct": round((unit_nav - bench_nav) * 100.0, 2),
                "sentiment": sentiment_score,
                "positions": len(state["positions"]),
                "buy_paused": state["buy_paused"],
            }
        )

    # Summary statistics
    final_nav = nav_curve[-1]["unit_nav"]
    final_bench_nav = nav_curve[-1]["benchmark_nav"]
    total_return_pct = round((final_nav - 1.0) * 100.0, 2)
    bench_return_pct = round((final_bench_nav - 1.0) * 100.0, 2)
    excess_return_pct = round((final_nav - final_bench_nav) * 100.0, 2)
    max_drawdown_pct = round(max(r["drawdown_pct"] for r in nav_curve) * 100.0, 2)

    sell_trades = [t for t in trades if t["side"] == "SELL"]
    wins = [t for t in sell_trades if float(t["realized_pnl"]) > 0]
    losses = [t for t in sell_trades if float(t["realized_pnl"]) <= 0]
    win_rate_pct = round((len(wins) / len(sell_trades)) * 100.0, 1) if sell_trades else 0.0
    avg_win = (sum(float(t["realized_pnl"]) for t in wins) / len(wins)) if wins else 0.0
    avg_loss = (abs(sum(float(t["realized_pnl"]) for t in losses)) / len(losses)) if losses else 0.0
    profit_loss_ratio = round(avg_win / avg_loss, 2) if avg_loss > 0 else 0.0
    fee_drag_pct = round((total_fees_paid / initial_capital) * 100.0, 2)

    bench_name = ((settings.get("benchmark") or {}).get("supported") or {}).get(benchmark_code, {}).get("name", benchmark_code)
    return {
        "start_date": sim_days[0],
        "end_date": sim_days[-1],
        "trading_days_count": len(sim_days),
        "initial_capital": round_half_up(initial_capital, 2),
        "entry_mode": entry_mode,
        "benchmark_code": benchmark_code,
        "benchmark_name": bench_name,
        "final_equity": nav_curve[-1]["equity"],
        "final_nav": round(final_nav, 4),
        "total_return_pct": total_return_pct,
        "benchmark_return_pct": bench_return_pct,
        "excess_return_pct": excess_return_pct,
        "underperformed_benchmark": excess_return_pct < 0,
        "max_drawdown_pct": max_drawdown_pct,
        "triggered_drawdown_pause": bool(state["buy_paused"]),
        "total_buys": sum(1 for t in trades if t["side"] == "BUY"),
        "total_sells": len(sell_trades),
        "win_rate_pct": win_rate_pct,
        "profit_loss_ratio": profit_loss_ratio,
        "total_fees_paid": total_fees_paid,
        "fee_drag_pct": fee_drag_pct,
        "daily_signals": daily_signals,
        "trades": trades,
        "nav_curve": nav_curve,
    }


def format_backtest_report(
    primary_res: Mapping[str, Any],
    *,
    t1_open_res: Mapping[str, Any] | None = None,
) -> str:
    """Render concise Markdown report for reports/backtest_calibration.md (honest scope, zero auto-overwrite)."""
    under_warn = (
        f"\n> [!WARNING]\n> **跑输基准提醒**：当前回测区间累计收益 `{primary_res['total_return_pct']:+.2f}%` "
        f"跑输 {primary_res['benchmark_name']}（`{primary_res['benchmark_return_pct']:+.2f}%`），"
        f"超额收益 `{primary_res['excess_return_pct']:+.2f}%`。\n"
        if primary_res["underperformed_benchmark"]
        else ""
    )

    lines = [
        "# 本机离线历史回测与交易机制压测报告",
        "",
        "> [!NOTE]",
        "> 本报告仅用于在本机验证**共有交易与风控机制**（不复权撮合、除权送转、止损止盈、自定义本金整手费率拖累、15% 回撤熔断与纯量价基线 vs 基准）。",
        "> 东财板块成分历史、同花顺热榜、盘中炸板与公告排雷无法无偏历史拟合，因此本脚本**绝不自动覆写** `config/settings.json` 实盘综合打分阈值；实盘信号在满足 180 自然日且 120 有效快照前继续标注 `【未验证】`。",
        under_warn,
        "## 核心结果汇总",
        "",
        "| 指标 | 主口径（T日收盘近似14:35） |" + (" 敏感性对照（T+1日开盘） |" if t1_open_res else ""),
        "| :--- | ---: |" + (" ---: |" if t1_open_res else ""),
        f"| 回测区间 | {primary_res['start_date']} ~ {primary_res['end_date']} ({primary_res['trading_days_count']}交易日) |" + (f" 同左 |" if t1_open_res else ""),
        f"| 自定义初始本金 | {primary_res['initial_capital']:.2f} 元 |" + (f" {t1_open_res['initial_capital']:.2f} 元 |" if t1_open_res else ""),
        f"| 期末权益 / 净值 | {primary_res['final_equity']:.2f} 元 ({primary_res['final_nav']:.4f}) |" + (f" {t1_open_res['final_equity']:.2f} 元 ({t1_open_res['final_nav']:.4f}) |" if t1_open_res else ""),
        f"| 策略累计收益 | {primary_res['total_return_pct']:+.2f}% |" + (f" {t1_open_res['total_return_pct']:+.2f}% |" if t1_open_res else ""),
        f"| 基准收益（{primary_res['benchmark_name']}） | {primary_res['benchmark_return_pct']:+.2f}% |" + (f" {t1_open_res['benchmark_return_pct']:+.2f}% |" if t1_open_res else ""),
        f"| 超额收益 | {primary_res['excess_return_pct']:+.2f}% |" + (f" {t1_open_res['excess_return_pct']:+.2f}% |" if t1_open_res else ""),
        f"| 最大回撤 | {primary_res['max_drawdown_pct']:.2f}% |" + (f" {t1_open_res['max_drawdown_pct']:.2f}% |" if t1_open_res else ""),
        f"| 是否触发15%熔断 | {'是' if primary_res['triggered_drawdown_pause'] else '否'} |" + (f" {'是' if t1_open_res['triggered_drawdown_pause'] else '否'} |" if t1_open_res else ""),
        f"| 买入/卖出笔数 | {primary_res['total_buys']} / {primary_res['total_sells']} |" + (f" {t1_open_res['total_buys']} / {t1_open_res['total_sells']} |" if t1_open_res else ""),
        f"| 胜率 / 盈亏比 | {primary_res['win_rate_pct']:.1f}% / {primary_res['profit_loss_ratio']:.2f} |" + (f" {t1_open_res['win_rate_pct']:.1f}% / {t1_open_res['profit_loss_ratio']:.2f} |" if t1_open_res else ""),
        f"| 累计手续费（费率拖累） | {primary_res['total_fees_paid']:.2f} 元 ({primary_res['fee_drag_pct']:.2f}%) |" + (f" {t1_open_res['total_fees_paid']:.2f} 元 ({t1_open_res['fee_drag_pct']:.2f}%) |" if t1_open_res else ""),
    ]
    return "\n".join(lines) + "\n"


class BaostockDataLoader:
    """Resumable single-threaded baostock SH+SZ data fetcher cached under data/backtest_cache/."""

    def __init__(self, cache_dir: Path = DEFAULT_CACHE_DIR) -> None:
        self.cache_dir = cache_dir
        self._bs = None

    def _login(self) -> Any:
        import baostock as bs  # Lazy import so Actions runtime stays zero-bloat

        self._bs = bs
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError(f"baostock login failed: {lg.error_msg}")
        return bs

    def _reconnect(self) -> Any:
        if self._bs is not None:
            try:
                self._bs.logout()
            except Exception:  # noqa: BLE001
                pass
        return self._login()

    def _query_rows(self, query_fn, *args, **kwargs) -> tuple[list[str], list[list[str]]]:
        for attempt in range(2):
            rs = query_fn(*args, **kwargs)
            if rs.error_code == "0":
                rows: list[list[str]] = []
                while rs.next():
                    rows.append(rs.get_row_data())
                return list(rs.fields), rows
            if attempt == 0:
                self._reconnect()
        raise RuntimeError(f"baostock query failed: {rs.error_msg}")

    def load_dataset(
        self,
        *,
        start_date: str,
        end_date: str,
        cal: TradingCalendar,
        max_stocks: int | None = None,
    ) -> BacktestDataset:
        """Download/resume SH+SZ monthly union (incl. delisted), IPO dates, dividends, raw & Main-Board HFQ bars."""
        bs = self._login()
        try:
            # Lookback 60 calendar days before start_date for 20-day MAs & volume baseline
            fetch_start = (date.fromisoformat(start_date) - timedelta(days=90)).isoformat()
            trading_days = [d for d in cal._days if fetch_start <= d <= end_date]

            # 1. Monthly stock union (SH+SZ incl. delisted) to prevent survivorship bias
            uni_cache = self.cache_dir / f"universe_{start_date}_{end_date}.json"
            if uni_cache.exists():
                all_bs_codes = json.loads(uni_cache.read_text(encoding="utf-8"))
            else:
                sample_dates: list[str] = []
                seen_ym: set[str] = set()
                for d in trading_days:
                    ym = d[:7]
                    if ym not in seen_ym:
                        seen_ym.add(ym)
                        sample_dates.append(d)
                if trading_days and trading_days[-1] not in sample_dates:
                    sample_dates.append(trading_days[-1])

                union_set: set[str] = set()
                for sd in sample_dates:
                    _, rows = self._query_rows(bs.query_all_stock, day=sd)
                    for r in rows:
                        bc = str(r[0]).lower()
                        c6 = from_bs_code(bc)
                        if bc.startswith(("sh.60", "sh.68", "sz.00", "sz.30")) and len(c6) == 6:
                            union_set.add(bc)
                all_bs_codes = sorted(union_set)
                uni_cache.parent.mkdir(parents=True, exist_ok=True)
                uni_cache.write_text(json.dumps(all_bs_codes, ensure_ascii=False), encoding="utf-8")

            if max_stocks is not None:
                all_bs_codes = all_bs_codes[:max_stocks]

            # 2. IPO dates cache via query_stock_basic
            ipo_cache = self.cache_dir / "ipo_dates.json"
            ipo_dates: dict[str, str] = json.loads(ipo_cache.read_text(encoding="utf-8")) if ipo_cache.exists() else {}
            missing_ipo = [bc for bc in all_bs_codes if from_bs_code(bc) not in ipo_dates]
            for bc in missing_ipo:
                _, rows = self._query_rows(bs.query_stock_basic, code=bc)
                if rows and len(rows[0]) >= 3:
                    ipo_dates[from_bs_code(bc)] = str(rows[0][2])[:10]
            if missing_ipo:
                ipo_cache.parent.mkdir(parents=True, exist_ok=True)
                ipo_cache.write_text(json.dumps(ipo_dates, ensure_ascii=False), encoding="utf-8")

            # 3. 5 benchmarks
            benchmarks: dict[str, dict[str, dict[str, Any]]] = {}
            for bcode, bs_bcode in BENCHMARK_TO_BS_CODE.items():
                cp = self.cache_dir / "benchmarks" / f"{bcode}_{fetch_start}_{end_date}.csv"
                benchmarks[bcode] = self._load_or_fetch_kline_csv(
                    bs,
                    bs_bcode,
                    fetch_start,
                    end_date,
                    adjustflag="3",
                    fields="date,open,high,low,close,preclose,volume,amount",
                    cache_path=cp,
                )

            # 4. Raw bars (all SH+SZ) + HFQ bars & dividends (Main Board 60/00 ONLY -> cuts RPCs in half!)
            raw_bars: dict[str, dict[str, dict[str, Any]]] = {}
            hfq_bars: dict[str, dict[str, dict[str, Any]]] = {}
            dividends: dict[str, list[dict[str, Any]]] = {}
            years = list(range(int(start_date[:4]), int(end_date[:4]) + 1))

            for bc in all_bs_codes:
                c6 = from_bs_code(bc)
                raw_cp = self.cache_dir / "raw" / f"{c6}_{fetch_start}_{end_date}.csv"
                raw_bars[c6] = self._load_or_fetch_kline_csv(
                    bs,
                    bc,
                    fetch_start,
                    end_date,
                    adjustflag="3",
                    fields="date,open,high,low,close,preclose,volume,amount,turn,tradestatus,isST",
                    cache_path=raw_cp,
                )
                if is_main_board_stock(c6):
                    hfq_cp = self.cache_dir / "hfq" / f"{c6}_{fetch_start}_{end_date}.csv"
                    hfq_bars[c6] = self._load_or_fetch_kline_csv(
                        bs,
                        bc,
                        fetch_start,
                        end_date,
                        adjustflag="1",
                        fields="date,open,high,low,close,preclose,volume,amount",
                        cache_path=hfq_cp,
                    )
                    div_cp = self.cache_dir / "dividends" / f"{c6}_{years[0]}_{years[-1]}.json"
                    dividends[c6] = self._load_or_fetch_dividends(bs, bc, years, div_cp)

            return BacktestDataset(
                trading_days=trading_days,
                raw_bars=raw_bars,
                hfq_bars=hfq_bars,
                ipo_dates=ipo_dates,
                dividends=dividends,
                benchmarks=benchmarks,
            )
        finally:
            try:
                bs.logout()
            except Exception:  # noqa: BLE001
                pass

    def _load_or_fetch_kline_csv(
        self,
        bs: Any,
        bs_code: str,
        start_date: str,
        end_date: str,
        *,
        adjustflag: str,
        fields: str,
        cache_path: Path,
    ) -> dict[str, dict[str, Any]]:
        if cache_path.exists():
            with cache_path.open("r", encoding="utf-8", newline="") as fh:
                return {r["date"]: r for r in csv.DictReader(fh) if r.get("date")}

        hdrs, rows = self._query_rows(
            bs.query_history_k_data_plus,
            bs_code,
            fields,
            start_date=start_date,
            end_date=end_date,
            frequency="d",
            adjustflag=adjustflag,
        )
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(hdrs)
            w.writerows(rows)
        return {r[0]: dict(zip(hdrs, r)) for r in rows if r and r[0]}

    def _load_or_fetch_dividends(
        self,
        bs: Any,
        bs_code: str,
        years: list[int],
        cache_path: Path,
    ) -> list[dict[str, Any]]:
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
        events: list[dict[str, Any]] = []
        c6 = from_bs_code(bs_code)
        for yr in years:
            hdrs, rows = self._query_rows(bs.query_dividend_data, code=bs_code, year=str(yr), yearType="operate")
            for row in rows:
                rec = dict(zip(hdrs, row))
                ex_dt = str(rec.get("dividOperateDate") or "")[:10]
                if not ex_dt:
                    continue
                cash_ps = _safe_float(rec.get("dividCashPsBeforeTax"))
                stock_ps = _safe_float(rec.get("dividStocksPs")) + _safe_float(rec.get("dividReserveToStockPs"))
                if cash_ps > 0 or stock_ps > 0:
                    events.append(
                        {
                            "code": c6,
                            "ex_dividend_date": ex_dt,
                            "cash_div_per_share": cash_ps,
                            "stock_div_per_share": stock_ps,
                            "plan_profile": f"派{cash_ps}送转{stock_ps}",
                        }
                    )
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
        return events
