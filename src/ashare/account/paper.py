"""Paper trading account ledger, T+1/corporate-action/suspension handling, EOD settlement, and unitized NAV."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ashare.config import DATA_DIR, load_account_config, load_settings, now_beijing, resolve_initial_capital
from ashare.engine.screener import (
    calc_buy_fee,
    calc_min_economic_amount,
    calc_sell_fee,
    roundtrip_fee_pct,
)
from ashare.sources.market import calc_limit_prices, round_half_up

DEFAULT_ACCOUNT_DIR = DATA_DIR / "paper_account"

TRADES_CSV_COLUMNS: tuple[str, ...] = (
    "trade_id",
    "trade_date",
    "side",
    "code",
    "name",
    "shares",
    "exec_price",
    "gross_amount",
    "commission",
    "transfer_fee",
    "stamp_duty",
    "slippage_cost",
    "net_amount",
    "realized_pnl",
    "trigger_source",
    "reason",
)

NAV_CSV_COLUMNS: tuple[str, ...] = (
    "trade_date",
    "cash",
    "market_value",
    "total_equity",
    "total_units",
    "unit_nav",
    "peak_unit_nav",
    "drawdown_pct",
    "benchmark_code",
    "benchmark_nav",
    "excess_return_pct",
    "positions_count",
    "buy_paused",
)


class PaperAccountError(ValueError):
    """Raised on invalid manual sync or account state operations."""


def state_path(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> Path:
    return account_dir / "state.json"


def trades_path(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> Path:
    return account_dir / "trades.csv"


def nav_path(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> Path:
    return account_dir / "nav_history.csv"


def init_account_state(initial_capital: float, *, as_of_date: str) -> dict[str, Any]:
    """Create a brand-new empty paper account state for an arbitrary custom capital."""
    cap = round_half_up(initial_capital, 2)
    if cap <= 0:
        raise PaperAccountError(f"初始本金必须大于 0，当前为 {cap}")
    return {
        "schema_version": 1,
        "as_of_date": as_of_date,
        "last_slot": "init",
        "last_run_id": f"{as_of_date}:init",
        "initial_capital": cap,
        "cash": cap,
        "total_shares_units": cap,
        "unit_nav": 1.0,
        "peak_unit_nav": 1.0,
        "current_drawdown_pct": 0.0,
        "buy_paused": False,
        "pause_reason": "",
        "unlocked_at": None,
        "benchmark_base_closes": {},
        "positions": [],
        "pending_orders": [],
    }


def load_account_state(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> dict[str, Any] | None:
    p = state_path(account_dir)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def save_account_state(state: Mapping[str, Any], account_dir: Path = DEFAULT_ACCOUNT_DIR) -> Path:
    p = state_path(account_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def load_or_init_account(
    account_dir: Path = DEFAULT_ACCOUNT_DIR,
    account_cfg: Mapping[str, Any] | None = None,
    *,
    as_of_date: str | None = None,
    cli_capital: float | int | str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Return (state, created_new). Once state.json exists, it is the sole runtime SSOT."""
    existing = load_account_state(account_dir)
    if existing is not None:
        return existing, False

    cfg = account_cfg if account_cfg is not None else load_account_config()
    cap = resolve_initial_capital(cfg, cli_capital=cli_capital, state_cfg=None, env=env)
    dt_str = as_of_date or now_beijing().strftime("%Y-%m-%d")
    state = init_account_state(cap, as_of_date=dt_str)
    return state, True


def load_trades_csv(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> list[dict[str, str]]:
    p = trades_path(account_dir)
    if not p.exists():
        return []
    with p.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _next_audit_trade_id(existing_rows: Iterable[Mapping[str, Any]], trade_date: str, action_tag: str) -> str:
    prefix = f"{trade_date}:{action_tag}:"
    max_seq = 0
    for row in existing_rows:
        tid = str(row.get("trade_id", ""))
        if tid.startswith(prefix):
            tail = tid[len(prefix) :]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1}"


def upsert_trades_csv(new_rows: Iterable[Mapping[str, Any]], account_dir: Path = DEFAULT_ACCOUNT_DIR) -> int:
    """Idempotently upsert trade/audit rows keyed by trade_id."""
    existing = load_trades_csv(account_dir)
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in existing:
        tid = str(row.get("trade_id", "")).strip()
        if tid:
            if tid not in by_id:
                order.append(tid)
            by_id[tid] = dict(row)

    for row in new_rows:
        tid = str(row.get("trade_id", "")).strip()
        if tid:
            if tid not in by_id:
                order.append(tid)
            by_id[tid] = {col: row.get(col, "") for col in TRADES_CSV_COLUMNS}

    p = trades_path(account_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(TRADES_CSV_COLUMNS))
        writer.writeheader()
        for tid in order:
            r = by_id[tid]
            writer.writerow({col: r.get(col, "") for col in TRADES_CSV_COLUMNS})
    return len(order)


def load_nav_csv(account_dir: Path = DEFAULT_ACCOUNT_DIR) -> list[dict[str, str]]:
    p = nav_path(account_dir)
    if not p.exists():
        return []
    with p.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def upsert_nav_csv(row: Mapping[str, Any], account_dir: Path = DEFAULT_ACCOUNT_DIR) -> int:
    """Idempotently upsert daily NAV record keyed by trade_date."""
    existing = load_nav_csv(account_dir)
    by_date: dict[str, dict[str, Any]] = {}
    for r in existing:
        td = str(r.get("trade_date", "")).strip()
        if td:
            by_date[td] = dict(r)

    td_new = str(row.get("trade_date", "")).strip()
    if td_new:
        by_date[td_new] = {col: row.get(col, "") for col in NAV_CSV_COLUMNS}

    p = nav_path(account_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(NAV_CSV_COLUMNS))
        writer.writeheader()
        for td in sorted(by_date):
            r = by_date[td]
            writer.writerow({col: r.get(col, "") for col in NAV_CSV_COLUMNS})
    return len(by_date)


def apply_t_plus_one_unlock(state: dict[str, Any], target_trade_date: str) -> None:
    """Idempotent loading invariant: any position bought before target_trade_date is fully sellable."""
    for pos in state.get("positions") or []:
        if str(pos.get("buy_date", "")) < target_trade_date:
            pos["sellable_shares"] = int(pos["shares"])


def set_pending_orders(
    state: dict[str, Any],
    orders: list[dict[str, Any]],
    *,
    target_trade_date: str,
) -> None:
    """Replace pending_orders for target_trade_date (prevents duplicates on --force close_decision reruns)."""
    kept = [o for o in (state.get("pending_orders") or []) if str(o.get("trade_date", "")) != target_trade_date]
    kept.extend(dict(o) for o in orders)
    state["pending_orders"] = kept
    state["as_of_date"] = target_trade_date
    state["last_slot"] = "close_decision"
    state["last_run_id"] = f"{target_trade_date}:close_decision"


def apply_corporate_actions(
    state: dict[str, Any],
    *,
    target_trade_date: str,
    position_prev_closes: Mapping[str, float],
    dividend_events_by_code: Mapping[str, list[dict[str, Any]]] | None = None,
    dividend_fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
    existing_trades: Iterable[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Adjust positions & cash for ex-dividend / bonus / transfer shares BEFORE stop-loss/take-profit checks.

    Prevents false stop-loss triggers, false 15% drawdown pauses, and missing dividend cash/bonus shares.
    Idempotent per (position, target_trade_date) via pos['last_ex_div_date'].
    """
    audit_rows: list[dict[str, Any]] = []
    all_existing = list(existing_trades)

    for pos in state.get("positions") or []:
        code = str(pos["code"])
        if str(pos.get("last_ex_div_date") or "") == target_trade_date:
            continue

        last_close = float(pos.get("last_close") or 0.0)
        prev_close = float(position_prev_closes.get(code) or 0.0)

        # Look for explicit corporate action event on target_trade_date
        events: list[dict[str, Any]] = []
        if dividend_events_by_code is not None and code in dividend_events_by_code:
            events = list(dividend_events_by_code[code])
        elif (
            dividend_fetcher is not None
            and last_close > 0
            and prev_close > 0
            and abs(prev_close - last_close) > 0.005
        ):
            try:
                events = list(dividend_fetcher(code))
            except Exception:  # noqa: BLE001 - fall back to price-ratio adjustment below
                events = []

        matched = next((ev for ev in events if str(ev.get("ex_dividend_date", "")) == target_trade_date), None)
        has_gap = last_close > 0 and prev_close > 0 and (last_close - prev_close) > 0.005

        if matched is None and not has_gap:
            continue

        old_shares = int(pos["shares"])
        if old_shares <= 0:
            continue

        if matched is not None:
            cash_per_share = float(matched.get("cash_div_per_share") or 0.0)
            stock_per_share = float(matched.get("stock_div_per_share") or 0.0)
            cash_div_total = round_half_up(old_shares * cash_per_share, 2)
            new_shares = int(round_half_up(old_shares * (1.0 + stock_per_share), 0))
            if prev_close > 0 and last_close > 0:
                ex_factor = prev_close / last_close
            else:
                ex_factor = 1.0 / (1.0 + stock_per_share) if (1.0 + stock_per_share) > 0 else 1.0
            reason = (
                f"除权除息调整(每股派{cash_per_share:.4f}元, 送转{stock_per_share:.4f}股"
                f"{' ' + matched['plan_profile'] if matched.get('plan_profile') else ''})"
            )
        else:
            # Fallback when RPT_SHAREBONUS_DET is unavailable: preserve total equity continuity and scale stops.
            ex_factor = prev_close / last_close
            if not (0.05 <= ex_factor < 1.0):
                continue
            cash_div_total = round_half_up((last_close - prev_close) * old_shares, 2)
            new_shares = old_shares
            reason = f"除权缺口兜底调整(前收{last_close:.2f}->{prev_close:.2f}, 因子{ex_factor:.4f})"

        state["cash"] = round_half_up(float(state["cash"]) + cash_div_total, 2)
        new_avg_cost = round_half_up(
            max(0.01, (float(pos["avg_cost"]) * old_shares - cash_div_total) / max(new_shares, 1)),
            4,
        )
        pos["shares"] = new_shares
        if str(pos.get("buy_date", "")) < target_trade_date:
            pos["sellable_shares"] = new_shares
        pos["avg_cost"] = new_avg_cost
        if float(pos.get("stop_loss") or 0.0) > 0:
            pos["stop_loss"] = round_half_up(float(pos["stop_loss"]) * ex_factor, 2)
        if float(pos.get("take_profit") or 0.0) > 0:
            pos["take_profit"] = round_half_up(float(pos["take_profit"]) * ex_factor, 2)
        if prev_close > 0:
            pos["last_close"] = round_half_up(prev_close, 2)
        pos["last_ex_div_date"] = target_trade_date

        tid = _next_audit_trade_id(all_existing + audit_rows, target_trade_date, "DIVIDEND")
        audit_rows.append(
            {
                "trade_id": tid,
                "trade_date": target_trade_date,
                "side": "DIVIDEND",
                "code": code,
                "name": str(pos.get("name") or code),
                "shares": new_shares - old_shares,
                "exec_price": round_half_up(prev_close if prev_close > 0 else last_close, 2),
                "gross_amount": cash_div_total,
                "commission": 0.0,
                "transfer_fee": 0.0,
                "stamp_duty": 0.0,
                "slippage_cost": 0.0,
                "net_amount": cash_div_total,
                "realized_pnl": 0.0,
                "trigger_source": "dividend",
                "reason": reason,
            }
        )

    return audit_rows


def _recompute_equity_and_nav(
    state: dict[str, Any],
    *,
    price_by_code: Mapping[str, float] | None = None,
    max_drawdown_pause_pct: float = 0.15,
    update_drawdown_pause: bool = True,
) -> dict[str, float]:
    mv = 0.0
    for pos in state.get("positions") or []:
        code = str(pos["code"])
        px = float((price_by_code or {}).get(code) or pos.get("last_close") or pos["avg_cost"])
        mv += int(pos["shares"]) * px
    market_value = round_half_up(mv, 2)
    cash = round_half_up(float(state["cash"]), 2)
    total_equity = round_half_up(cash + market_value, 2)
    units = float(state.get("total_shares_units") or 0.0)
    unit_nav = round(total_equity / units, 6) if units > 0 else 1.0
    peak_nav = max(float(state.get("peak_unit_nav") or 1.0), unit_nav)
    dd_pct = round(max(0.0, (peak_nav - unit_nav) / peak_nav), 6) if peak_nav > 0 else 0.0

    state["cash"] = cash
    state["unit_nav"] = unit_nav
    state["peak_unit_nav"] = peak_nav
    state["current_drawdown_pct"] = dd_pct
    if update_drawdown_pause and dd_pct > max_drawdown_pause_pct and not state.get("buy_paused"):
        state["buy_paused"] = True
        state["pause_reason"] = f"单位净值回撤{dd_pct*100:.2f}%超过{max_drawdown_pause_pct*100:.0f}%红线，自动暂停新买入"

    return {
        "cash": cash,
        "market_value": market_value,
        "total_equity": total_equity,
        "unit_nav": unit_nav,
        "peak_unit_nav": peak_nav,
        "drawdown_pct": dd_pct,
    }


def _anchor_benchmarks_and_excess(
    state: dict[str, Any],
    *,
    benchmark_closes: Mapping[str, float],
    benchmark_prev_closes: Mapping[str, float] | None,
    default_benchmark_code: str,
) -> tuple[float, float]:
    bases = state.setdefault("benchmark_base_closes", {})
    prev_map = benchmark_prev_closes or {}
    for code, close_px in benchmark_closes.items():
        if code not in bases and close_px and float(close_px) > 0:
            # Anchor lazily to first trading day's prev_close so day-1 excess return is immediately meaningful.
            anchor = float(prev_map.get(code) or close_px)
            if anchor > 0:
                bases[code] = round_half_up(anchor, 4)

    b_close = float(benchmark_closes.get(default_benchmark_code) or 0.0)
    b_base = float(bases.get(default_benchmark_code) or 0.0)
    benchmark_nav = round(b_close / b_base, 6) if (b_close > 0 and b_base > 0) else 1.0
    excess_pct = round((float(state["unit_nav"]) - benchmark_nav) * 100.0, 2)
    return benchmark_nav, excess_pct


def settle_afterhours(
    state: dict[str, Any],
    *,
    target_trade_date: str,
    daily_bars_by_code: Mapping[str, Mapping[str, Any] | None],
    zt_codes: Iterable[str] = (),
    benchmark_closes: Mapping[str, float] = {},
    benchmark_prev_closes: Mapping[str, float] | None = None,
    account_cfg: Mapping[str, Any] | None = None,
    settings_cfg: Mapping[str, Any] | None = None,
    dividend_events_by_code: Mapping[str, list[dict[str, Any]]] | None = None,
    dividend_fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
    account_dir: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run deterministic 20:30 EOD settlement: corporate actions -> SELLs -> BUYs -> NAV & persistence."""
    if not force and str(state.get("last_run_id", "")) == f"{target_trade_date}:afterhours":
        return {
            "skipped_idempotent": True,
            "trades_today": [],
            "voided_orders": [],
            "suspended_codes": [],
            "nav_row": None,
            "state": state,
        }

    cfg = account_cfg if account_cfg is not None else load_account_config()
    settings = settings_cfg if settings_cfg is not None else load_settings()
    fees_cfg = cfg["fees"]
    slip = float(fees_cfg.get("slippage_one_way_pct", 0.0010))
    f_max = float(fees_cfg["max_roundtrip_fee_pct"])
    lot_size = int(cfg.get("lot_size", 100))
    max_positions = int(cfg.get("max_positions", 2))
    max_dd_pct = float((cfg.get("risk") or {}).get("max_drawdown_pause_pct", 0.15))
    a_min = calc_min_economic_amount(fees_cfg)
    st_change_date = str((cfg.get("rules") or {}).get("st_limit_change_date") or "2026-07-06")
    default_bench = str((settings.get("benchmark") or {}).get("default") or "000001")

    existing_trades = load_trades_csv(account_dir) if account_dir is not None else []
    zt_set = {str(c).strip() for c in zt_codes if c}

    # 0. Loading invariants: T+1 unlock & corporate actions
    apply_t_plus_one_unlock(state, target_trade_date)

    pos_prev_closes: dict[str, float] = {}
    for pos in state.get("positions") or []:
        code = str(pos["code"])
        bar = daily_bars_by_code.get(code)
        if bar and float(bar.get("prev_close") or 0.0) > 0:
            pos_prev_closes[code] = float(bar["prev_close"])

    trades_today: list[dict[str, Any]] = []
    div_rows = apply_corporate_actions(
        state,
        target_trade_date=target_trade_date,
        position_prev_closes=pos_prev_closes,
        dividend_events_by_code=dividend_events_by_code,
        dividend_fetcher=dividend_fetcher,
        existing_trades=existing_trades,
    )
    trades_today.extend(div_rows)

    pending_orders = list(state.get("pending_orders") or [])
    pending_sell_by_code = {
        str(o["code"]): o
        for o in pending_orders
        if str(o.get("side", "")).upper() == "SELL"
    }

    # 1. Settle ALL SELLs strictly BEFORE BUYs
    remaining_positions: list[dict[str, Any]] = []
    suspended_codes: list[str] = []

    for pos in list(state.get("positions") or []):
        code = str(pos["code"])
        shares = int(pos["shares"])
        sellable = int(pos.get("sellable_shares", 0))
        bar = daily_bars_by_code.get(code)

        # Explicit suspension detection: missing bar or zero volume/amount -> keep at last_close, never Fatal.
        is_suspended = (
            bar is None
            or bool(bar.get("suspended"))
            or (float(bar.get("volume_lots") or 0.0) <= 0 and float(bar.get("amount_yuan") or 0.0) <= 0)
        )
        if is_suspended:
            suspended_codes.append(code)
            remaining_positions.append(pos)
            continue

        open_p = float(bar["open"])
        high_p = float(bar["high"])
        low_p = float(bar["low"])
        close_p = float(bar["close"])
        prev_close = float(bar.get("prev_close") or pos.get("last_close") or open_p)
        limit_down, limit_up = calc_limit_prices(
            prev_close,
            code,
            is_st=False,
            trade_date=target_trade_date,
            st_change_date=st_change_date,
        )
        one_word_limit_down = limit_down > 0 and high_p <= limit_down + 1e-6
        closed_limit_down = limit_down > 0 and close_p <= limit_down + 1e-6

        stop_loss = float(pos.get("stop_loss") or 0.0)
        take_profit = float(pos.get("take_profit") or 0.0)
        sell_order = pending_sell_by_code.get(code)

        raw_sell_price: float | None = None
        trigger_source = ""
        sell_reason = ""

        if sellable > 0:
            if one_word_limit_down:
                # Cannot sell during all-day sealed limit-down -> persist rollover for next trading day
                if pos.get("pending_sell_rollover") or sell_order is not None or (stop_loss > 0 and open_p <= stop_loss):
                    pos["pending_sell_rollover"] = True
                    if not pos.get("rollover_reason"):
                        pos["rollover_reason"] = (
                            str(sell_order["reason"]) if sell_order else f"一字跌停卖不出(止损{stop_loss:.2f})顺延"
                        )
            elif pos.get("pending_sell_rollover"):
                raw_sell_price = open_p
                trigger_source = "rollover_sell"
                sell_reason = str(pos.get("rollover_reason") or "前日跌停顺延，次日开盘优先卖出")
            elif stop_loss > 0 and open_p <= stop_loss:
                raw_sell_price = open_p
                trigger_source = "stop_loss"
                sell_reason = f"跳空低开({open_p:.2f}<=止损{stop_loss:.2f})开盘止损"
            elif take_profit > 0 and open_p >= take_profit:
                raw_sell_price = open_p
                trigger_source = "take_profit"
                sell_reason = f"高开越过止盈({open_p:.2f}>=止盈{take_profit:.2f})开盘止盈"
            elif stop_loss > 0 and low_p <= stop_loss:
                # Conservative rule: if both stop_loss and take_profit touched intraday, stop_loss triggers first.
                raw_sell_price = stop_loss
                trigger_source = "stop_loss"
                sell_reason = f"盘中最低{low_p:.2f}触及止损价{stop_loss:.2f}"
            elif take_profit > 0 and high_p >= take_profit:
                raw_sell_price = take_profit
                trigger_source = "take_profit"
                sell_reason = f"盘中最高{high_p:.2f}触及止盈价{take_profit:.2f}"
            elif sell_order is not None:
                if closed_limit_down:
                    # Persist rollover in position so clearing pending_orders never loses the sell intent
                    pos["pending_sell_rollover"] = True
                    pos["rollover_reason"] = str(sell_order.get("reason") or "14:30卖出挂单因收盘封死跌停顺延")
                else:
                    raw_sell_price = float(sell_order["ref_price"])
                    trigger_source = "close_decision"
                    sell_reason = str(sell_order.get("reason") or "14:30尾盘信号卖出")

        if raw_sell_price is not None:
            slipped = round_half_up(raw_sell_price * (1.0 - slip), 2)
            exec_price = slipped
            if limit_down > 0:
                exec_price = max(exec_price, limit_down)
            if limit_up > 0:
                exec_price = min(exec_price, limit_up)
            gross = round_half_up(sellable * exec_price, 2)
            fees = calc_sell_fee(gross, fees_cfg)
            net_amount = round_half_up(gross - fees["total"], 2)
            slippage_cost = round_half_up(abs(raw_sell_price - exec_price) * sellable, 2)
            realized_pnl = round_half_up(net_amount - float(pos["avg_cost"]) * sellable, 2)

            state["cash"] = round_half_up(float(state["cash"]) + net_amount, 2)
            trades_today.append(
                {
                    "trade_id": f"{target_trade_date}:SELL:{code}",
                    "trade_date": target_trade_date,
                    "side": "SELL",
                    "code": code,
                    "name": str(pos.get("name") or code),
                    "shares": sellable,
                    "exec_price": exec_price,
                    "gross_amount": gross,
                    "commission": fees["commission"],
                    "transfer_fee": fees["transfer_fee"],
                    "stamp_duty": fees["stamp_duty"],
                    "slippage_cost": slippage_cost,
                    "net_amount": net_amount,
                    "realized_pnl": realized_pnl,
                    "trigger_source": trigger_source,
                    "reason": sell_reason,
                }
            )
            leftover = shares - sellable
            if leftover > 0:
                pos["shares"] = leftover
                pos["sellable_shares"] = 0
                pos["pending_sell_rollover"] = False
                pos["rollover_reason"] = ""
                pos["last_close"] = round_half_up(close_p, 2)
                remaining_positions.append(pos)
        else:
            pos["last_close"] = round_half_up(close_p, 2)
            remaining_positions.append(pos)

    state["positions"] = remaining_positions

    # 2. Settle 14:30 BUY pending orders sorted by score descending
    buy_orders = sorted(
        [o for o in pending_orders if str(o.get("side", "")).upper() == "BUY"],
        key=lambda o: (-float(o.get("score", 0.0)), str(o.get("code", ""))),
    )
    voided_orders: list[dict[str, Any]] = []

    pre_buy_mv = sum(int(p["shares"]) * float(p["last_close"]) for p in state["positions"])
    pre_buy_equity = round_half_up(float(state["cash"]) + pre_buy_mv, 2)

    for order in buy_orders:
        code = str(order["code"])
        if len(state["positions"]) >= max_positions:
            voided_orders.append({"order_id": order.get("order_id"), "code": code, "reason": "持仓已达上限"})
            continue
        if any(str(p["code"]) == code for p in state["positions"]):
            voided_orders.append({"order_id": order.get("order_id"), "code": code, "reason": "已持有该股"})
            continue

        bar = daily_bars_by_code.get(code)
        if bar is None or bool(bar.get("suspended")):
            voided_orders.append({"order_id": order.get("order_id"), "code": code, "reason": "停牌或无当日日线"})
            continue

        close_p = float(bar["close"])
        prev_close = float(bar.get("prev_close") or order["ref_price"])
        limit_down, limit_up = calc_limit_prices(
            prev_close,
            code,
            is_st=False,
            trade_date=target_trade_date,
            st_change_date=st_change_date,
        )
        max_buy_price = float(order.get("max_buy_price") or 0.0)
        order_ma5 = float(order.get("ma5") or 0.0)

        sealed_limit_up = limit_up > 0 and (code in zt_set) and close_p >= limit_up - 1e-6
        if sealed_limit_up:
            voided_orders.append({"order_id": order.get("order_id"), "code": code, "reason": "收盘封死涨停买不进"})
            continue
        if max_buy_price > 0 and close_p > max_buy_price + 1e-6:
            voided_orders.append(
                {"order_id": order.get("order_id"), "code": code, "reason": f"收盘{close_p:.2f}超过追高上限{max_buy_price:.2f}"}
            )
            continue
        if order_ma5 > 0 and close_p < order_ma5 - 1e-6:
            voided_orders.append(
                {"order_id": order.get("order_id"), "code": code, "reason": f"尾盘收盘{close_p:.2f}跌破5日线{order_ma5:.2f}触发放弃"}
            )
            continue

        raw_buy_price = float(order["ref_price"])
        slipped = round_half_up(raw_buy_price * (1.0 + slip), 2)
        exec_price = slipped
        if limit_up > 0:
            exec_price = min(exec_price, limit_up)
        if limit_down > 0:
            exec_price = max(exec_price, limit_down)

        shares = int(order["shares"])
        # Auto step down by 100 shares if slight cash shortfall occurs
        while shares >= lot_size:
            gross_try = round_half_up(shares * exec_price, 2)
            fee_try = calc_buy_fee(gross_try, fees_cfg)["total"]
            if gross_try + fee_try <= float(state["cash"]) + 1e-9:
                break
            shares -= lot_size

        if shares < lot_size:
            voided_orders.append({"order_id": order.get("order_id"), "code": code, "reason": "可用现金不足一手作废"})
            continue

        gross = round_half_up(shares * exec_price, 2)
        rt_pct = roundtrip_fee_pct(gross, fees_cfg)
        if rt_pct > f_max + 1e-12 and pre_buy_equity >= a_min:
            voided_orders.append(
                {
                    "order_id": order.get("order_id"),
                    "code": code,
                    "reason": f"降手后金额{gross:.0f}元往返费率{rt_pct*100:.2f}%超上限作废",
                }
            )
            continue

        fees = calc_buy_fee(gross, fees_cfg)
        net_amount = round_half_up(gross + fees["total"], 2)
        slippage_cost = round_half_up(abs(exec_price - raw_buy_price) * shares, 2)
        state["cash"] = round_half_up(float(state["cash"]) - net_amount, 2)
        avg_cost = round_half_up(net_amount / shares, 4)

        state["positions"].append(
            {
                "code": code,
                "name": str(order.get("name") or code),
                "board_code": str(order.get("board_code") or ""),
                "board_name": str(order.get("board_name") or ""),
                "shares": shares,
                "sellable_shares": 0,  # Strictly T+1 locked on buy date
                "avg_cost": avg_cost,
                "buy_date": target_trade_date,
                "last_close": round_half_up(close_p, 2),
                "stop_loss": float(order.get("stop_loss") or round_half_up(exec_price * 0.95, 2)),
                "take_profit": float(order.get("take_profit") or round_half_up(exec_price * 1.08, 2)),
                "abandon_rule": str(order.get("abandon_rule") or ""),
                "pending_sell_rollover": False,
                "rollover_reason": "",
            }
        )
        trades_today.append(
            {
                "trade_id": f"{target_trade_date}:BUY:{code}",
                "trade_date": target_trade_date,
                "side": "BUY",
                "code": code,
                "name": str(order.get("name") or code),
                "shares": shares,
                "exec_price": exec_price,
                "gross_amount": gross,
                "commission": fees["commission"],
                "transfer_fee": fees["transfer_fee"],
                "stamp_duty": 0.0,
                "slippage_cost": slippage_cost,
                "net_amount": net_amount,
                "realized_pnl": 0.0,
                "trigger_source": "close_decision",
                "reason": str(order.get("reason") or "14:30尾盘信号买入"),
            }
        )

    # Clear pending_orders after settlement (rollover SELLs live safely on positions)
    state["pending_orders"] = []

    # 3. Mark-to-market, unitized NAV, 15% drawdown pause, and benchmark comparison
    metrics = _recompute_equity_and_nav(
        state,
        max_drawdown_pause_pct=max_dd_pct,
        update_drawdown_pause=True,
    )
    benchmark_nav, excess_return_pct = _anchor_benchmarks_and_excess(
        state,
        benchmark_closes=benchmark_closes,
        benchmark_prev_closes=benchmark_prev_closes,
        default_benchmark_code=default_bench,
    )

    state["as_of_date"] = target_trade_date
    state["last_slot"] = "afterhours"
    state["last_run_id"] = f"{target_trade_date}:afterhours"

    nav_row = {
        "trade_date": target_trade_date,
        "cash": metrics["cash"],
        "market_value": metrics["market_value"],
        "total_equity": metrics["total_equity"],
        "total_units": round(float(state["total_shares_units"]), 4),
        "unit_nav": round(metrics["unit_nav"], 4),
        "peak_unit_nav": round(metrics["peak_unit_nav"], 4),
        "drawdown_pct": round(metrics["drawdown_pct"] * 100.0, 2),
        "benchmark_code": default_bench,
        "benchmark_nav": round(benchmark_nav, 4),
        "excess_return_pct": excess_return_pct,
        "positions_count": len(state["positions"]),
        "buy_paused": state["buy_paused"],
    }

    if account_dir is not None:
        save_account_state(state, account_dir)
        if trades_today:
            upsert_trades_csv(trades_today, account_dir)
        upsert_nav_csv(nav_row, account_dir)

    return {
        "skipped_idempotent": False,
        "trades_today": trades_today,
        "voided_orders": voided_orders,
        "suspended_codes": suspended_codes,
        "benchmark_nav": benchmark_nav,
        "excess_return_pct": excess_return_pct,
        "nav_row": nav_row,
        "state": state,
    }


def apply_deposit(
    state: dict[str, Any],
    *,
    amount: float,
    as_of_date: str,
    note: str = "",
    account_dir: Path | None = None,
) -> dict[str, Any]:
    """Unitized NAV cash deposit: preserves unit_nav and drawdown continuity."""
    amt = round_half_up(amount, 2)
    if amt <= 0:
        raise PaperAccountError(f"追加本金必须大于 0，当前为 {amt}")
    nav_before = float(state.get("unit_nav") or 1.0)
    if nav_before <= 0:
        raise PaperAccountError("当前单位净值异常，无法按份额追加资金")

    delta_units = amt / nav_before
    state["cash"] = round_half_up(float(state["cash"]) + amt, 2)
    state["total_shares_units"] = round(float(state["total_shares_units"]) + delta_units, 6)
    _recompute_equity_and_nav(state, update_drawdown_pause=False)
    state["as_of_date"] = as_of_date
    state["last_slot"] = "manual_sync"
    state["last_run_id"] = f"{as_of_date}:manual_sync"

    existing = load_trades_csv(account_dir) if account_dir is not None else []
    tid = _next_audit_trade_id(existing, as_of_date, "DEPOSIT")
    audit = {
        "trade_id": tid,
        "trade_date": as_of_date,
        "side": "DEPOSIT",
        "code": "CASH",
        "name": "资金转入",
        "shares": 0,
        "exec_price": round(nav_before, 4),
        "gross_amount": amt,
        "commission": 0.0,
        "transfer_fee": 0.0,
        "stamp_duty": 0.0,
        "slippage_cost": 0.0,
        "net_amount": amt,
        "realized_pnl": 0.0,
        "trigger_source": "manual_sync",
        "reason": note or f"份额法追加本金{amt:.2f}元",
    }
    if account_dir is not None:
        save_account_state(state, account_dir)
        upsert_trades_csv([audit], account_dir)
    return audit


def apply_withdraw(
    state: dict[str, Any],
    *,
    amount: float,
    as_of_date: str,
    note: str = "",
    account_dir: Path | None = None,
) -> dict[str, Any]:
    """Unitized NAV cash withdrawal: validates amount <= cash and preserves unit_nav continuity."""
    amt = round_half_up(amount, 2)
    cash = float(state.get("cash") or 0.0)
    if amt <= 0:
        raise PaperAccountError(f"转出金额必须大于 0，当前为 {amt}")
    if amt > cash + 1e-9:
        raise PaperAccountError(f"转出金额 {amt:.2f} 超过当前可用现金 {cash:.2f}")
    nav_before = float(state.get("unit_nav") or 1.0)
    delta_units = amt / nav_before
    if float(state["total_shares_units"]) - delta_units <= 1e-6:
        raise PaperAccountError("不能将全部账户份额清空，如需重置空仓账本请用 init。")

    state["cash"] = round_half_up(cash - amt, 2)
    state["total_shares_units"] = round(float(state["total_shares_units"]) - delta_units, 6)
    _recompute_equity_and_nav(state, update_drawdown_pause=False)
    state["as_of_date"] = as_of_date
    state["last_slot"] = "manual_sync"
    state["last_run_id"] = f"{as_of_date}:manual_sync"

    existing = load_trades_csv(account_dir) if account_dir is not None else []
    tid = _next_audit_trade_id(existing, as_of_date, "WITHDRAW")
    audit = {
        "trade_id": tid,
        "trade_date": as_of_date,
        "side": "WITHDRAW",
        "code": "CASH",
        "name": "资金转出",
        "shares": 0,
        "exec_price": round(nav_before, 4),
        "gross_amount": amt,
        "commission": 0.0,
        "transfer_fee": 0.0,
        "stamp_duty": 0.0,
        "slippage_cost": 0.0,
        "net_amount": -amt,
        "realized_pnl": 0.0,
        "trigger_source": "manual_sync",
        "reason": note or f"份额法转出资金{amt:.2f}元",
    }
    if account_dir is not None:
        save_account_state(state, account_dir)
        upsert_trades_csv([audit], account_dir)
    return audit


def apply_set_position(
    state: dict[str, Any],
    *,
    code: str,
    shares: int,
    cost: float,
    buy_date: str,
    as_of_date: str,
    name: str = "",
    board_code: str = "",
    board_name: str = "",
    stop_loss: float | None = None,
    take_profit: float | None = None,
    adjust_cash: bool = False,
    note: str = "",
    account_dir: Path | None = None,
) -> dict[str, Any]:
    """Manually synchronize a real-world holding; preserves NAV continuity when adjust_cash=False."""
    c = str(code).strip()[-6:]
    if len(c) != 6 or not c.isdigit():
        raise PaperAccountError(f"无效股票代码: {code!r}")
    if shares <= 0 or shares % 100 != 0:
        raise PaperAccountError(f"持仓股数必须为 100 的正整数倍，当前为 {shares}")
    if cost <= 0:
        raise PaperAccountError(f"成本价必须大于 0，当前为 {cost}")

    sl = round_half_up(stop_loss if stop_loss and stop_loss > 0 else cost * 0.95, 2)
    tp = round_half_up(take_profit if take_profit and take_profit > 0 else cost * 1.08, 2)
    if sl >= cost:
        raise PaperAccountError(f"止损价 {sl:.2f} 必须低于成本价 {cost:.2f}")

    nav_before = float(state.get("unit_nav") or 1.0)
    prev_pos = next((p for p in state["positions"] if str(p["code"]) == c), None)
    prev_val = (int(prev_pos["shares"]) * float(prev_pos["last_close"])) if prev_pos else 0.0
    new_val = round_half_up(shares * cost, 2)
    delta_val = round_half_up(new_val - prev_val, 2)

    if adjust_cash:
        if delta_val > float(state["cash"]) + 1e-9:
            raise PaperAccountError(f"扣减现金失败：需要 {delta_val:.2f} 元，可用现金仅 {float(state['cash']):.2f} 元")
        state["cash"] = round_half_up(float(state["cash"]) - delta_val, 2)
    else:
        # Re-anchor units so manual sync does not distort unit_nav
        state["total_shares_units"] = round(float(state["total_shares_units"]) + delta_val / nav_before, 6)

    new_pos = {
        "code": c,
        "name": (name or (prev_pos.get("name") if prev_pos else "") or c).strip(),
        "board_code": str(board_code or (prev_pos.get("board_code") if prev_pos else "")).strip(),
        "board_name": str(board_name or (prev_pos.get("board_name") if prev_pos else "")).strip(),
        "shares": int(shares),
        "sellable_shares": int(shares) if buy_date < as_of_date else 0,
        "avg_cost": round_half_up(cost, 4),
        "buy_date": buy_date,
        "last_close": round_half_up(cost, 2),
        "stop_loss": sl,
        "take_profit": tp,
        "abandon_rule": "人工同步持仓",
        "pending_sell_rollover": False,
        "rollover_reason": "",
    }
    state["positions"] = [p for p in state["positions"] if str(p["code"]) != c] + [new_pos]
    _recompute_equity_and_nav(state, update_drawdown_pause=False)
    state["as_of_date"] = as_of_date
    state["last_slot"] = "manual_sync"
    state["last_run_id"] = f"{as_of_date}:manual_sync"

    existing = load_trades_csv(account_dir) if account_dir is not None else []
    tid = _next_audit_trade_id(existing, as_of_date, "SYNC_AUDIT")
    audit = {
        "trade_id": tid,
        "trade_date": as_of_date,
        "side": "SYNC_AUDIT",
        "code": c,
        "name": new_pos["name"],
        "shares": int(shares),
        "exec_price": round_half_up(cost, 2),
        "gross_amount": new_val,
        "commission": 0.0,
        "transfer_fee": 0.0,
        "stamp_duty": 0.0,
        "slippage_cost": 0.0,
        "net_amount": -delta_val if adjust_cash else 0.0,
        "realized_pnl": 0.0,
        "trigger_source": "manual_sync",
        "reason": note or f"人工同步持仓({shares}股@{cost:.2f}, {'扣现金' if adjust_cash else '份额重锚'})",
    }
    if account_dir is not None:
        save_account_state(state, account_dir)
        upsert_trades_csv([audit], account_dir)
    return audit


def apply_remove_position(
    state: dict[str, Any],
    *,
    code: str,
    sell_price: float,
    as_of_date: str,
    account_cfg: Mapping[str, Any] | None = None,
    note: str = "",
    account_dir: Path | None = None,
) -> dict[str, Any]:
    """Close a held position manually using real sell-side fees and credit cash."""
    c = str(code).strip()[-6:]
    pos = next((p for p in state.get("positions") or [] if str(p["code"]) == c), None)
    if pos is None:
        raise PaperAccountError(f"当前模拟账本未持有 {c}")
    if sell_price <= 0:
        raise PaperAccountError(f"卖出价必须大于 0，当前为 {sell_price}")

    cfg = account_cfg if account_cfg is not None else load_account_config()
    shares = int(pos["shares"])
    px = round_half_up(sell_price, 2)
    gross = round_half_up(shares * px, 2)
    fees = calc_sell_fee(gross, cfg["fees"])
    net_amount = round_half_up(gross - fees["total"], 2)
    realized_pnl = round_half_up(net_amount - float(pos["avg_cost"]) * shares, 2)

    state["cash"] = round_half_up(float(state["cash"]) + net_amount, 2)
    state["positions"] = [p for p in state["positions"] if str(p["code"]) != c]
    _recompute_equity_and_nav(state, update_drawdown_pause=False)
    state["as_of_date"] = as_of_date
    state["last_slot"] = "manual_sync"
    state["last_run_id"] = f"{as_of_date}:manual_sync"

    trade_row = {
        "trade_id": f"{as_of_date}:SELL:{c}",
        "trade_date": as_of_date,
        "side": "SELL",
        "code": c,
        "name": str(pos.get("name") or c),
        "shares": shares,
        "exec_price": px,
        "gross_amount": gross,
        "commission": fees["commission"],
        "transfer_fee": fees["transfer_fee"],
        "stamp_duty": fees["stamp_duty"],
        "slippage_cost": 0.0,
        "net_amount": net_amount,
        "realized_pnl": realized_pnl,
        "trigger_source": "manual_sync",
        "reason": note or f"人工同步卖出结清({shares}股@{px:.2f})",
    }
    if account_dir is not None:
        save_account_state(state, account_dir)
        upsert_trades_csv([trade_row], account_dir)
    return trade_row


def apply_unlock_drawdown(
    state: dict[str, Any],
    *,
    reason: str,
    as_of_date: str,
    account_dir: Path | None = None,
) -> dict[str, Any]:
    """Manually unlock the 15% drawdown buy-pause and reset peak_unit_nav to current unit_nav."""
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise PaperAccountError("解除回撤熔断必须提供人工复盘说明 (--reason)。")

    cur_nav = float(state.get("unit_nav") or 1.0)
    state["buy_paused"] = False
    state["pause_reason"] = ""
    state["unlocked_at"] = now_beijing().strftime("%Y-%m-%d %H:%M:%S+08:00")
    state["peak_unit_nav"] = cur_nav
    state["current_drawdown_pct"] = 0.0
    state["as_of_date"] = as_of_date
    state["last_slot"] = "manual_sync"
    state["last_run_id"] = f"{as_of_date}:manual_sync"

    existing = load_trades_csv(account_dir) if account_dir is not None else []
    tid = _next_audit_trade_id(existing, as_of_date, "SYNC_AUDIT")
    audit = {
        "trade_id": tid,
        "trade_date": as_of_date,
        "side": "SYNC_AUDIT",
        "code": "RISK",
        "name": "解除回撤熔断",
        "shares": 0,
        "exec_price": round(cur_nav, 4),
        "gross_amount": 0.0,
        "commission": 0.0,
        "transfer_fee": 0.0,
        "stamp_duty": 0.0,
        "slippage_cost": 0.0,
        "net_amount": 0.0,
        "realized_pnl": 0.0,
        "trigger_source": "manual_sync",
        "reason": f"人工复盘解锁(水位重置为{cur_nav:.4f}): {clean_reason}",
    }
    if account_dir is not None:
        save_account_state(state, account_dir)
        upsert_trades_csv([audit], account_dir)
    return audit
